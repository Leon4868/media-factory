"""publish_log.jsonl 追加与读取。"""
from __future__ import annotations

import json

from publish import publog


def _rec(job="j1", platform="youtube", account="main", status="success", **kw):
    return publog.make_record(job_id=job, platform=platform, account=account, lang="en", status=status, **kw)


def test_append_creates_dir_and_is_append_only(tmp_path):
    pub = tmp_path / "nested" / "04_published"
    p1 = publog.append_record(pub, _rec(video_id="abc", url="https://youtube.com/shorts/abc"))
    publog.append_record(pub, _rec(job="j2", status="failed", error="配额超限", error_type="quota"))
    lines = p1.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first, second = (json.loads(x) for x in lines)
    assert first["success"] is True and first["url"].endswith("abc")
    assert second["success"] is False and second["error_type"] == "quota"
    assert "配额超限" in lines[1]                     # ensure_ascii=False，中文不转义
    publog.append_record(pub, _rec(job="j3"))
    assert len(p1.read_text(encoding="utf-8").splitlines()) == 3


def test_record_has_required_fields():
    rec = _rec(publish_at="2026-12-14T12:00:00+08:00", ai_generated=True, ai_declaration="confirmed")
    for key in ("ts", "job_id", "platform", "account", "status", "success", "publish_at",
                "video_id", "url", "error", "error_type", "ai_generated", "ai_declaration"):
        assert key in rec
    assert rec["ts"].endswith("+00:00")


def test_read_skips_corrupt_lines(tmp_path):
    path = publog.log_path(tmp_path)
    path.write_text(json.dumps(_rec()) + "\n{broken\n\n" + json.dumps(_rec(job="j2")) + "\n", encoding="utf-8")
    assert [r["job_id"] for r in publog.read_records(tmp_path)] == ["j1", "j2"]
    assert publog.read_records(tmp_path / "missing") == []


def test_resolved_keys_ignores_failures_and_prefers_latest(tmp_path):
    recs = [
        _rec(status="failed", error="x"),
        _rec(platform="douyin", account="dy", status="success"),
        _rec(platform="x", account="x1", status="skipped"),
        _rec(job="other"),
    ]
    keys = publog.resolved_keys(recs, "j1")
    assert set(keys) == {("douyin", "dy"), ("x", "x1")}
    last = publog.last_status(recs, "j1")
    assert last[("youtube", "main")]["status"] == "failed"
