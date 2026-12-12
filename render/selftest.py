"""自测：用 ffmpeg lavfi 生成测试视频，端到端跑完整流程（不依赖网络，除非 with_tts）。"""
from __future__ import annotations

import json
import logging
import shutil
import tempfile
from pathlib import Path

from . import config as C
from .concat import collect_clips, concat_clips
from .ffutil import probe, run_ffmpeg
from .meta import validate_meta
from .pipeline import Job, render_job

log = logging.getLogger("render.selftest")


def make_test_video(cfg: dict, out: Path, *, size: str = "1280x720", dur: float = 6, audio: bool = True,
                    freq: int = 440) -> Path:
    """lavfi: testsrc + sine。"""
    args: list = ["-f", "lavfi", "-i", f"testsrc=size={size}:rate=30:duration={dur}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={dur}"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if audio:
        args += ["-c:a", "aac", "-shortest"]
    run_ffmpeg(cfg, [*args, str(out)])
    return out


def make_test_bgm(cfg: dict, d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / "bgm_test.wav"
    run_ffmpeg(cfg, ["-f", "lavfi", "-i", "sine=frequency=220:duration=10", str(p)])
    return p


def assert_output(cfg: dict, res: dict, src_dur: float, track: str = "E") -> None:
    """断言产物存在、1080x1920、时长合理、meta 合规。"""
    ready = Path(res["ready_dir"])
    for f in ("video.mp4", "cover.jpg", "meta.json"):
        assert (ready / f).exists() and (ready / f).stat().st_size > 0, f"缺少 {f}"
    pi = probe(cfg, ready / "video.mp4")
    assert (pi["width"], pi["height"]) == (1080, 1920), f"分辨率 {pi['width']}x{pi['height']}"
    lo, hi = src_dur / 1.05 - 0.4, src_dur / 0.97 + 0.4
    assert lo <= pi["duration"] <= hi, f"时长 {pi['duration']:.2f} 不在 [{lo:.2f},{hi:.2f}]"
    assert pi["has_audio"], "成片缺少音轨"
    meta = json.loads((ready / "meta.json").read_text(encoding="utf-8"))
    errs = validate_meta(meta)
    assert not errs, errs
    assert meta["track"] == track
    if track == "A":
        assert meta["ai_generated"] is True


def run_selftest(cfg: dict | None = None, keep: bool = False, with_tts: bool = False,
                 tmp_root: Path | None = None) -> dict:
    """返回汇总 dict；断言失败抛 AssertionError。"""
    base = C.load_config() if cfg is None else cfg
    tmp = Path(tempfile.mkdtemp(prefix="render_selftest_", dir=tmp_root))
    try:
        c = C.deep_merge(base, {
            "workspace_dir": str(tmp / "ws"),
            "assets": {"bgm_dir": str(tmp / "bgm")},
            "dedupe": {"watermark_regions": [{"x": 0.72, "y": 0.03, "w": 0.25, "h": 0.08, "mode": "blur"}]},
            "tts": {"enabled": with_tts},
            "whisper": {"enabled": False},
            "copywriter": {"provider": "rule"},
            "seed": 42,
        })
        make_test_bgm(c, tmp / "bgm")
        out: dict = {"tmp": str(tmp)}

        # 1) 轨道 E：横屏 16:9 + 音频 -> 背景模糊竖屏
        src = make_test_video(c, tmp / "src_e.mp4", dur=6)
        r1 = render_job(Job(job_id="selftest_e", input=str(src), track="E", route="cn_to_overseas",
                            title="太神奇了 Wow 99% 的人没见过", author="tester"), c)
        assert_output(c, r1, 6.0, "E")
        out["track_e"] = {k: r1[k] for k in ("video", "probe", "notes", "tts", "params")}

        # 2) 轨道 A：3 段 Veo 风格片段（其一无音轨）拼接 + xfade
        clips_dir = tmp / "clips"
        clips_dir.mkdir()
        make_test_video(c, clips_dir / "c1.mp4", dur=3, freq=330)
        make_test_video(c, clips_dir / "c2.mp4", dur=3, size="720x1280", freq=550)
        make_test_video(c, clips_dir / "c3.mp4", dur=3, audio=False)
        work = Path(c["workspace_dir"]) / "02_processing" / "selftest_a" / "concat"
        merged = concat_clips(c, collect_clips([clips_dir]), work, xfade=0.5)
        md = probe(c, merged)["duration"]
        assert 7.3 <= md <= 8.1, f"拼接时长异常 {md}"  # 9s - 2*0.5 转场重叠 = 8s
        r2 = render_job(Job(job_id="selftest_a", track="A", route="ai_original", title="",
                            ai_generated=True), c, source=merged)
        assert_output(c, r2, md, "A")
        out["track_a"] = {k: r2[k] for k in ("video", "probe", "notes", "tts")}
        out["ok"] = True
        return out
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)
