"""将 Flow 下载的 Veo 分镜片段 + edge-tts 悬疑配音 + 电影感极简字幕合成双语成片，直通 workspace/03_ready。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from render import config as RCFG
from render.concat import VIDEO_EXT, concat_clips
from render.ffutil import probe, run_ffmpeg
from render.speech import synth_tts
from render.subtitles import build_ass, split_cue

from .studio import series_dir

SUSPENSE_VOICES = {
    "zh": "zh-CN-YunxiNeural",     # 冷静沉稳男声，适合第一人称悬疑/规则怪谈
    "en": "en-US-AndrewNeural",    # 低沉美式叙事男声，适合 Rules Horror
}


def match_clips(clips_dir: Path, shot_count: int) -> list[Path]:
    """按文件名中的 shot 序号匹配，不足或未按约定命名时按修改时间顺序兜底。"""
    files = [p for p in clips_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT]
    if not files:
        raise FileNotFoundError(f"目录中没有找到任何视频片段: {clips_dir}")
    indexed: dict[int, Path] = {}
    pat = re.compile(r"shot[_-]?(\d+)", re.I)
    for f in files:
        m = pat.search(f.stem)
        if m:
            indexed[int(m.group(1))] = f
    if len(indexed) >= shot_count:
        return [indexed[i] for i in sorted(indexed)[:shot_count]]
    return sorted(files, key=lambda p: (p.stat().st_mtime, p.name))[:shot_count]


def _render_lang_version(
    *,
    cfg: dict[str, Any],
    merged_video: Path,
    dur: float,
    narration: str,
    lang: str,
    work_dir: Path,
    out_video: Path,
    use_tts: bool = True,
) -> dict[str, Any]:
    """为指定语言生成配音 + 电影感底部白字字幕 + 混音成片（不加顶部土味大字报）。"""
    work_dir.mkdir(parents=True, exist_ok=True)
    sub_cfg = cfg["subtitle"]
    mz, me = sub_cfg["max_chars_zh"], sub_cfg["max_chars_en"]

    tts_path: Path | None = None
    cues: list[tuple[float, float, str]] = []
    if use_tts and narration.strip():
        tts_cfg = RCFG.deep_merge(cfg, {"tts": {"enabled": True, "voices": SUSPENSE_VOICES, "rate": "+5%"}})
        res = synth_tts(tts_cfg, narration, lang, work_dir / f"tts_{lang}.mp3")
        if res and dur > 0:
            td = probe(cfg, res[0])["duration"]
            if td > dur:
                pct = min(55, int((td / dur - 1) * 100) + 8)
                tts_cfg_fast = RCFG.deep_merge(tts_cfg, {"tts": {"rate": f"+{pct}%"}})
                res = synth_tts(tts_cfg_fast, narration, lang, work_dir / f"tts_{lang}.mp3") or res
        if res:
            tts_path, bounds = res
            td = probe(cfg, tts_path)["duration"]
            if bounds:
                for s, e, t in bounds:
                    cues += split_cue(s, e, t, mz, me)
            else:
                cues = split_cue(0, min(td, dur or td), narration, mz, me)
    if not cues and narration.strip() and dur > 0:
        cues = split_cue(0.2, max(0.5, dur - 0.3), narration, mz, me)

    ass_text = build_ass(
        width=cfg["video"]["width"],
        height=cfg["video"]["height"],
        font=cfg["fonts"]["name"],
        hook_text=None,  # 规则怪谈漫剧不贴顶部营销号大字报
        hook_cfg={**cfg["hook"], "enabled": False},
        hook_end=0.0,
        cues=cues,
        sub_cfg=sub_cfg,
    )
    ass_path = work_dir / f"subs_{lang}.ass"
    ass_path.write_text(ass_text, encoding="utf-8")

    fonts_dir = cfg["fonts"]["dir"].replace("\\", "/").replace(":", "\\:")
    v = cfg["video"]
    args: list[str] = ["-i", str(merged_video)]
    vf = f"[0:v]ass={ass_path.name}:fontsdir='{fonts_dir}',format=yuv420p[vout]"
    if tts_path:
        args += ["-i", str(tts_path)]
        # Veo 原生环境恐怖音效压低至 32% 作为氛围底噪，旁白清晰置顶
        af = (
            "[0:a]volume=0.32[amb];"
            "[1:a]aformat=sample_rates=44100:channel_layouts=stereo,volume=1.05[vo];"
            "[amb][vo]amix=inputs=2:duration=first:dropout_transition=2,alimiter=limit=0.95[aout]"
        )
    else:
        af = "[0:a]alimiter=limit=0.95[aout]"

    cmd = [
        *args,
        "-filter_complex", f"{vf};{af}",
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", v["preset"], "-crf", str(v["crf"]),
        "-pix_fmt", "yuv420p", "-r", str(v["fps"]),
        "-c:a", "aac", "-b:a", v["audio_bitrate"], "-ar", "44100", "-ac", "2",
        "-map_metadata", "-1", "-movflags", "+faststart",
        str(out_video),
    ]
    run_ffmpeg(cfg, cmd, cwd=work_dir)
    return {"video": str(out_video), "tts": bool(tts_path), "cues": len(cues)}


def assemble_episode(
    series_id: str,
    ep: int,
    *,
    clips_dir: Path | None = None,
    xfade: float = 0.25,
    use_tts: bool = True,
    workspace: Path | None = None,
) -> dict[str, Any]:
    """把分镜片段 + 双语悬疑配音/字幕合成为可直通 publish 的 job 目录。"""
    cfg = RCFG.load_config()
    ws = workspace or RCFG.workspace_dir(cfg)
    sdir = series_dir(series_id, ws)
    sb_p = sdir / "storyboards" / f"ep{ep:02d}_storyboard.json"
    if not sb_p.is_file():
        raise FileNotFoundError(f"找不到分镜文件: {sb_p}（请先运行 storyboard）")
    sb = json.loads(sb_p.read_text(encoding="utf-8"))
    shots = sb.get("shots") or []

    cdir = clips_dir or (sdir / "clips" / f"ep{ep:02d}")
    clips = match_clips(cdir, len(shots) or 1)

    job_id = f"N_{series_id}_ep{ep:02d}"
    work = ws / "02_processing" / job_id
    ready = ws / "03_ready" / job_id
    ready.mkdir(parents=True, exist_ok=True)

    merged = concat_clips(cfg, clips, work / "concat", xfade=xfade)
    dur = probe(cfg, merged)["duration"]

    narr_en = " ".join(s.get("narration_en", "") for s in shots).strip()
    narr_zh = " ".join(s.get("narration_zh", "") for s in shots).strip()

    res_en = _render_lang_version(
        cfg=cfg, merged_video=merged, dur=dur, narration=narr_en, lang="en",
        work_dir=work / "en", out_video=ready / "video.mp4", use_tts=use_tts,
    )
    res_zh = _render_lang_version(
        cfg=cfg, merged_video=merged, dur=dur, narration=narr_zh, lang="zh",
        work_dir=work / "zh", out_video=ready / "video_zh.mp4", use_tts=use_tts,
    )

    cover = ready / "cover.jpg"
    run_ffmpeg(cfg, ["-ss", f"{min(1.5, dur * 0.2):.2f}", "-i", str(ready / "video.mp4"),
                     "-frames:v", "1", "-q:v", "2", str(cover)])

    meta = {
        "job_id": job_id,
        "track": "A",
        "route": "ai_original",
        "video_path": "video.mp4",
        "video_path_en": "video.mp4",
        "video_path_zh": "video_zh.mp4",
        "cover_path": "cover.jpg",
        "title_en": sb.get("title_en") or f"{series_id} Ep.{ep}",
        "title_zh": sb.get("title_zh") or f"{series_id} 第{ep}集",
        "desc_en": sb.get("desc_en") or "",
        "desc_zh": sb.get("desc_zh") or "",
        "tags_en": sb.get("tags_en") or ["ruleshorror", "aishorts"],
        "tags_zh": sb.get("tags_zh") or ["规则怪谈", "AI漫剧"],
        "ai_generated": True,
        "source_url": "",
        "targets": [
            {"platform": "youtube", "account": "main", "lang": "en", "publish_at": None},
            {"platform": "douyin", "account": "main", "lang": "zh", "publish_at": None},
        ],
    }
    (ready / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"job_id": job_id, "ready_dir": str(ready), "duration": dur, "en": res_en, "zh": res_zh}
