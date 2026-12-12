"""打分与硬过滤。

score = 100 × Σ(权重_i × 分项_i) / Σ权重，分项均在 [0,1]：
- ratio      播放/粉丝比（对数归一化，按口径取不同满分点）；无 ratio 时用播放量对数
- freshness  时效曲线（分段线性，默认 7~30 天满分）
- duration   时长曲线（默认 10~50s 满分，未知给 unknown_duration_score）
- engagement (点赞+评论)/播放；无播放量(Reddit)时用 评论/点赞 近似
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from .models import age_days

DEFAULT_SCORING: dict[str, Any] = {
    "weights": {"ratio": 0.4, "freshness": 0.2, "duration": 0.2, "engagement": 0.2},
    "ratio_caps": {"followers": 10.0, "channel_median": 5.0, "reddit_proxy": 0.3, "default": 10.0},
    "views_cap": 5_000_000,
    "engagement_cap": 0.08,
    "source_engagement_caps": {},
    "unknown_engagement_score": None,
    "unknown_freshness_score": None,
    "unknown_duration_score": 0.6,
    "shorts_duration_score": None,
    "freshness_curve": [[0, 0.6], [3, 0.85], [7, 1.0], [30, 1.0], [90, 0.3], [365, 0.1]],
    "duration_curve": [[0, 0.0], [5, 0.3], [10, 1.0], [50, 1.0], [90, 0.5], [180, 0.15]],
}

DEFAULT_FILTERS = {"min_duration_sec": 0, "max_duration_sec": 180, "max_age_days": 60}


def interp(curve: list, x: float) -> float:
    """分段线性插值，x 超出范围取端点值。"""
    pts = sorted((float(a), float(b)) for a, b in curve)
    if not pts:
        return 0.0
    if x <= pts[0][0]:
        return pts[0][1]
    if x >= pts[-1][0]:
        return pts[-1][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            if x1 == x0:
                return y1
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def _log_norm(value: float, cap: float) -> float:
    """log10(1+value)/log10(1+cap)，截断到 [0,1]。"""
    if value <= 0 or cap <= 0:
        return 0.0
    return min(1.0, math.log10(1 + value) / math.log10(1 + cap))


def _scfg(cfg: dict | None) -> dict:
    s = dict(DEFAULT_SCORING)
    user = (cfg or {}).get("scoring") or {}
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(s.get(k), dict):
            s[k] = {**s[k], **v}
        else:
            s[k] = v
    return s


def score_parts(c: dict, cfg: dict | None, now: datetime) -> dict[str, float]:
    s = _scfg(cfg)
    m = c.get("metrics") or {}
    views, likes, comments = m.get("views", 0) or 0, m.get("likes", 0) or 0, m.get("comments", 0) or 0
    ratio = m.get("ratio", 0) or 0

    # 1) 播放/粉丝比
    if ratio > 0:
        caps = s["ratio_caps"]
        cap = caps.get(c.get("ratio_basis") or "", caps.get("default", 10.0))
        p_ratio = _log_norm(ratio, cap)
    else:
        p_ratio = _log_norm(views, s["views_cap"])

    # 2) 时效（发布时间未知时可配置中性分，未配置回落 0.5）
    age = age_days(c.get("published_at"), now)
    if age is not None:
        p_fresh = interp(s["freshness_curve"], age)
    elif s.get("unknown_freshness_score") is not None:
        p_fresh = float(s["unknown_freshness_score"])
    else:
        p_fresh = 0.5

    # 3) 时长（YouTube Shorts 未知秒数可单独配置权重，未配则回落 unknown_duration_score）
    dur = c.get("duration_sec") or 0
    if dur > 0:
        p_dur = interp(s["duration_curve"], dur)
    elif s.get("shorts_duration_score") is not None and "shorts" in (c.get("tags") or []):
        p_dur = float(s["shorts_duration_score"])
    else:
        p_dur = s["unknown_duration_score"]

    # 4) 互动率（支持按来源配置上限，web 降级无点赞字段时可给中性分，回落到全局 engagement_cap）
    src_caps = s.get("source_engagement_caps") or {}
    eng_cap = float(src_caps.get(c.get("source") or "", s["engagement_cap"]) or s["engagement_cap"])
    if likes == 0 and comments == 0 and s.get("unknown_engagement_score") is not None and "web" in (c.get("tags") or []):
        p_eng = float(s["unknown_engagement_score"])
    elif views > 0:
        p_eng = min(1.0, ((likes + comments) / views) / eng_cap)
    elif likes > 0:
        p_eng = min(1.0, (comments / likes) / 0.1)   # Reddit：评论/点赞，约 0.1 视为高讨论度
    else:
        p_eng = 0.0
    return {"ratio": round(p_ratio, 4), "freshness": round(p_fresh, 4),
            "duration": round(p_dur, 4), "engagement": round(p_eng, 4)}


def score_candidate(c: dict, cfg: dict | None, now: datetime) -> float:
    s = _scfg(cfg)
    parts = score_parts(c, cfg, now)
    w = s["weights"]
    total_w = sum(float(w.get(k, 0)) for k in parts) or 1.0
    val = sum(float(w.get(k, 0)) * v for k, v in parts.items()) / total_w
    return round(100.0 * val, 2)


def apply_scores(cands: list[dict], cfg: dict | None, now: datetime) -> list[dict]:
    for c in cands:
        c["score"] = score_candidate(c, cfg, now)
    return cands


def passes_filters(c: dict, cfg: dict | None, now: datetime) -> bool:
    """全局硬过滤：时长上下限（未知时长放行）与最大发布天数。"""
    f = {**DEFAULT_FILTERS, **((cfg or {}).get("filters") or {})}
    dur = c.get("duration_sec") or 0
    if dur > 0 and not (f["min_duration_sec"] <= dur <= f["max_duration_sec"]):
        return False
    age = age_days(c.get("published_at"), now)
    if age is not None and age > f["max_age_days"]:
        return False
    return True
