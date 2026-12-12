from radar import dedup
from radar.models import make_candidate, normalize_url
from radar.pipeline import process


def _c(id, url, score=10.0, source="reddit"):
    c = make_candidate(id=id, source=source, url=url, title=id)
    c["score"] = score
    return c


def test_normalize_url_variants():
    a = normalize_url("https://www.youtube.com/watch?v=abc123&utm_source=x")
    b = normalize_url("https://youtu.be/abc123?si=zzz")
    c = normalize_url("https://m.youtube.com/shorts/abc123")
    assert a == b == c == "youtube.com/watch?v=abc123"
    assert normalize_url("https://www.bilibili.com/video/BV1x/?spm_id_from=1#t") == "bilibili.com/video/BV1x"


def test_dedupe_by_id_and_url_keeps_higher_score():
    cs = [_c("a", "https://e.com/1", 5), _c("a", "https://e.com/other", 9),
          _c("b", "https://www.e.com/1/", 7), _c("c", "https://e.com/3", 1)]
    out = dedup.dedupe(cs)
    ids = [c["id"] for c in out]
    # a 与 b 通过 id/url 被判为同一条，保留得分最高的
    assert len(out) == 2 and "c" in ids
    assert max(c["score"] for c in out if c["id"] != "c") == 9


def test_seen_roundtrip_and_filter(tmp_path):
    p = tmp_path / "seen.json"
    seen = dedup.load_seen(p)               # 不存在 -> 空
    assert seen["items"] == {}
    cs = [_c("a", "https://e.com/1"), _c("b", "https://e.com/2")]
    dedup.save_seen(p, dedup.mark_seen(cs[:1], seen))
    seen2 = dedup.load_seen(p)
    assert "a" in seen2["items"] and seen2["items"]["a"]["first_seen"]
    left = dedup.filter_seen(cs, seen2)
    assert [c["id"] for c in left] == ["b"]
    # 相同 URL 不同 id 也算见过
    assert dedup.is_seen(_c("zzz", "https://www.e.com/1/"), seen2)


def test_corrupt_seen_is_ignored(tmp_path):
    p = tmp_path / "seen.json"
    p.write_text("{not json", encoding="utf-8")
    assert dedup.load_seen(p)["items"] == {}


def test_process_manual_ignores_hard_filters(now, cfg):
    old_long = make_candidate(id="m2", source="manual", url="https://e.com/old", title="m", selected=True,
                              duration_sec=900, published_at="2020-01-01T00:00:00+00:00")
    out = process([old_long], cfg, now, None, limit=5)
    assert [c["id"] for c in out] == ["m2"]


def test_process_manual_bypasses_seen_and_limit(now, cfg):
    manual = make_candidate(id="m1", source="manual", url="https://e.com/m", title="m", selected=True,
                            duration_sec=30, published_at=now.isoformat())
    autos = [make_candidate(id=f"r{i}", source="reddit", url=f"https://e.com/{i}", title="x",
                            likes=5000 + i, ratio=0.1, ratio_basis="reddit_proxy", duration_sec=30,
                            published_at=now.isoformat()) for i in range(5)]
    seen = {"version": 1, "items": {"r0": {"url": "https://e.com/0"}, "m1": {"url": "https://e.com/m"}}}
    out = process([manual] + autos, cfg, now, seen, limit=2)
    ids = [c["id"] for c in out]
    assert ids[0] == "m1"                       # manual 排最前且不受 seen 影响
    assert "r0" not in ids                      # 已推荐过的被过滤
    assert len(ids) == 3                        # manual + limit=2


def test_process_per_author_limit(now, cfg):
    cands = [
        make_candidate(id=f"b{i}", source="bilibili", url=f"https://b/{i}", title=f"t{i}",
                       author="高产UP", views=100_000 + i * 1000, followers=10_000, ratio=10.0 + i,
                       ratio_basis="followers", duration_sec=30, published_at=now.isoformat())
        for i in range(5)
    ] + [
        make_candidate(id="other", source="bilibili", url="https://b/other", title="o",
                       author="另一UP", views=80_000, followers=10_000, ratio=8.0,
                       ratio_basis="followers", duration_sec=30, published_at=now.isoformat())
    ]
    cfg_cap = {**cfg, "run": {**cfg["run"], "per_author_limit": 2}}
    out = process(cands, cfg_cap, now, None, limit=10)
    assert [c["author"] for c in out].count("高产UP") == 2
    assert "other" in [c["id"] for c in out]
