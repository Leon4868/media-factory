"""render 模块测试（真实调用 ffmpeg，不依赖网络；TTS 用例联网则真跑，失败则验证降级）。"""
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

from render import config as C
from render.concat import collect_clips, concat_clips
from render.copywriter import GeminiCopywriter, RuleCopywriter, get_copywriter
from render.ffutil import probe, run_ffmpeg
from render.filters import build_filtergraph, sample_params, watermark_chain
from render.meta import build_meta, default_targets, normalize_route, validate_meta
from render.pipeline import Job, render_job
from render.selftest import assert_output, make_test_bgm, make_test_video, run_selftest
from render.subtitles import build_ass, split_cue, wrap_text


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("render")
    c = C.deep_merge(C.load_config(), {
        "workspace_dir": str(tmp / "ws"),
        "assets": {"bgm_dir": str(tmp / "bgm")},
        "copywriter": {"provider": "rule"},
        "seed": 7,
    })
    c["_tmp"] = tmp
    return c


# ---------- 纯函数单测 ----------
def test_params_reproducible_and_in_range():
    d = C.DEFAULTS["dedupe"]
    a = sample_params(random.Random(1), d)
    b = sample_params(random.Random(1), d)
    c = sample_params(random.Random(2), d)
    assert a == b and a != c
    assert d["speed"][0] <= a["speed"] <= d["speed"][1]
    assert d["zoom"][0] <= a["zoom"] <= d["zoom"][1]
    neutral = sample_params(random.Random(1), {**d, "enabled": False})
    assert neutral["speed"] == 1.0 and neutral["zoom"] == 1.0


def test_watermark_chain_modes():
    for mode in ("blur", "cover", "delogo"):
        g = watermark_chain("0:v", "out", [{"x": .7, "y": .05, "w": .2, "h": .1, "mode": mode}], 1280, 720)
        assert g[-1].endswith("[out]")
    assert watermark_chain("0:v", "out", [], 1280, 720) == ["[0:v]null[out]"]


def test_filtergraph_contains_all_stages(cfg):
    p = sample_params(random.Random(3), {**cfg["dedupe"], "mirror": "always"})
    g = build_filtergraph(src_w=1280, src_h=720, params=p, cfg=cfg, ass_name="subs.ass", has_audio=True,
                          tts_idx=1, bgm_idx=2, silent_idx=None)
    for k in ("hflip", "crop=", "setpts=PTS/", "gblur", "eq=", "hue=", "ass=subs.ass",
              "sidechaincompress", "amix", "[vout]", "[aout]"):
        assert k in g, k


def test_ass_and_wrap():
    assert wrap_text("这是一个很长的中文标题用来测试折行", 10, 20) == ["这是一个很长的中文标", "题用来测试折行"]
    assert all(len(x) <= 20 for x in wrap_text("an english sentence that is quite long indeed yes", 10, 20))
    cues = split_cue(0, 6, "第一句话。第二句话，稍微长一点点。第三句！", 14, 32)
    assert cues and abs(cues[-1][1] - 6) < 1e-6
    ass = build_ass(width=1080, height=1920, font="Microsoft YaHei", hook_text="太神奇了 Wow",
                    hook_cfg=C.DEFAULTS["hook"], hook_end=5, cues=cues, sub_cfg=C.DEFAULTS["subtitle"])
    assert "Style: Hook" in ass and "太神奇了 Wow" in ass and ass.count("Dialogue:") == 1 + len(cues)


def test_meta_targets_and_contract():
    assert [t["platform"] for t in default_targets("cn_to_overseas")] == ["youtube"]
    assert {t["platform"] for t in default_targets("overseas_to_cn")} == {
        "douyin", "xiaohongshu", "bilibili", "kuaishou", "tencent"}
    assert all(t["lang"] == "zh" for t in default_targets("overseas_to_cn"))
    assert len(default_targets("ai_original")) == 6
    assert normalize_route("track_a_inspiration", "E") == "ai_original"
    cp = RuleCopywriter().generate({"title": "Cat jumps", "ai_generated": True}, random.Random(1))
    m = build_meta(job_id="x", track="A", route="ai_original", copy=cp, ai_generated=True, source_url="")
    assert validate_meta(m) == [] and m["ai_generated"] is True
    assert all(t["publish_at"] is None for t in m["targets"])


def test_rule_copywriter_bilingual():
    cw = RuleCopywriter()
    zh = cw.generate({"title": "这只猫居然会开门", "author": "某某"}, random.Random(1))
    en = cw.generate({"title": "Amazing cat opens the door", "author": "bob"}, random.Random(1))
    assert zh["title_zh"].startswith("这只猫") and en["title_en"].startswith("Amazing")
    for d in (zh, en):
        assert d["tags_en"] and d["tags_zh"] and d["hook_en"] and d["hook_zh"] and d["narration_zh"]
    assert cw.translate(["hi"], "zh") is None  # 规则模板不翻译


def test_gemini_fallback_on_failure(monkeypatch):
    g = GeminiCopywriter("fake-key")
    monkeypatch.setattr(g, "_call", lambda prompt: (_ for _ in ()).throw(RuntimeError("network down")))
    out = g.generate({"title": "Hello world"}, random.Random(1))
    assert out["title_en"] and out["tags_zh"]  # 降级成功
    assert g.translate(["a"], "zh") is None


def test_gemini_success_path(monkeypatch):
    g = GeminiCopywriter("fake-key")
    monkeypatch.setattr(g, "_call", lambda p: json.dumps({"title_en": "GEM TITLE", "tags_en": ["a", "b"], "bogus": 1}))
    out = g.generate({"title": "Hello"}, random.Random(1))
    assert out["title_en"] == "GEM TITLE" and out["tags_en"] == ["a", "b"] and out["title_zh"]


def test_get_copywriter_selection(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    base = C.deep_merge(C.DEFAULTS, {"copywriter": {"gemini": {"api_key": None}}})
    assert get_copywriter(base).name == "rule"
    assert get_copywriter(C.deep_merge(base, {"copywriter": {"gemini": {"api_key": "k"}}})).name == "gemini"


# ---------- 真实 ffmpeg 端到端 ----------
def test_e2e_landscape_with_bgm_and_watermark(cfg):
    t = cfg["_tmp"]
    c = C.deep_merge(cfg, {"dedupe": {"watermark_regions": [
        {"x": .7, "y": .03, "w": .25, "h": .08, "mode": "blur"},
        {"x": .02, "y": .9, "w": .2, "h": .06, "mode": "cover"}]}})
    make_test_bgm(c, t / "bgm")
    src = make_test_video(c, t / "land.mp4", dur=5)
    res = render_job(Job(job_id="t_land", input=str(src), route="cn_to_overseas",
                         title="太神奇了 Wow 99%"), c)
    assert_output(c, res, 5.0, "E")
    assert res["bgm"] is True
    meta = json.loads((Path(res["ready_dir"]) / "meta.json").read_text(encoding="utf-8"))
    assert [x["platform"] for x in meta["targets"]] == ["youtube"] and meta["ai_generated"] is False


def test_e2e_reproducible_with_seed(cfg):
    t = cfg["_tmp"]
    src = make_test_video(cfg, t / "rep.mp4", dur=3)
    r1 = render_job(Job(job_id="t_rep1", input=str(src), seed=99), cfg)
    r2 = render_job(Job(job_id="t_rep2", input=str(src), seed=99), cfg)
    r3 = render_job(Job(job_id="t_rep3", input=str(src), seed=100), cfg)
    assert r1["params"] == r2["params"] != r3["params"]


def test_e2e_portrait_no_audio_overseas_to_cn(cfg):
    """竖屏无音轨 -> 补静音；route=overseas_to_cn -> 中文 + 5 个国内平台。"""
    t = cfg["_tmp"]
    src = make_test_video(cfg, t / "port.mp4", size="720x1280", dur=4, audio=False)
    res = render_job(Job(job_id="t_port", input=str(src), route="overseas_to_cn", title="Amazing cat"), cfg)
    assert_output(cfg, res, 4.0, "E")
    meta = json.loads((Path(res["ready_dir"]) / "meta.json").read_text(encoding="utf-8"))
    assert len(meta["targets"]) == 5 and all(x["lang"] == "zh" for x in meta["targets"])


def test_metadata_stripped(cfg):
    t = cfg["_tmp"]
    src = t / "meta_src.mp4"
    run_ffmpeg(cfg, ["-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=2", "-metadata",
                     "title=SECRET_TITLE", "-metadata", "comment=SECRET_COMMENT", "-c:v", "libx264", str(src)])
    res = render_job(Job(job_id="t_meta", input=str(src)), cfg)
    data = Path(res["video"]).read_bytes()
    assert b"SECRET_TITLE" not in data and b"SECRET_COMMENT" not in data


def test_concat_track_a_with_xfade(cfg):
    t = cfg["_tmp"]
    d = t / "clips"
    d.mkdir(exist_ok=True)
    make_test_video(cfg, d / "a1.mp4", dur=3, freq=300)
    make_test_video(cfg, d / "a2.mp4", dur=3, size="720x1280", freq=500)
    make_test_video(cfg, d / "a10.mp4", dur=3, audio=False)  # 自然序：a1,a2,a10
    clips = collect_clips([d])
    assert [p.name for p in clips] == ["a1.mp4", "a2.mp4", "a10.mp4"]
    work = Path(cfg["workspace_dir"]) / "02_processing" / "t_a" / "concat"
    merged = concat_clips(cfg, clips, work, xfade=0.5)
    pi = probe(cfg, merged)
    assert (pi["width"], pi["height"]) == (1080, 1920) and 7.5 <= pi["duration"] <= 8.2 and pi["has_audio"]
    hard = concat_clips(cfg, clips, work.parent / "hard", xfade=0)
    assert 8.8 <= probe(cfg, hard)["duration"] <= 9.3
    res = render_job(Job(job_id="t_a", track="A", route="ai_original", ai_generated=True), cfg, source=merged)
    assert_output(cfg, res, pi["duration"], "A")
    meta = json.loads((Path(res["ready_dir"]) / "meta.json").read_text(encoding="utf-8"))
    assert meta["route"] == "ai_original" and len(meta["targets"]) == 6 and "AI" in meta["desc_en"]


def test_tts_real_or_degrade(cfg):
    """联网：真实 edge-tts 配音；离线：必须降级且视频仍然产出。两种结果都如实记录。"""
    t = cfg["_tmp"]
    c = C.deep_merge(cfg, {"tts": {"enabled": True, "timeout_sec": 40}})
    src = make_test_video(c, t / "tts.mp4", dur=8)
    res = render_job(Job(job_id="t_tts", input=str(src), route="cn_to_overseas", title="Hello"), c)
    assert_output(c, res, 8.0, "E")
    print("TTS 实测结果:", "真实配音成功" if res["tts"] else f"已降级: {res['notes']}")
    if not res["tts"]:
        assert any("edge-tts" in n for n in res["notes"])


def test_cli_selftest_and_from_candidates(cfg, capsys):
    from render.cli import main
    t = cfg["_tmp"]
    src = make_test_video(cfg, t / "cand.mp4", dur=3)
    cand = t / "candidates.json"
    cand.write_text(json.dumps([
        {"id": "manual_1", "source": "manual", "url": str(src), "title": "Local clip", "author": "me",
         "route": "cn_to_overseas", "selected": True},
        {"id": "manual_2", "url": str(src), "route": "cn_to_overseas", "selected": False},
        {"id": "manual_3", "url": "x", "route": "track_a_inspiration", "selected": True},
    ]), encoding="utf-8")
    # 注意：local 路径作为 url 传入 → pipeline 视作本地文件
    rc = main(["from-candidates", "--candidates", str(cand), "--workspace", cfg["workspace_dir"],
               "--copywriter", "rule"])
    out = capsys.readouterr().out
    assert rc == 0 and "[ok] manual_1" in out and "ok=1 fail=0 skip=1" in out
    assert (Path(cfg["workspace_dir"]) / "03_ready" / "manual_1" / "video.mp4").exists()


def test_full_selftest(tmp_path):
    r = run_selftest(tmp_root=tmp_path)
    assert r["ok"]
