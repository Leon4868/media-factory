"""run：dry-run 流程、真实流程（假适配器）、归档、重试。"""
from __future__ import annotations

import socket
import subprocess

import pytest

from publish import cli, publog
from publish.adapters.base import (
    Adapter,
    AuthError,
    NotImplementedPlatform,
    PublishResult,
    QuotaError,
)
from publish.runner import archive_job, collect_status, run_jobs
from publish.tests.helpers import NOW, make_job, read_meta

FUT = "2026-12-20T12:00:00+08:00"


def _all_targets(at=FUT):
    return [
        {"platform": "youtube", "account": "main", "lang": "en", "publish_at": at},
        {"platform": "douyin", "account": "dy1", "lang": "zh", "publish_at": at},
        {"platform": "xiaohongshu", "account": "xhs1", "lang": "zh", "publish_at": at},
        {"platform": "kuaishou", "account": "ks1", "lang": "zh", "publish_at": at},
        {"platform": "tencent", "account": "wx1", "lang": "zh", "publish_at": at},
        {"platform": "bilibili", "account": "bl1", "lang": "zh", "publish_at": "2026-12-21T12:00:00+08:00"},
        {"platform": "x", "account": "x1", "lang": "en", "publish_at": None},
    ]


@pytest.fixture
def no_network(monkeypatch):
    """dry-run 的硬保证：任何网络连接 / 子进程 / 浏览器启动都会让测试失败。"""
    def boom(*a, **k):
        raise AssertionError("dry-run 不应触网或启动子进程")

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(subprocess, "run", boom)
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", boom)


# ------------------------------------------------------------------ dry-run
def test_dry_run_prints_actions_and_changes_nothing(ws, cfg, no_network):
    d = make_job(ws["ready"], "job1", _all_targets())
    before = (d / "meta.json").read_bytes()
    lines: list[str] = []
    s = run_jobs(cfg, ws["ready"], ws["published"], dry_run=True, now=NOW, out=lines.append)
    text = "\n".join(lines)
    assert s.invalid == 0 and s.exit_code == 0, text
    assert d.is_dir() and (d / "meta.json").read_bytes() == before     # 未移动、未改写
    assert not (ws["published"] / "publish_log.jsonl").exists()          # 未写日志
    # 各平台都给出了将要执行的动作
    assert "privacy    : private  publishAt(UTC): 2026-12-20T04:00:00.000Z" in text
    assert "containsSyntheticMedia: True" in text
    assert "--declaration 内容由AI生成" in text                            # 抖音 AI 声明
    assert "--schedule" in text and "2026-12-20 12:00" in text            # 北京时间
    assert "[x] 以账号" in text
    assert "--tid 21" in text                                             # B 站分区


def test_dry_run_flags_invalid_meta_and_exit_code(ws, cfg, no_network):
    d = make_job(ws["ready"], "job1", _all_targets("2026-12-01T12:00:00+08:00"))   # 已过期
    (d / "video.mp4").unlink()
    lines: list[str] = []
    s = run_jobs(cfg, ws["ready"], ws["published"], dry_run=True, now=NOW, out=lines.append)
    assert s.invalid > 0 and s.exit_code == 1
    assert any("视频文件不存在" in ln for ln in lines)


def test_dry_run_platform_filter(ws, cfg, no_network):
    make_job(ws["ready"], "job1", _all_targets())
    lines: list[str] = []
    run_jobs(cfg, ws["ready"], ws["published"], dry_run=True, platforms={"youtube"}, now=NOW, out=lines.append)
    text = "\n".join(lines)
    assert "[youtube]" in text and "[douyin]" not in text


def test_cli_run_dry_run(ws, capsys, no_network):
    make_job(ws["ready"], "job1", _all_targets("2099-01-01T12:00:00+08:00"))
    rc = cli.main(["run", "--dry-run", "--ready", str(ws["ready"]), "--published", str(ws["published"])])
    out = capsys.readouterr().out
    assert rc == 0 and "[DRY-RUN]" in out and "汇总" in out


def test_ai_false_does_not_declare(ws, cfg, no_network):
    make_job(ws["ready"], "job1", _all_targets(), ai=False)
    lines: list[str] = []
    run_jobs(cfg, ws["ready"], ws["published"], dry_run=True, now=NOW, out=lines.append)
    text = "\n".join(lines)
    assert "--declaration" not in text and "PUBLISH_AI=0" in text
    assert "containsSyntheticMedia: False" in text


# ------------------------------------------------------------------ 真实流程（假适配器）
class Fake(Adapter):
    def __init__(self, platform, behavior):
        super().__init__({})
        self.platform = platform
        self.behavior = behavior
        self.calls = 0

    def describe(self, ctx):
        return []

    def publish(self, ctx):
        self.calls += 1
        return self.behavior(ctx)


def factory_for(behaviors, registry=None):
    registry = registry if registry is not None else {}

    def factory(platform, cfg):
        registry.setdefault(platform, Fake(platform, behaviors[platform]))
        return registry[platform]

    return factory


def ok(ctx):
    return PublishResult(video_id=f"id-{ctx.platform}", url=f"https://example.test/{ctx.platform}", ai_declaration="confirmed")


def test_all_success_archives_job_and_logs(ws, cfg):
    d = make_job(ws["ready"], "job1")
    s = run_jobs(cfg, ws["ready"], ws["published"], now=NOW, out=lambda m: None,
                 adapter_factory=factory_for({"youtube": ok, "douyin": ok}))
    assert s.success == 2 and s.failed == 0 and s.archived == ["job1"]
    assert not d.exists() and (ws["published"] / "job1" / "meta.json").is_file()
    recs = publog.read_records(ws["published"])
    assert {r["platform"] for r in recs} == {"youtube", "douyin"} and all(r["success"] for r in recs)
    assert recs[0]["url"] == "https://example.test/youtube" and recs[0]["video_id"] == "id-youtube"


def test_partial_failure_keeps_job_then_retry_only_failed(ws, cfg):
    d = make_job(ws["ready"], "job1")

    def quota(ctx):
        raise QuotaError("quotaExceeded 示例")

    reg: dict = {}
    s = run_jobs(cfg, ws["ready"], ws["published"], now=NOW, out=lambda m: None,
                 adapter_factory=factory_for({"youtube": quota, "douyin": ok}, reg))
    assert (s.success, s.failed, s.archived) == (1, 1, []) and s.exit_code == 1
    assert d.is_dir()                                                 # 保留在 03_ready
    recs = publog.read_records(ws["published"])
    fail = next(r for r in recs if r["status"] == "failed")
    assert fail["error_type"] == "quota" and "quotaExceeded" in fail["error"]
    assert {r["state"] for r in collect_status(ws["ready"], ws["published"])} == {"failed (quota)", "success"}

    # 修复后重跑：抖音已成功不会重发，只重试 YouTube
    reg2: dict = {}
    s2 = run_jobs(cfg, ws["ready"], ws["published"], now=NOW, out=lambda m: None,
                  adapter_factory=factory_for({"youtube": ok, "douyin": ok}, reg2))
    assert s2.success == 1 and s2.already_done == 1 and s2.archived == ["job1"]
    assert "douyin" not in reg2 and reg2["youtube"].calls == 1
    assert len(publog.read_records(ws["published"])) == 3


def test_auth_error_and_unexpected_exception_are_logged(ws, cfg):
    make_job(ws["ready"], "job1")

    def auth(ctx):
        raise AuthError("token 过期，请重新授权")

    def crash(ctx):
        raise RuntimeError("意外")

    s = run_jobs(cfg, ws["ready"], ws["published"], now=NOW, out=lambda m: None,
                 adapter_factory=factory_for({"youtube": auth, "douyin": crash}))
    assert s.failed == 2
    by = {r["platform"]: r for r in publog.read_records(ws["published"])}
    assert by["youtube"]["error_type"] == "auth"
    assert by["douyin"]["error_type"] == "unexpected" and "RuntimeError" in by["douyin"]["error"]


def test_not_implemented_is_skipped_and_still_archives(ws, cfg):
    targets = [{"platform": "youtube", "account": "m", "lang": "en", "publish_at": None},
               {"platform": "x", "account": "x1", "lang": "en", "publish_at": None}]
    make_job(ws["ready"], "job1", targets)

    def nope(ctx):
        raise NotImplementedPlatform("占位")

    s = run_jobs(cfg, ws["ready"], ws["published"], now=NOW, out=lambda m: None,
                 adapter_factory=factory_for({"youtube": ok, "x": nope}))
    assert (s.success, s.skipped, s.failed) == (1, 1, 0) and s.archived == ["job1"]
    x = next(r for r in publog.read_records(ws["published"]) if r["platform"] == "x")
    assert x["status"] == "skipped" and x["success"] is False and x["error_type"] == "not_implemented"


def test_not_implemented_blocks_archive_when_disallowed(ws, cfg):
    cfg["archive"]["allow_skipped"] = False
    targets = [{"platform": "x", "account": "x1", "lang": "en", "publish_at": None}]
    d = make_job(ws["ready"], "job1", targets)

    def nope(ctx):
        raise NotImplementedPlatform("占位")

    s = run_jobs(cfg, ws["ready"], ws["published"], now=NOW, out=lambda m: None,
                 adapter_factory=factory_for({"x": nope}))
    assert s.archived == [] and d.is_dir()


def test_real_run_with_expired_publish_at_never_calls_adapter(ws, cfg):
    make_job(ws["ready"], "job1", [{"platform": "youtube", "account": "m", "lang": "en",
                                    "publish_at": "2026-12-01T12:00:00+08:00"}])
    reg: dict = {}
    s = run_jobs(cfg, ws["ready"], ws["published"], now=NOW, out=lambda m: None,
                 adapter_factory=factory_for({"youtube": ok}, reg))
    assert s.failed == 1 and "youtube" not in reg
    rec = publog.read_records(ws["published"])[0]
    assert rec["error_type"] == "validation" and "已过期" in rec["error"]


def test_platform_filter_leaves_other_targets_pending(ws, cfg):
    d = make_job(ws["ready"], "job1")
    s = run_jobs(cfg, ws["ready"], ws["published"], platforms={"youtube"}, now=NOW, out=lambda m: None,
                 adapter_factory=factory_for({"youtube": ok, "douyin": ok}))
    assert s.success == 1 and s.archived == [] and d.is_dir()      # 抖音还没发，不归档


def test_no_move_option(ws, cfg):
    d = make_job(ws["ready"], "job1")
    s = run_jobs(cfg, ws["ready"], ws["published"], move=False, now=NOW, out=lambda m: None,
                 adapter_factory=factory_for({"youtube": ok, "douyin": ok}))
    assert s.success == 2 and s.archived == [] and d.is_dir()


def test_archive_never_overwrites_existing(ws):
    make_job(ws["ready"], "job1")
    (ws["published"] / "job1").mkdir(parents=True)
    (ws["published"] / "job1" / "old.txt").write_text("keep", encoding="utf-8")
    dest = archive_job(ws["ready"] / "job1", ws["published"], NOW)
    assert dest.name.startswith("job1__") and (ws["published"] / "job1" / "old.txt").read_text() == "keep"
    assert (dest / "video.mp4").is_file()


def test_status_command(ws, capsys):
    make_job(ws["ready"], "job1", _all_targets()[:2])
    rc = cli.main(["status", "--ready", str(ws["ready"]), "--published", str(ws["published"])])
    out = capsys.readouterr().out
    assert rc == 0 and "job1" in out and "pending" in out and "youtube" in out
