"""国内适配层：命令构造、AI 声明判定、cookie 路径、启动器自检。不联网、不启浏览器。"""
from __future__ import annotations

import subprocess

import pytest

from publish.adapters import domestic
from publish.adapters.base import AuthError
from publish.adapters.biliup_adapter import BVID_RE, build_biliup_args
from publish.config import COOKIES_DIR, SAU_VENV_DIR, VENDOR_SAU_DIR
from publish.models import build_context, load_job
from publish.tests.helpers import make_job


def _ctx(ws, cfg, platform, ai=True, publish_at="2026-12-14T12:00:00-05:00", **meta):
    d = make_job(ws["ready"], f"job_{platform}", [{"platform": platform, "account": "acc", "lang": "zh",
                                                   "publish_at": publish_at}], ai=ai, **meta)
    return build_context(load_job(d), 0, cfg)


def _opt(args, name):
    return args[args.index(name) + 1]


def test_douyin_args(ws, cfg):
    ctx = _ctx(ws, cfg, "douyin")
    a = domestic.build_sau_args(ctx, cfg)
    assert a[:2] == ["douyin", "upload-video"]
    assert _opt(a, "--account") == "acc" and _opt(a, "--file").endswith("video.mp4")
    assert _opt(a, "--schedule") == "2026-12-15 01:00"               # 12-14 12:00 EST == 北京 12-15 01:00
    assert _opt(a, "--declaration") == "内容由AI生成"
    assert _opt(a, "--tags") == "AI,治愈,奇观" and _opt(a, "--thumbnail").endswith("cover.jpg")
    assert "--headless" in a


def test_no_declaration_flag_when_not_ai(ws, cfg):
    assert "--declaration" not in domestic.build_sau_args(_ctx(ws, cfg, "douyin", ai=False), cfg)


def test_immediate_publish_has_no_schedule(ws, cfg):
    assert "--schedule" not in domestic.build_sau_args(_ctx(ws, cfg, "kuaishou", publish_at=None), cfg)


def test_xhs_tags_capped_and_commas_removed(ws, cfg):
    tags = [f"t{i}" for i in range(15)] + ["a,b"]
    ctx = _ctx(ws, cfg, "xiaohongshu", tags_zh=tags)
    a = domestic.build_sau_args(ctx, cfg)
    assert len(_opt(a, "--tags").split(",")) == 10
    ctx2 = _ctx(ws, cfg, "douyin", tags_zh=["a,b", "c"])
    assert _opt(domestic.build_sau_args(ctx2, cfg), "--tags") == "ab,c"


def test_bilibili_requires_tid_and_desc(ws, cfg):
    ctx = _ctx(ws, cfg, "bilibili", desc_zh="")
    a = domestic.build_sau_args(ctx, cfg)
    assert _opt(a, "--tid") == "21" and _opt(a, "--desc") == ctx.title      # 空简介回退为标题
    assert "--headless" not in a and "--headed" not in a                    # B 站走 biliup，无浏览器参数


def test_headed_option(ws, cfg):
    cfg["domestic"]["headless"] = False
    assert "--headed" in domestic.build_sau_args(_ctx(ws, cfg, "tencent"), cfg)


def test_ai_declaration_interpretation():
    f = domestic.interpret_ai_declaration
    assert f("douyin", False, "") == "not_needed"
    assert f("douyin", True, "[publish-wrapper] AI_DECLARATION=confirmed platform=douyin") == "confirmed"
    assert f("douyin", True, "nothing") == "unconfirmed"
    assert f("tencent", True, "🏷️ 视频标注已选择：含AI生成内容") == "confirmed"
    assert f("tencent", True, "设置视频标注失败") == "unconfirmed"
    assert f("xiaohongshu", True, "AI_DECLARATION=attempted platform=xiaohongshu") == "attempted_unverified"
    assert f("xiaohongshu", True, "AI_DECLARATION=failed") == "failed_manual_required"
    assert f("kuaishou", True, "") == "manual_required" and f("bilibili", True, "") == "manual_required"


def test_unsupported_policy_fail_blocks_publish(ws, cfg):
    cfg["ai_declaration"]["unsupported_policy"] = "fail"
    ad = domestic.DomesticAdapter(cfg, "kuaishou")
    ctx = _ctx(ws, cfg, "kuaishou")
    errs, _ = ad.check(ctx)
    assert any("拒绝发布" in e for e in errs)
    cfg["ai_declaration"]["unsupported_policy"] = "warn"
    errs, warns = ad.check(ctx)
    assert not [e for e in errs if "拒绝" in e] and any("手动补勾" in w for w in warns)


def test_cookie_path_layout():
    p = domestic.cookie_file("douyin", "我的号 1")
    assert p == COOKIES_DIR / "douyin" / "我的号_1.json"


def test_publish_without_cookie_fails_fast_without_spawning(ws, cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(domestic, "COOKIES_DIR", tmp_path)

    def boom(*a, **k):
        raise AssertionError("不应启动子进程")

    monkeypatch.setattr(subprocess, "Popen", boom)
    ad = domestic.DomesticAdapter(cfg, "douyin")
    with pytest.raises(AuthError) as ei:
        ad.publish(_ctx(ws, cfg, "douyin"))
    assert "python -m publish login douyin --account acc" in str(ei.value)


def test_describe_shows_launcher_command(ws, cfg):
    lines = domestic.DomesticAdapter(cfg, "douyin").describe(_ctx(ws, cfg, "douyin"))
    text = "\n".join(lines)
    assert "_sau_launcher.py" in text and "upload-video" in text and "PUBLISH_AI=1" in text


def test_biliup_args_and_bvid():
    # biliup 路径：--dtime 为 10 位时间戳；转载时带 --source
    import tempfile
    from pathlib import Path
    from publish.tests.helpers import default_cfg

    cfg = default_cfg()
    cfg["domestic"]["bilibili"]["copyright"] = 2
    with tempfile.TemporaryDirectory() as td:
        ready = Path(td)
        d = make_job(ready, "jb", [{"platform": "bilibili", "account": "bl", "lang": "zh",
                                    "publish_at": "2026-12-20T12:00:00+08:00"}], source_url="https://example.com/v")
        ctx = build_context(load_job(d), 0, cfg)
        a = build_biliup_args(ctx, cfg, biliup="biliup")
    assert a[0] == "biliup" and a[1] == "-u" and a[3] == "upload"
    assert _opt(a, "--dtime") == "1797739200" and len(_opt(a, "--dtime")) == 10
    assert _opt(a, "--copyright") == "2" and _opt(a, "--source") == "https://example.com/v"
    assert BVID_RE.search("上传成功 bvid: BV1xx411c7mD done").group(1) == "BV1xx411c7mD"


@pytest.mark.skipif(not (SAU_VENV_DIR.exists() and (VENDOR_SAU_DIR / "sau_cli.py").is_file()),
                    reason="未执行 setup-domestic（无 publish/.venv_sau）")
@pytest.mark.parametrize("platform", ["douyin", "xiaohongshu", "kuaishou", "tencent", "bilibili"])
def test_built_args_are_accepted_by_real_upstream_parser(ws, cfg, platform):
    """用上游真实的 argparse 解析我们生成的参数（只解析、不执行，不联网）。"""
    ctx = _ctx(ws, cfg, platform)
    rc, out = domestic.run_launcher(cfg, ["--parse-only", *domestic.build_sau_args(ctx, cfg)], timeout=180)
    if "ModuleNotFoundError" in out:
        pytest.skip("publish/.venv_sau 依赖未装全，请重新运行 setup-domestic")
    assert rc == 0 and f"PARSE_OK platform={platform} action=upload-video" in out, out


@pytest.mark.skipif(not (SAU_VENV_DIR.exists() and (VENDOR_SAU_DIR / "sau_cli.py").is_file()),
                    reason="未执行 setup-domestic（无 publish/.venv_sau）")
def test_launcher_selfcheck_applies_all_patches(cfg):
    """真实导入上游并确认三处 AI 声明 patch 全部命中（不联网、不启动浏览器）。"""
    ok, out = domestic.selfcheck(cfg)
    if "ModuleNotFoundError" in out:
        pytest.skip("publish/.venv_sau 依赖未装全，请重新运行 setup-domestic")
    assert ok, out
    for key in ("douyin_ai: patched", "tencent_ai: patched", "xiaohongshu_ai: patched", "cookie_paths: ok"):
        assert key in out, out
