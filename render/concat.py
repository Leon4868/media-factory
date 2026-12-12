"""轨道 A：多段 Veo 片段按顺序拼接（统一分辨率/帧率/采样率，xfade 可选，保留原生音效）。"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from .ffutil import RenderError, probe, run_ffmpeg
from .filters import vertical_chain

log = logging.getLogger("render.concat")
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
SR = "aformat=sample_rates=44100:channel_layouts=stereo"


def _natural(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def collect_clips(inputs: list[str | Path]) -> list[Path]:
    """目录 -> 其下视频按自然序排序；文件 -> 保持传入顺序。"""
    clips: list[Path] = []
    for i in inputs:
        p = Path(i)
        if p.is_dir():
            clips += sorted((x for x in p.iterdir() if x.suffix.lower() in VIDEO_EXT), key=_natural)
        elif p.is_file():
            clips.append(p)
        else:
            raise RenderError(f"片段不存在: {p}")
    if not clips:
        raise RenderError("没有找到任何视频片段")
    return clips


def _normalize(cfg: dict, src: Path, dst: Path) -> float:
    """统一为 W×H / fps / yuv420p / 44.1k 立体声（无音轨补静音）。返回时长。"""
    v = cfg["video"]
    pi = probe(cfg, src)
    if not pi["has_video"]:
        raise RenderError(f"片段没有视频流: {src}")
    g = vertical_chain("0:v", "vv", v["width"], v["height"], pi["width"], pi["height"])
    g.append(f"[vv]fps={v['fps']},format=yuv420p[vo]")
    args: list = ["-i", str(src)]
    if pi["has_audio"]:
        g.append(f"[0:a]{SR},apad[ao]")
    else:
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        g.append(f"[1:a]{SR}[ao]")
    cmd = [*args, "-filter_complex", ";".join(g), "-map", "[vo]", "-map", "[ao]"]
    if pi["duration"] > 0:
        cmd += ["-t", f"{pi['duration']:.3f}"]
    cmd += ["-c:v", "libx264", "-preset", v["preset"], "-crf", "16", "-pix_fmt", "yuv420p",
            "-r", str(v["fps"]), "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", str(dst)]
    run_ffmpeg(cfg, cmd)
    return probe(cfg, dst)["duration"]


def concat_clips(cfg: dict, clips: list[Path], work: Path, xfade: float = 0.0) -> Path:
    """拼接并返回合成文件路径（work/concat.mp4）。xfade>0 时用淡入淡出转场（片段需 >= 2*xfade 秒）。"""
    work.mkdir(parents=True, exist_ok=True)
    norm: list[Path] = []
    durs: list[float] = []
    for i, c in enumerate(clips):
        dst = work / f"n{i:03d}.mp4"
        durs.append(_normalize(cfg, c, dst))
        norm.append(dst)
    out = work / "concat.mp4"
    v = cfg["video"]
    if len(norm) == 1:
        out.write_bytes(norm[0].read_bytes())
        return out
    if xfade > 0 and all(d >= 2 * xfade + 0.1 for d in durs):
        args: list = []
        for n in norm:
            args += ["-i", str(n)]
        g: list[str] = []
        vlast, alast, acc = "0:v", "0:a", durs[0]
        for k in range(1, len(norm)):
            off = acc - xfade
            g.append(f"[{vlast}][{k}:v]xfade=transition=fade:duration={xfade}:offset={off:.3f}[xv{k}]")
            g.append(f"[{alast}][{k}:a]acrossfade=d={xfade}[xa{k}]")
            vlast, alast = f"xv{k}", f"xa{k}"
            acc = off + durs[k]
        run_ffmpeg(cfg, [*args, "-filter_complex", ";".join(g), "-map", f"[{vlast}]", "-map", f"[{alast}]",
                         "-c:v", "libx264", "-preset", v["preset"], "-crf", "16", "-pix_fmt", "yuv420p",
                         "-r", str(v["fps"]), "-c:a", "aac", "-b:a", "192k", "-ar", "44100", str(out)])
        return out
    if xfade > 0:
        log.warning("存在短于 %.1fs 的片段，xfade 已降级为硬切", 2 * xfade + 0.1)
    lst = work / "list.txt"
    lst.write_text("".join(f"file '{n.name}'\n" for n in norm), encoding="utf-8")
    run_ffmpeg(cfg, ["-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", str(out)], cwd=work)
    return out
