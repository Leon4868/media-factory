from datetime import timedelta

from radar.models import make_candidate
from radar.scoring import (DEFAULT_SCORING, apply_scores, interp, passes_filters,
                           score_candidate, score_parts)


def _c(now, **kw):
    base = dict(id="x", source="bilibili", url="https://x/1", title="t", views=100_000, likes=8_000,
                followers=10_000, ratio=10.0, ratio_basis="followers", duration_sec=30,
                published_at=(now - timedelta(days=10)).isoformat())
    base.update(kw)
    return make_candidate(**base)


def test_interp_piecewise():
    curve = [[0, 0], [10, 1], [50, 1], [100, 0]]
    assert interp(curve, -5) == 0
    assert interp(curve, 5) == 0.5
    assert interp(curve, 30) == 1
    assert interp(curve, 75) == 0.5
    assert interp(curve, 999) == 0


def test_duration_sweet_spot_beats_long(now):
    short = score_candidate(_c(now, duration_sec=30), None, now)
    long_ = score_candidate(_c(now, duration_sec=170), None, now)
    assert short > long_


def test_freshness_7_30_days_beats_brand_new_and_stale(now):
    mid = _c(now, published_at=(now - timedelta(days=15)).isoformat())
    new = _c(now, published_at=(now - timedelta(hours=3)).isoformat())
    old = _c(now, published_at=(now - timedelta(days=80)).isoformat())
    assert score_parts(mid, None, now)["freshness"] == 1.0
    assert score_candidate(mid, None, now) > score_candidate(new, None, now)
    assert score_candidate(mid, None, now) > score_candidate(old, None, now)


def test_higher_ratio_scores_higher(now):
    hi = _c(now, ratio=8.0)
    lo = _c(now, ratio=0.2)
    assert score_candidate(hi, None, now) > score_candidate(lo, None, now)


def test_ratio_falls_back_to_views_when_missing(now):
    big = _c(now, ratio=0, ratio_basis="", views=4_000_000)
    small = _c(now, ratio=0, ratio_basis="", views=2_000)
    assert score_parts(big, None, now)["ratio"] > score_parts(small, None, now)["ratio"]


def test_engagement_component(now):
    hi = _c(now, views=100_000, likes=9_000)
    lo = _c(now, views=100_000, likes=100)
    assert score_parts(hi, None, now)["engagement"] == 1.0
    assert score_parts(lo, None, now)["engagement"] < 0.1


def test_reddit_without_views_uses_comment_like_ratio(now):
    c = _c(now, source="reddit", views=0, likes=10_000, comments=1_500, ratio=0.3, ratio_basis="reddit_proxy")
    assert score_parts(c, None, now)["engagement"] == 1.0


def test_unknown_duration_is_neutral(now):
    c = _c(now, duration_sec=0)
    assert score_parts(c, None, now)["duration"] == DEFAULT_SCORING["unknown_duration_score"]


def test_weights_configurable(now):
    c = _c(now, duration_sec=170)   # 时长分很低
    only_ratio = {"scoring": {"weights": {"ratio": 1, "freshness": 0, "duration": 0, "engagement": 0}}}
    only_dur = {"scoring": {"weights": {"ratio": 0, "freshness": 0, "duration": 1, "engagement": 0}}}
    assert score_candidate(c, only_ratio, now) > score_candidate(c, only_dur, now)


def test_score_range_and_apply(now):
    cs = apply_scores([_c(now), _c(now, id="y", views=0, likes=0, ratio=0, duration_sec=0, published_at="")], None, now)
    assert all(0 <= c["score"] <= 100 for c in cs)


def test_filters(now):
    assert passes_filters(_c(now), None, now)
    assert not passes_filters(_c(now, duration_sec=600), None, now)
    assert not passes_filters(_c(now, published_at=(now - timedelta(days=200)).isoformat()), None, now)
    assert passes_filters(_c(now, duration_sec=0), None, now)        # 时长未知放行
    assert not passes_filters(_c(now, duration_sec=30), {"filters": {"min_duration_sec": 40}}, now)


def test_shorts_duration_and_source_engagement_caps(now):
    yt = _c(now, source="youtube", duration_sec=0, views=100_000, likes=3_500, ratio=5.0,
            ratio_basis="channel_median", tags=["rss", "shorts"])
    # 默认配置保持未知时长分与全局互动上限
    base_parts = score_parts(yt, None, now)
    assert base_parts["duration"] == DEFAULT_SCORING["unknown_duration_score"]
    assert base_parts["engagement"] < 0.5
    # 启用 shorts_duration_score、按来源互动上限与 web 降级中性分
    sc = {"scoring": {"shorts_duration_score": 0.95, "unknown_engagement_score": 0.55,
                      "unknown_freshness_score": 0.75, "source_engagement_caps": {"youtube": 0.035}}}
    tuned = score_parts(yt, sc, now)
    assert tuned["duration"] == 0.95 and tuned["engagement"] == 1.0
    yt_web = _c(now, source="youtube", duration_sec=0, views=100_000, likes=0, ratio=5.0,
                ratio_basis="channel_median", published_at="", tags=["web", "shorts"])
    wp = score_parts(yt_web, sc, now)
    assert wp["engagement"] == 0.55 and wp["freshness"] == 0.75
