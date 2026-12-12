"""meta.json 校验 / 工具函数。"""
from __future__ import annotations

import json

import pytest

from publish.models import (
    MetaError,
    build_context,
    load_job,
    normalize_tags,
    safe_name,
    validate_job,
)
from publish.tests.helpers import NOW, make_job

FUTURE = "2026-12-20T12:00:00+08:00"


def _targets(**kw):
    base = {"platform": "youtube", "account": "main", "lang": "en", "publish_at": FUTURE}
    base.update(kw)
    return [base]


def test_valid_job_passes(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets())
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert rep.ok, rep.all_errors()


def test_missing_video_is_job_error(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets())
    (d / "video.mp4").unlink()
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert not rep.ok
    assert any("视频文件不存在" in e for e in rep.job_errors)


def test_missing_cover_only_warns(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets())
    (d / "cover.jpg").unlink()
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert rep.ok
    assert any("封面文件不存在" in w for w in rep.warnings)


def test_unknown_platform_and_bad_lang(ws, cfg):
    d = make_job(ws["ready"], "job1", [
        {"platform": "tiktok", "account": "a", "lang": "en", "publish_at": None},
        {"platform": "douyin", "account": "a", "lang": "fr", "publish_at": None},
    ])
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert any("未知平台" in e for e in rep.target_errors[0])
    assert any("lang 必须是 en 或 zh" in e for e in rep.target_errors[1])


def test_empty_title_for_lang(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets(platform="douyin", lang="zh"), title_zh="  ")
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert any("title_zh 为空" in e for e in rep.target_errors[0])


def test_past_publish_at_is_error(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets(publish_at="2026-12-01T12:00:00+08:00"))
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert any("已过期" in e for e in rep.target_errors[0])


def test_lead_time_shorter_than_platform_minimum(ws, cfg):
    # 抖音要求 ≥130 分钟：NOW 后 30 分钟
    d = make_job(ws["ready"], "job1", _targets(platform="douyin", lang="zh", publish_at="2026-12-11T00:30:00+00:00"))
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert any("至少 130 分钟" in e for e in rep.target_errors[0])


def test_too_far_in_future_warns(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets(platform="douyin", lang="zh", publish_at="2027-12-11T00:00:00+00:00"))
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert rep.ok
    assert any("超过 14 天" in w for w in rep.warnings)


def test_naive_time_uses_config_timezone_and_warns(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets(publish_at="2026-12-20 12:00"))
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert rep.ok
    assert any("不带时区" in w for w in rep.warnings)
    ctx = build_context(load_job(d), 0, cfg)
    assert ctx.publish_at.utcoffset().total_seconds() == 8 * 3600


def test_garbage_publish_at(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets(publish_at="明天中午"))
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert any("无法解析时间" in e for e in rep.target_errors[0])


def test_ai_generated_must_be_bool(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets(), ai_generated="yes")
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert any("ai_generated" in e for e in rep.job_errors)


def test_empty_targets(ws, cfg):
    d = make_job(ws["ready"], "job1", [])
    rep = validate_job(load_job(d), cfg, now=NOW)
    assert any("targets" in e for e in rep.job_errors)


def test_platform_filter_ignores_other_targets(ws, cfg):
    d = make_job(ws["ready"], "job1", [
        {"platform": "youtube", "account": "a", "lang": "en", "publish_at": None},
        {"platform": "nope", "account": "a", "lang": "en", "publish_at": None},
    ])
    rep = validate_job(load_job(d), cfg, now=NOW, platforms={"youtube"})
    assert rep.ok


def test_invalid_json_raises_meta_error(ws):
    d = ws["ready"] / "bad"
    d.mkdir()
    (d / "meta.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(MetaError):
        load_job(d)
    with pytest.raises(MetaError):
        load_job(ws["ready"] / "nonexistent")


def test_context_selects_language_and_truncates_title(ws, cfg):
    d = make_job(ws["ready"], "job1", _targets(platform="douyin", lang="zh"), title_zh="标" * 50)
    ctx = build_context(load_job(d), 0, cfg)
    assert ctx.title == "标" * 30                      # 抖音 title_max=30
    assert any("已截断" in w for w in ctx.warnings)
    assert ctx.tags == ["AI", "治愈", "奇观"]
    assert ctx.desc == "中文简介"


def test_normalize_tags_and_safe_name():
    assert normalize_tags(["#AI", " ai ", "", "奇观", "#奇观"]) == ["AI", "奇观"]
    assert safe_name("账号 A") == "账号_A"
    assert safe_name("../../x") == "x" and "/" not in safe_name("a/b\\c")
    with pytest.raises(ValueError):
        safe_name("///")


def test_save_meta_roundtrip(ws):
    from publish.models import save_meta

    d = make_job(ws["ready"], "job1")
    job = load_job(d)
    job.meta["targets"][0]["publish_at"] = "2026-12-14T12:00:00+08:00"
    save_meta(job)
    assert json.loads((d / "meta.json").read_text(encoding="utf-8"))["targets"][0]["publish_at"].startswith("2026-12-14")
