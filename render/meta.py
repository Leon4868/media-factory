"""meta.json 生成（严格遵循 docs/CONTRACT.md）。"""
from __future__ import annotations

ROUTES = ("overseas_to_cn", "cn_to_overseas", "ai_original")
CN_PLATFORMS = ["douyin", "xiaohongshu", "bilibili", "kuaishou", "tencent"]


def normalize_route(route: str | None, track: str = "E") -> str:
    """candidates.json 中的 track_a_inspiration 对应 meta 的 ai_original。"""
    if track == "A" and not route:
        return "ai_original"
    if route == "track_a_inspiration":
        return "ai_original"
    if route not in ROUTES:
        raise ValueError(f"未知 route: {route}（可选 {ROUTES}）")
    return route


def target_lang_for(route: str) -> str:
    """成片主语言：出海 -> 英文；搬运回国内 -> 中文；AI 原创默认英文（海外为主）。"""
    return "zh" if route == "overseas_to_cn" else "en"


def default_targets(route: str, account: str = "default") -> list[dict]:
    yt = {"platform": "youtube", "account": account, "lang": "en", "publish_at": None}
    cn = [{"platform": p, "account": account, "lang": "zh", "publish_at": None} for p in CN_PLATFORMS]
    if route == "cn_to_overseas":
        return [yt]
    if route == "overseas_to_cn":
        return cn
    return [yt, *cn]


def build_meta(*, job_id: str, track: str, route: str, copy: dict, ai_generated: bool,
               source_url: str, account: str = "default") -> dict:
    return {
        "job_id": job_id,
        "track": track,
        "route": route,
        "video_path": "video.mp4",
        "cover_path": "cover.jpg",
        "title_en": copy["title_en"], "title_zh": copy["title_zh"],
        "desc_en": copy["desc_en"], "desc_zh": copy["desc_zh"],
        "tags_en": list(copy["tags_en"]), "tags_zh": list(copy["tags_zh"]),
        "ai_generated": bool(ai_generated),
        "source_url": source_url or "",
        "targets": default_targets(route, account),
    }


def validate_meta(m: dict) -> list[str]:
    """返回契约违规列表（空 = 合规）。"""
    errs = []
    req = ["job_id", "track", "route", "video_path", "cover_path", "title_en", "title_zh", "desc_en",
           "desc_zh", "tags_en", "tags_zh", "ai_generated", "source_url", "targets"]
    errs += [f"缺少字段 {k}" for k in req if k not in m]
    if m.get("track") not in ("A", "E"):
        errs.append("track 非 A|E")
    if m.get("route") not in ROUTES:
        errs.append("route 非法")
    plats = {"youtube", "douyin", "xiaohongshu", "bilibili", "kuaishou", "tencent", "x"}
    for t in m.get("targets", []):
        if t.get("platform") not in plats or t.get("lang") not in ("en", "zh") or "publish_at" not in t \
                or "account" not in t:
            errs.append(f"target 非法: {t}")
    return errs
