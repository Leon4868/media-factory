"""候选（candidate）数据结构与通用工具。字段遵守 docs/CONTRACT.md。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

SOURCES = ("reddit", "youtube", "bilibili", "manual")
ROUTES = ("overseas_to_cn", "cn_to_overseas", "track_a_inspiration")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ts_to_iso(ts: float | int | None) -> str:
    """unix 秒 -> ISO8601（UTC）。无效返回空串。"""
    if not ts:
        return ""
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")


def parse_dt(s: str | None) -> datetime | None:
    """宽松解析 ISO8601（支持末尾 Z），无时区视作 UTC。失败返回 None。"""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def age_days(published_at: str | None, now: datetime) -> float | None:
    dt = parse_dt(published_at)
    if dt is None:
        return None
    return max((now - dt).total_seconds() / 86400.0, 0.0)


def to_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def compute_ratio(views: float, followers: float) -> float:
    """播放/粉丝比；粉丝未知返回 0。"""
    if followers and followers > 0 and views and views > 0:
        return round(views / followers, 4)
    return 0.0


_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term",
                    "utm_content", "si", "feature", "share_source", "spm_id_from"}


def normalize_url(url: str) -> str:
    """URL 归一化用于去重：小写主机、去 www/m、去跟踪参数与片段、YouTube 统一为 watch?v=。"""
    if not url:
        return ""
    p = urlparse(url.strip())
    host = (p.netloc or "").lower()
    for prefix in ("www.", "m.", "old."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    path = p.path.rstrip("/")
    q = parse_qs(p.query)
    if host in ("youtu.be",) and path:
        return f"youtube.com/watch?v={path.lstrip('/')}"
    if host.endswith("youtube.com"):
        if path.startswith("/shorts/"):
            return f"youtube.com/watch?v={path.split('/')[2]}"
        if path == "/watch" and "v" in q:
            return f"youtube.com/watch?v={q['v'][0]}"
    q = {k: v for k, v in q.items() if k not in _TRACKING_PARAMS}
    query = urlencode(sorted((k, v[0]) for k, v in q.items()))
    return urlunparse(("", host, path, "", query, "")).lstrip("/")


def make_candidate(*, id: str, source: str, url: str, title: str, author: str = "",
                   views: int = 0, likes: int = 0, followers: int = 0, comments: int = 0,
                   ratio: float = 0.0, ratio_basis: str = "", duration_sec: float = 0,
                   published_at: str = "", route: str = "overseas_to_cn",
                   thumbnail: str = "", tags: list[str] | None = None,
                   selected: bool = False) -> dict:
    """构造符合契约的 candidate。额外字段（thumbnail/tags/ratio_basis/comments）为向后兼容的扩展。"""
    return {
        "id": id,
        "source": source,
        "url": url,
        "title": (title or "").strip(),
        "author": author or "",
        "metrics": {
            "views": int(views or 0),
            "likes": int(likes or 0),
            "followers": int(followers or 0),
            "ratio": float(ratio or 0.0),
            "comments": int(comments or 0),
        },
        "duration_sec": int(round(duration_sec or 0)),
        "published_at": published_at or "",
        "route": route,
        "score": 0.0,
        "selected": bool(selected),
        "thumbnail": thumbnail or "",
        "tags": list(tags or []),
        "ratio_basis": ratio_basis,
    }
