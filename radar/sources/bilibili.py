"""Bilibili 来源（route=cn_to_overseas），筛 10~60 秒、近 30 天的短视频。

数据来源（均为公开、免登录接口；非官方，随时可能变动或风控）：
1. 对标 UP 主投稿列表：
   - 首选 /x/space/wbi/arc/search（wbi 签名）；
   - 遇到风控（HTTP 412 / code -352/-412/-799）后，本次运行剩余 UP 主自动降级为
     /x/series/recArchivesByKeywords（公开投稿列表，无需签名，但只有播放量）；
   - 先预筛存在合格短视频才查粉丝数（并共享缓存），前 N 条补查 /x/web-interface/view 拿点赞等互动数据。
   - 公开投稿列表偶发 HTTP 412（频率限制）：等待 risk_backoff_sec 后重试，仍失败则跳过该 UP 主。
2. 关键词赛道搜索 /x/web-interface/wbi/search/type（需 wbi 签名，近 30 天高播短视频），按赛道精准补量。
3. 热门榜  /x/web-interface/popular（分页，支持分区/标题关键词过滤以去除游戏/社会新闻等噪音）
4. 排行榜  /x/web-interface/ranking/v2?rid=0（全站，未登录也是当前数据）；
   分区 rid（如 217 动物圈）未登录返回约 620 天前的陈旧数据，默认不再启用
5. 每周必看 /x/web-interface/popular/series/one（需 wbi 签名，默认取最近 3 期，失败自动跳过）
6. 入站必刷 /x/web-interface/popular/precious（历年经典，按 max_age_days 过滤，默认多会被时效筛掉）
所有请求失败都会被捕获、记录到 warnings，不会让整个来源崩溃；不处理验证码/登录态，不伪造设备指纹。
"""
from __future__ import annotations

import hashlib
import html
import logging
import re
import time
from datetime import datetime
from urllib.parse import urlencode

from ..models import age_days, compute_ratio, make_candidate, to_int, ts_to_iso

log = logging.getLogger("radar.bilibili")

HOME_URL = "https://www.bilibili.com/"
POPULAR_URL = "https://api.bilibili.com/x/web-interface/popular"
PRECIOUS_URL = "https://api.bilibili.com/x/web-interface/popular/precious"
RANKING_URL = "https://api.bilibili.com/x/web-interface/ranking/v2"
WEEKLY_LIST_URL = "https://api.bilibili.com/x/web-interface/popular/series/list"
WEEKLY_ONE_URL = "https://api.bilibili.com/x/web-interface/popular/series/one"
SEARCH_WBI_URL = "https://api.bilibili.com/x/web-interface/wbi/search/type"
RELATION_URL = "https://api.bilibili.com/x/relation/stat"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
SPACE_WBI_URL = "https://api.bilibili.com/x/space/wbi/arc/search"
SPACE_SERIES_URL = "https://api.bilibili.com/x/series/recArchivesByKeywords"
# 2026-12 实测 /x/web-interface/archive/stat 已返回 404，改用视频详情 view 接口的 data.stat
VIEW_URL = "https://api.bilibili.com/x/web-interface/view"

_TAG_RE = re.compile(r"<[^>]+>")

# B 站公开接口对非浏览器 UA 较敏感（实测会返回 -352），默认使用通用浏览器 UA，可在配置 bilibili.user_agent 修改
DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
HEADERS = {"Referer": "https://www.bilibili.com/", "Accept": "application/json"}
# 风控/限流类返回码：-352 风控校验失败，-412 请求被拦截，-799 请求过于频繁，-509 超频
RISK_CODES = {-352, -412, -799, -509}

DEFAULTS = {
    "popular": True, "popular_pages": 10,
    "precious": False,
    "ranking_zones": {"全站": 0},
    "weekly": True, "weekly_issues": 3,
    "min_duration_sec": 10, "max_duration_sec": 60,
    "min_views": 50000, "min_interactions": 1000, "max_age_days": 30,
    "exclude_tnames": [],
    "exclude_keywords": [],
    "search_keywords": [],
    "search_days": 30,
    "search_min_views": 20000,
    "search_page_size": 20,
    "search_stat_limit": 25,
    "fetch_followers": True, "followers_lookup_limit": 40,
    "up_masters": [],
}
UP_DEFAULTS = {
    "enabled": True,
    "space_api": "auto",          # auto=先 wbi，风控后降级 series；wbi=只用 wbi；series=只用公开投稿列表
    "page_size": 30,
    "min_duration_sec": 10, "max_duration_sec": 60, "max_age_days": 30,
    "min_views": 10000,
    "min_ratio": 0.3,             # 播放/粉丝 低于此值丢弃（粉丝数未知时不过滤）
    "stat_lookup_limit": 40,      # 对入选条目补查互动数据的上限（0 关闭）
    "max_consecutive_failures": 4,
    "risk_backoff_sec": 8,        # 公开投稿列表遇到 412 时等待多久再重试（0 = 不重试）
    "risk_retries": 1,            # 412 重试次数
}


class BiliApiError(RuntimeError):
    """B 站统一响应 code != 0。"""

    def __init__(self, message: str, code=None):
        super().__init__(message)
        self.code = code


def _bcfg(cfg: dict) -> dict:
    b = {**DEFAULTS, **(cfg.get("bilibili") or {})}
    b["up"] = {**UP_DEFAULTS, **((cfg.get("bilibili") or {}).get("up") or {})}
    return b


def _data(payload, what: str):
    if not isinstance(payload, dict):
        raise BiliApiError(f"{what}: 响应格式异常")
    if payload.get("code") != 0:
        raise BiliApiError(f"{what}: code={payload.get('code')} message={payload.get('message')}",
                           payload.get("code"))
    return payload.get("data") or {}


def _check(payload: dict, what: str) -> list:
    """校验 B 站统一响应 {code, message, data}，返回视频列表。"""
    data = _data(payload, what)
    return (data.get("list") if isinstance(data, dict) else None) or []


def is_risk_error(e: Exception) -> bool:
    """是否为风控/限流（HTTP 412/429 或 code -352/-412/-799/-509）。"""
    if isinstance(e, BiliApiError):
        return to_int(e.code, 0) in RISK_CODES
    status = getattr(e, "status", None)
    if status in (412, 429):
        return True
    return any(f"code={c}" in str(e) for c in RISK_CODES)


def _https(u: str) -> str:
    u = u or ""
    return "https:" + u if u.startswith("//") else u.replace("http://", "https://", 1)


def parse_length(v) -> int:
    """'1:05' / '01:02:03' / 65 -> 秒。"""
    if isinstance(v, (int, float)):
        return int(v)
    parts = str(v or "").strip().split(":")
    try:
        sec = 0
        for p in parts:
            sec = sec * 60 + int(p)
        return sec
    except ValueError:
        return 0


# ---------------------------------------------------------------- wbi 签名
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]


def mixin_key(img_key: str, sub_key: str) -> str:
    raw = img_key + sub_key
    return "".join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))[:32]


def wbi_sign(params: dict, mixin: str, wts: int | None = None) -> dict:
    """按 B 站 Web 端公开的 wbi 规则签名：加 wts、按键排序、过滤 !'()* 字符、md5(query + mixin_key)。"""
    p = dict(params)
    p["wts"] = int(wts if wts is not None else time.time())
    p = {k: re.sub(r"[!'()*]", "", str(v)) for k, v in sorted(p.items())}
    p["w_rid"] = hashlib.md5((urlencode(p) + mixin).encode("utf-8")).hexdigest()
    return p


def wbi_keys_from_nav(payload: dict) -> tuple[str, str]:
    """nav 接口未登录时 code=-101，但 data.wbi_img 仍可用。"""
    img = ((payload or {}).get("data") or {}).get("wbi_img") or {}
    def stem(u):
        return (u or "").rsplit("/", 1)[-1].split(".")[0]
    ik, sk = stem(img.get("img_url")), stem(img.get("sub_url"))
    if not ik or not sk:
        raise BiliApiError("nav 未返回 wbi_img")
    return ik, sk


class WbiSigner:
    def __init__(self, http, headers: dict):
        self.http, self.headers, self._mixin, self.error = http, headers, None, ""

    def mixin(self) -> str | None:
        if self._mixin is None and not self.error:
            try:
                self._mixin = mixin_key(*wbi_keys_from_nav(self.http.get_json(NAV_URL, headers=self.headers)))
            except Exception as e:
                self.error = f"获取 wbi key 失败：{e}"
                log.warning("B站 %s", self.error)
        return self._mixin

    def sign(self, params: dict) -> dict | None:
        m = self.mixin()
        return wbi_sign(params, m) if m else None


# ---------------------------------------------------------------- 榜单解析
def _clean_title(t: str) -> str:
    return html.unescape(_TAG_RE.sub("", t or "")).strip()


def _passes_board_filter(tname: str, title: str, b: dict) -> bool:
    """排除明显不符合“强视觉弱口播”的分区或标题（如游戏/cos/新闻/考试）。"""
    ex_tnames = {str(x).strip().lower() for x in (b.get("exclude_tnames") or []) if str(x).strip()}
    if ex_tnames and (tname or "").strip().lower() in ex_tnames:
        return False
    ex_kws = [str(x).strip().lower() for x in (b.get("exclude_keywords") or []) if str(x).strip()]
    low = (title or "").lower()
    if ex_kws and any(k in low for k in ex_kws):
        return False
    return True


def parse_items(items: list, cfg: dict, now: datetime, zone: str = "") -> list[dict]:
    """解析 popular / ranking / weekly / precious 的 list，应用时长/播放/互动/时效与赛道过滤（缺字段容错）。"""
    b = _bcfg(cfg)
    out: list[dict] = []
    for it in items:
        try:
            bvid = it.get("bvid")
            if not bvid:
                continue
            dur = to_int(it.get("duration"))
            if not (b["min_duration_sec"] <= dur <= b["max_duration_sec"]):
                continue
            title = it.get("title", "")
            tname = it.get("tname") or ""
            if not _passes_board_filter(tname, title, b):
                continue
            st = it.get("stat") or {}
            views = to_int(st.get("view"))
            likes = to_int(st.get("like"))
            reply = to_int(st.get("reply", st.get("danmaku")))
            inter = likes + to_int(st.get("coin")) + to_int(st.get("favorite")) \
                + to_int(st.get("share")) + reply
            if views < b["min_views"] or inter < b["min_interactions"]:
                continue
            published = ts_to_iso(it.get("pubdate") or it.get("ctime"))
            age = age_days(published, now)
            if age is not None and age > b["max_age_days"]:
                continue
            owner = it.get("owner") or {}
            tags = [t for t in (zone, tname) if t]
            c = make_candidate(
                id=f"bilibili_{bvid}", source="bilibili",
                url=f"https://www.bilibili.com/video/{bvid}",
                title=title, author=owner.get("name", ""),
                views=views, likes=likes, comments=reply,
                duration_sec=dur, published_at=published, route="cn_to_overseas",
                thumbnail=_https(it.get("pic", "")), tags=tags)
            c["_mid"] = owner.get("mid")       # 仅供后续查粉丝，入库前会移除
            out.append(c)
        except Exception as e:  # 单条字段异常不影响整体
            log.warning("B站条目解析失败，跳过：%s", e)
    return out


def apply_followers(c: dict, follower: int) -> None:
    c["metrics"]["followers"] = int(follower)
    c["metrics"]["ratio"] = compute_ratio(c["metrics"]["views"], follower)
    c["ratio_basis"] = "followers" if c["metrics"]["ratio"] else ""


def apply_stat(c: dict, stat: dict) -> None:
    """用 archive/stat 的结果补全互动数据（播放取较大值，避免旧缓存覆盖）。"""
    m = c["metrics"]
    m["views"] = max(m["views"], to_int(stat.get("view")))
    m["likes"] = to_int(stat.get("like"), m["likes"])
    m["comments"] = to_int(stat.get("reply"), m["comments"])
    if m["followers"]:
        m["ratio"] = compute_ratio(m["views"], m["followers"])


# ---------------------------------------------------------------- UP 主投稿解析
def _up_list(cfg: dict) -> list[dict]:
    out = []
    for u in _bcfg(cfg)["up_masters"] or []:
        if isinstance(u, (int, str)) and str(u).isdigit():
            out.append({"mid": int(u), "name": str(u), "tags": []})
        elif isinstance(u, dict) and str(u.get("mid", "")).isdigit():
            out.append({"mid": int(u["mid"]), "name": u.get("name") or str(u["mid"]),
                        "tags": list(u.get("tags") or [])})
    return out


def normalize_space_wbi(payload: dict) -> list[dict]:
    """/x/space/wbi/arc/search -> 统一结构。"""
    vlist = ((_data(payload, "space wbi").get("list") or {}).get("vlist")) or []
    return [{"bvid": v.get("bvid"), "title": v.get("title", ""), "duration": parse_length(v.get("length")),
             "pubdate": to_int(v.get("created")), "pic": v.get("pic", ""),
             "view": to_int(v.get("play")), "reply": to_int(v.get("comment")),
             "author": v.get("author", "")} for v in vlist if isinstance(v, dict)]


def normalize_space_series(payload: dict) -> list[dict]:
    """/x/series/recArchivesByKeywords -> 统一结构（只有播放量）。"""
    arcs = _data(payload, "space series").get("archives") or []
    return [{"bvid": a.get("bvid"), "title": a.get("title", ""), "duration": to_int(a.get("duration")),
             "pubdate": to_int(a.get("pubdate") or a.get("ctime")), "pic": a.get("pic", ""),
             "view": to_int((a.get("stat") or {}).get("view")), "reply": 0, "author": ""}
            for a in arcs if isinstance(a, dict)]


def parse_up_items(items: list[dict], up: dict, follower: int, cfg: dict, now: datetime) -> list[dict]:
    """UP 主投稿：时长/时效/播放/播放粉丝比过滤。"""
    u = _bcfg(cfg)["up"]
    out = []
    for it in items:
        try:
            bvid = it.get("bvid")
            dur = to_int(it.get("duration"))
            if not bvid or not (u["min_duration_sec"] <= dur <= u["max_duration_sec"]):
                continue
            published = ts_to_iso(it.get("pubdate"))
            age = age_days(published, now)
            if age is None or age > u["max_age_days"]:
                continue
            views = to_int(it.get("view"))
            if views < u["min_views"]:
                continue
            ratio = compute_ratio(views, follower)
            if follower and ratio < float(u["min_ratio"]):
                continue
            c = make_candidate(
                id=f"bilibili_{bvid}", source="bilibili",
                url=f"https://www.bilibili.com/video/{bvid}",
                title=it.get("title", ""), author=it.get("author") or up.get("name", ""),
                views=views, comments=to_int(it.get("reply")), followers=follower, ratio=ratio,
                ratio_basis="followers" if ratio else "", duration_sec=dur, published_at=published,
                route="cn_to_overseas", thumbnail=_https(it.get("pic", "")),
                tags=["UP主"] + list(up.get("tags") or []))
            out.append(c)
        except Exception as e:
            log.warning("B站 UP 投稿解析失败，跳过：%s", e)
    return out


class _UpState:
    def __init__(self, mode: str):
        self.mode = mode            # wbi / series
        self.fail_streak = 0


def _series_with_backoff(http, mid: int, u: dict, headers: dict, sleep) -> list[dict]:
    params = {"mid": mid, "keywords": "", "ps": int(u["page_size"]), "pn": 1}
    wait = float(u["risk_backoff_sec"])
    retries = max(0, int(u.get("risk_retries", 1)))
    for attempt in range(retries + 1):
        try:
            return normalize_space_series(http.get_json(SPACE_SERIES_URL, params=params, headers=headers))
        except Exception as e:
            if not is_risk_error(e) or wait <= 0 or attempt >= retries:
                raise
            delay = wait * (attempt + 1)
            log.info("B站公开投稿列表被限频（%s），%.0f 秒后第 %d 次重试", e, delay, attempt + 1)
            sleep(delay)
    raise RuntimeError("unreachable")


def _lookup_followers(http, mid: int, headers: dict, cache: dict[int, int]) -> int:
    if mid not in cache:
        rel = http.get_json(RELATION_URL, params={"vmid": mid}, headers=headers)
        cache[mid] = to_int(_data(rel, "relation").get("follower"))
    return cache[mid]


def fetch_up_masters(cfg: dict, http, now: datetime, headers: dict, signer: WbiSigner,
                     warnings: list[str], sleep=time.sleep,
                     followers_cache: dict[int, int] | None = None) -> list[dict]:
    b = _bcfg(cfg)
    u = b["up"]
    ups = _up_list(cfg)
    if not u["enabled"] or not ups:
        return []
    followers_cache = followers_cache if followers_cache is not None else {}
    mode = str(u["space_api"]).lower()
    state = _UpState("series" if mode == "series" else "wbi")
    if state.mode == "wbi" and signer.mixin() is None:
        if mode == "wbi":
            warnings.append(f"UP 主投稿：{signer.error}，space_api=wbi 不降级，跳过")
            return []
        warnings.append(f"UP 主投稿：{signer.error}，降级为公开投稿列表 recArchivesByKeywords")
        state.mode = "series"
    out: list[dict] = []
    ok_ups = 0
    for up in ups:
        mid = up["mid"]
        sp_headers = {**headers, "Referer": f"https://space.bilibili.com/{mid}"}
        items = None
        try:
            if state.mode == "wbi":
                params = signer.sign({"mid": mid, "ps": int(u["page_size"]), "pn": 1, "order": "pubdate"})
                try:
                    items = normalize_space_wbi(http.get_json(SPACE_WBI_URL, params=params, headers=sp_headers))
                except Exception as e:
                    if not is_risk_error(e):
                        raise
                    msg = f"wbi 投稿接口被风控（{e}）"
                    if mode == "wbi":
                        warnings.append(f"UP 主投稿：{msg}，space_api=wbi 不降级，停止")
                        break
                    warnings.append(f"UP 主投稿：{msg}，本次剩余 UP 主降级为 recArchivesByKeywords")
                    state.mode = "series"
            if items is None:
                items = _series_with_backoff(http, mid, u, sp_headers, sleep)
            # 先按时长/时效/最低播放预筛，没有候选则不浪费粉丝查询请求
            pre = parse_up_items(items, up, 0, cfg, now)
            if pre:
                follower = 0
                try:
                    follower = _lookup_followers(http, mid, headers, followers_cache)
                except Exception as e:
                    warnings.append(f"UP {up['name']}({mid}) 粉丝数查询失败：{e}")
                out += parse_up_items(items, up, follower, cfg, now)
            ok_ups += 1
            state.fail_streak = 0
        except Exception as e:
            state.fail_streak += 1
            warnings.append(f"UP {up['name']}({mid}) 投稿获取失败：{e}")
            log.warning("B站 UP %s 投稿获取失败：%s", mid, e)
            if state.fail_streak >= int(u["max_consecutive_failures"]):
                warnings.append(f"UP 主投稿：连续 {state.fail_streak} 次失败，停止剩余 UP 主")
                break
    log.info("B站 UP 主投稿：成功 %d/%d 个，入选 %d 条（接口模式 %s）", ok_ups, len(ups), len(out), state.mode)
    if ups and ok_ups == 0 and not out:
        raise RuntimeError("UP 主投稿全部失败")
    # 补查互动数据（series 接口只有播放量）
    limit = int(u["stat_lookup_limit"])
    if limit > 0:
        out.sort(key=lambda c: c["metrics"]["ratio"] or 0, reverse=True)
        for c in out[:limit]:
            if c["metrics"]["likes"]:
                continue
            try:
                view = _data(http.get_json(VIEW_URL, params={"bvid": c["id"].split("_", 1)[1]}, headers=headers),
                             "view")
                apply_stat(c, view.get("stat") or {})
            except Exception as e:
                warnings.append(f"互动数据补查失败，停止补查（{e}）")
                break
    return out


# ---------------------------------------------------------------- 关键词搜索
def normalize_search_items(payload: dict) -> list[dict]:
    """/x/web-interface/wbi/search/type -> 统一结构。"""
    result = _data(payload, "search").get("result") or []
    out = []
    for it in result:
        if not isinstance(it, dict):
            continue
        out.append({
            "bvid": it.get("bvid"),
            "title": _clean_title(it.get("title", "")),
            "duration": parse_length(it.get("duration")),
            "pubdate": to_int(it.get("pubdate")),
            "pic": it.get("pic", ""),
            "view": to_int(it.get("play")),
            "like": to_int(it.get("like")),
            "reply": to_int(it.get("review")),
            "author": it.get("author", ""),
            "mid": it.get("mid"),
            "typename": it.get("typename", ""),
        })
    return out


def parse_search_items(items: list[dict], cfg: dict, now: datetime, kw: str = "") -> list[dict]:
    """过滤搜索条目并构造 candidate（未查粉丝前保留 _mid）。"""
    b = _bcfg(cfg)
    out: list[dict] = []
    for it in items:
        bvid = it.get("bvid")
        dur = to_int(it.get("duration"))
        if not bvid or not (b["min_duration_sec"] <= dur <= b["max_duration_sec"]):
            continue
        if not _passes_board_filter(it.get("typename", ""), it.get("title", ""), b):
            continue
        views = to_int(it.get("view"))
        if views < int(b["search_min_views"]):
            continue
        published = ts_to_iso(it.get("pubdate"))
        age = age_days(published, now)
        if age is None or age > int(b["search_days"]):
            continue
        tags = [t for t in ("搜索", kw, it.get("typename")) if t]
        c = make_candidate(
            id=f"bilibili_{bvid}", source="bilibili",
            url=f"https://www.bilibili.com/video/{bvid}",
            title=it.get("title", ""), author=it.get("author", ""),
            views=views, likes=to_int(it.get("like")), comments=to_int(it.get("reply")),
            duration_sec=dur, published_at=published, route="cn_to_overseas",
            thumbnail=_https(it.get("pic", "")), tags=tags)
        c["_mid"] = it.get("mid")
        out.append(c)
    return out


def fetch_search(cfg: dict, http, now: datetime, headers: dict, signer: WbiSigner,
                 warnings: list[str], followers_cache: dict[int, int] | None = None) -> list[dict]:
    b = _bcfg(cfg)
    kws = [str(k).strip() for k in (b.get("search_keywords") or []) if str(k).strip()]
    if not kws:
        return []
    if signer.mixin() is None:
        warnings.append(f"B站关键词搜索：{signer.error}，跳过")
        return []
    followers_cache = followers_cache if followers_cache is not None else {}
    t_end = int(now.timestamp())
    t_begin = t_end - int(b["search_days"]) * 86400
    uniq: dict[str, dict] = {}
    for kw in kws:
        params = signer.sign({
            "search_type": "video", "keyword": kw, "order": "click",
            "duration": 1, "page": 1, "pagesize": int(b["search_page_size"]),
            "pubtime_begin_s": t_begin, "pubtime_end_s": t_end,
        })
        try:
            items = normalize_search_items(http.get_json(SEARCH_WBI_URL, params=params, headers=headers))
        except Exception as e:
            if is_risk_error(e):
                warnings.append(f"B站关键词搜索被风控（{e}），停止剩余关键词")
                break
            warnings.append(f"B站关键词 '{kw}' 搜索失败：{e}")
            continue
        for c in parse_search_items(items, cfg, now, kw):
            cid = c["id"]
            if cid in uniq:
                if kw and kw not in uniq[cid]["tags"]:
                    uniq[cid]["tags"].append(kw)
            else:
                uniq[cid] = c

    out = sorted(uniq.values(), key=lambda c: c["metrics"]["views"], reverse=True)
    limit = int(b["search_stat_limit"])
    for c in out[:limit]:
        mid = c.get("_mid")
        if mid:
            try:
                apply_followers(c, _lookup_followers(http, int(mid), headers, followers_cache))
            except Exception as e:
                warnings.append(f"搜索粉丝数查询中断：{e}")
                break
        if not c["metrics"]["likes"]:
            try:
                view = _data(http.get_json(VIEW_URL, params={"bvid": c["id"].split("_", 1)[1]}, headers=headers),
                             "view")
                apply_stat(c, view.get("stat") or {})
            except Exception as e:
                warnings.append(f"搜索互动补查失败：{e}")
                break
    for c in out:
        c.pop("_mid", None)
    return out


# ---------------------------------------------------------------- 入口
def fetch(cfg: dict, http, now: datetime, warnings: list[str] | None = None, sleep=time.sleep) -> list[dict]:
    b = _bcfg(cfg)
    warnings = warnings if warnings is not None else []
    headers = {**HEADERS, "User-Agent": b.get("user_agent") or DEFAULT_UA}
    cands: list[dict] = []
    errors: list[str] = []
    followers_cache: dict[int, int] = {}

    # 先访问一次主页，拿到浏览器正常会得到的 buvid3 cookie（失败不影响后续）
    try:
        http.get(HOME_URL, headers={"User-Agent": headers["User-Agent"]})
    except Exception as e:
        log.info("B站主页预热失败（忽略）：%s", e)
    signer = WbiSigner(http, headers)

    # 先抓对标 UP 主投稿，再抓搜索与榜单（共享粉丝缓存，且避免被榜单打满频次后再被 412）
    up_cands: list[dict] = []
    try:
        up_cands = fetch_up_masters(cfg, http, now, headers, signer, warnings, sleep=sleep,
                                    followers_cache=followers_cache)
    except Exception as e:
        errors.append(f"UP 主投稿: {e}")

    search_cands: list[dict] = []
    try:
        search_cands = fetch_search(cfg, http, now, headers, signer, warnings,
                                    followers_cache=followers_cache)
    except Exception as e:
        warnings.append(f"B站关键词搜索失败（跳过）：{e}")

    if b["popular"]:
        for pn in range(1, int(b["popular_pages"]) + 1):
            try:
                payload = http.get_json(POPULAR_URL, params={"ps": 50, "pn": pn}, headers=headers)
                items = _check(payload, f"popular p{pn}")
                cands += parse_items(items, cfg, now, "热门")
                if not items or (payload.get("data") or {}).get("no_more"):
                    break
            except Exception as e:
                errors.append(f"popular p{pn}: {e}")
                log.warning("B站 popular 第%d页失败：%s", pn, e)
                break
    for name, rid in (b["ranking_zones"] or {}).items():
        try:
            payload = http.get_json(RANKING_URL, params={"rid": rid, "type": "all"}, headers=headers)
            cands += parse_items(_check(payload, f"ranking {name}"), cfg, now, f"排行榜·{name}")
        except Exception as e:
            errors.append(f"ranking {name}({rid}): {e}")
            log.warning("B站排行 %s 失败：%s", name, e)
    if b["weekly"]:
        try:
            lst = _check(http.get_json(WEEKLY_LIST_URL, headers=headers), "weekly list")
            for issue in lst[: int(b["weekly_issues"])]:
                params = signer.sign({"number": issue.get("number")})
                if params is None:
                    raise BiliApiError(signer.error or "wbi 不可用")
                cands += parse_items(_check(http.get_json(WEEKLY_ONE_URL, params=params, headers=headers),
                                            f"weekly {issue.get('number')}"), cfg, now, "每周必看")
        except Exception as e:
            warnings.append(f"每周必看失败（跳过）：{e}")
            log.warning("B站每周必看失败：%s", e)
    if b["precious"]:
        try:
            cands += parse_items(_check(http.get_json(PRECIOUS_URL, headers=headers), "precious"),
                                 cfg, now, "入站必刷")
        except Exception as e:
            warnings.append(f"入站必刷失败（跳过）：{e}")
            log.warning("B站入站必刷失败：%s", e)

    # 榜单去重（热门与排行榜会重叠），再补粉丝数
    uniq: dict[str, dict] = {}
    for c in cands:
        uniq.setdefault(c["id"], c)
    cands = sorted(uniq.values(), key=lambda c: c["metrics"]["views"], reverse=True)
    if b["fetch_followers"]:
        for c in cands[: int(b["followers_lookup_limit"])]:
            mid = c.get("_mid")
            if not mid:
                continue
            try:
                apply_followers(c, _lookup_followers(http, int(mid), headers, followers_cache))
            except Exception as e:
                warnings.append(f"榜单粉丝数查询中断：{e}")
                log.warning("查询 UP 主 %s 粉丝数失败：%s", mid, e)
                break      # 一旦被风控，后面基本也会失败，及时停止
    for c in cands:
        c.pop("_mid", None)

    # 合并 UP 主投稿与关键词搜索（若已在榜单中则合并标签）
    for c in up_cands + search_cands:
        if c["id"] in uniq:
            uniq[c["id"]]["tags"] = list(dict.fromkeys(uniq[c["id"]]["tags"] + c["tags"]))
        else:
            uniq[c["id"]] = c
            cands.append(c)

    if not cands and errors:
        raise RuntimeError("B站全部失败：" + " | ".join(errors[:3]))
    if errors:
        warnings.extend(errors)
    return cands


def fetch_offline(cfg: dict, now: datetime) -> list[dict]:
    from .. import samples
    out: list[dict] = []
    for zone, payload in samples.bilibili_payloads(now).items():
        out += parse_items(_check(payload, zone), cfg, now, zone)
    out += parse_items(_check(samples.bilibili_precious(now), "precious"), cfg, now, "入站必刷")
    uniq: dict[str, dict] = {}
    for c in out:
        uniq.setdefault(c["id"], c)
    out = list(uniq.values())
    for c in out:
        f = samples.BILI_FOLLOWERS.get(c.pop("_mid", None))
        if f:
            apply_followers(c, f)
    up = {"mid": 2001, "name": "样例手工UP", "tags": ["手工"]}
    out += parse_up_items(normalize_space_series(samples.bilibili_space_series(now)), up,
                          samples.BILI_FOLLOWERS.get(2001, 0), cfg, now)
    seen_ids = {c["id"] for c in out}
    for c in parse_search_items(normalize_search_items(samples.bilibili_search(now)), cfg, now, "解压"):
        mid = c.pop("_mid", None)
        if c["id"] in seen_ids:
            continue
        fol = samples.BILI_FOLLOWERS.get(mid, 0)
        if fol:
            apply_followers(c, fol)
        out.append(c)
    return out
