"""Reddit 来源：r/<sub>/top.json?t=week，只保留视频帖。route=overseas_to_cn，并打 track_a_inspiration 标签。"""
from __future__ import annotations

import logging
from datetime import datetime

from ..models import age_days, compute_ratio, make_candidate, to_int, ts_to_iso

log = logging.getLogger("radar.reddit")

VIDEO_DOMAINS = {"v.redd.it", "youtube.com", "m.youtube.com", "youtu.be", "streamable.com"}
VIDEO_EXTS = (".mp4", ".gifv", ".webm", ".mov")

DEFAULTS = {
    "subreddits": ["oddlysatisfying", "Unexpected", "nextfuckinglevel",
                   "blackmagicfuckery", "AnimalsBeingDerps", "aivideo"],
    "time_filter": "week", "per_sub_limit": 50, "min_ups": 3000, "skip_nsfw": True,
    "max_age_days": 14, "proxy_views_per_upvote": 25, "mark_track_a": True,
    "hosts": ["www.reddit.com", "old.reddit.com"],
}


def _rcfg(cfg: dict) -> dict:
    return {**DEFAULTS, **((cfg.get("reddit") or {}))}


def is_video_post(d: dict) -> bool:
    """is_video、v.redd.it / YouTube / 直链视频，或 crosspost 父帖是视频。"""
    if d.get("is_video"):
        return True
    if (d.get("domain") or "").lower() in VIDEO_DOMAINS:
        return True
    if (d.get("post_hint") or "") in ("hosted:video", "rich:video"):
        return True
    url = (d.get("url_overridden_by_dest") or d.get("url") or "").lower().split("?")[0]
    if url.endswith(VIDEO_EXTS):
        return True
    parents = d.get("crosspost_parent_list") or []
    return bool(parents) and is_video_post(parents[0])


def _duration(d: dict) -> float:
    for src in [d] + list(d.get("crosspost_parent_list") or []):
        rv = ((src.get("media") or {}).get("reddit_video")) or {}
        if rv.get("duration"):
            return float(rv["duration"])
    return 0.0


def _thumbnail(d: dict) -> str:
    imgs = ((d.get("preview") or {}).get("images")) or []
    if imgs:
        # 取不超过 640 宽的最大预览图，否则用原图
        res = [r for r in imgs[0].get("resolutions", []) if r.get("width", 0) <= 640]
        url = (res[-1] if res else imgs[0].get("source", {})).get("url", "")
        if url:
            return url.replace("&amp;", "&")
    th = d.get("thumbnail") or ""
    return th if th.startswith("http") else ""


def parse_listing(listing: dict, cfg: dict, now: datetime, sub: str = "") -> list[dict]:
    """解析一个 top.json 响应，应用 Reddit 专属过滤（视频/点赞/NSFW/时效）。"""
    r = _rcfg(cfg)
    out: list[dict] = []
    for child in ((listing or {}).get("data") or {}).get("children", []):
        d = child.get("data") or {}
        if not d.get("id") or not is_video_post(d):
            continue
        if r["skip_nsfw"] and d.get("over_18"):
            continue
        ups = to_int(d.get("ups", d.get("score")))
        if ups < r["min_ups"]:
            continue
        published = ts_to_iso(d.get("created_utc"))
        age = age_days(published, now)
        if age is not None and age > r["max_age_days"]:
            continue
        subs = to_int(d.get("subreddit_subscribers"))
        proxy_views = ups * r["proxy_views_per_upvote"]
        tags = ["track_a_inspiration"] if r["mark_track_a"] else []
        tags.append(f"r/{d.get('subreddit') or sub}")
        out.append(make_candidate(
            id=f"reddit_{d['id']}", source="reddit",
            url="https://www.reddit.com" + (d.get("permalink") or f"/comments/{d['id']}/"),
            title=d.get("title", ""), author=d.get("author", ""),
            views=0,                       # Reddit 不提供播放量，如实留 0
            likes=ups, comments=to_int(d.get("num_comments")), followers=subs,
            ratio=compute_ratio(proxy_views, subs), ratio_basis="reddit_proxy",
            duration_sec=_duration(d), published_at=published,
            route="overseas_to_cn", thumbnail=_thumbnail(d), tags=tags))
    return out


def get_oauth_token(cfg: dict, http) -> str:
    """可选：用免费 Reddit 应用凭据（client_credentials，仅应用级只读）换 token。未实测。"""
    r = _rcfg(cfg)
    oa = r.get("oauth") or {}
    resp = http.session.post(
        "https://www.reddit.com/api/v1/access_token",
        auth=(oa["client_id"], oa["client_secret"]),
        data={"grant_type": "client_credentials"}, timeout=http.timeout)
    if resp.status_code != 200 or "access_token" not in resp.json():
        raise RuntimeError(f"Reddit OAuth 换 token 失败：HTTP {resp.status_code}")
    return resp.json()["access_token"]


def fetch(cfg: dict, http, now: datetime) -> list[dict]:
    r = _rcfg(cfg)
    oa = r.get("oauth") or {}
    hosts = list(r["hosts"])
    headers = None
    if oa.get("client_id") and oa.get("client_secret"):
        # 带凭据时走官方 oauth.reddit.com，不会被匿名 403 拦截
        headers = {"Authorization": "bearer " + get_oauth_token(cfg, http)}
        hosts = ["oauth.reddit.com"]
    results: list[dict] = []
    errors: list[str] = []
    ok_any = False
    for sub in r["subreddits"]:
        listing = None
        statuses = []
        for host in hosts:
            path = f"/r/{sub}/top" if headers else f"/r/{sub}/top.json"
            try:
                listing = http.get_json(
                    f"https://{host}{path}", headers=headers,
                    params={"t": r["time_filter"], "limit": min(int(r["per_sub_limit"]), 100), "raw_json": 1})
                break
            except Exception as e:  # 单个 host/板块失败不影响其他
                statuses.append(getattr(e, "status", None))
                errors.append(f"r/{sub}@{host}: {e}")
                log.warning("Reddit 拉取失败 r/%s@%s: %s", sub, host, e)
        if listing is not None:
            ok_any = True
            results.extend(parse_listing(listing, cfg, now, sub))
        elif not ok_any and statuses and all(s in (401, 403) for s in statuses):
            # 第一个板块所有 host 都被拒绝 = 该网络/IP 被 Reddit 拦截，继续请求只会徒增风控风险
            errors.append("匿名访问被 Reddit 拒绝(403)，已提前终止；可在 config 中填写 reddit.oauth 免费应用凭据")
            break
    if not results and errors:
        raise RuntimeError("Reddit 全部失败：" + " | ".join(errors[-3:]))
    return results


def fetch_offline(cfg: dict, now: datetime) -> list[dict]:
    from .. import samples
    out: list[dict] = []
    for sub, listing in samples.reddit_listings(now).items():
        out.extend(parse_listing(listing, cfg, now, sub))
    return out
