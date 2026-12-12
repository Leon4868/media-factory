"""渲染主流程：下载/定位源视频 -> 转写 -> 文案 -> 配音 -> ASS -> FFmpeg 一遍成片 -> 封面 + meta.json。"""
from __future__ import annotations

import json
import logging
import random
import re
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from . import config as C
from .copywriter import Copywriter, get_copywriter
from .ffutil import RenderError, find_ffmpeg, probe, run, run_ffmpeg
from .filters import build_filtergraph, sample_params
from .meta import build_meta, normalize_route, target_lang_for
from .speech import synth_tts, transcribe
from .subtitles import build_ass, split_cue

log = logging.getLogger("render.pipeline")

AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"}
VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov")


@dataclass
class Job:
    job_id: str
    input: str | None = None          # URL 或本地文件
    track: str = "E"
    route: str = "cn_to_overseas"
    title: str = ""
    author: str = ""
    source_url: str = ""
    lang: str | None = None           # 成片语言（默认由 route 决定）
    hook: str | None = None           # 手动指定 Hook 文案
    seed: int | None = None
    account: str | None = None
    ai_generated: bool | None = None  # None = 轨道 A 为 true
    extra: dict = field(default_factory=dict)


def safe_id(s: str) -> str:
    return re.sub(r"[^\w\-.]", "_", s).strip("._") or "job"


def is_url(s: str) -> bool:
    return bool(re.match(r"^https?://", s or "", re.I))


def download(cfg: dict, url: str, work: Path) -> tuple[Path, dict]:
    """用 yt-dlp 下载到 work/source.*；已存在则复用。返回 (文件, info.json 内容)。"""
    work.mkdir(parents=True, exist_ok=True)
    existing = [p for p in work.glob("source.*") if p.suffix.lower() in VIDEO_EXT]
    if not existing:
        d = cfg["download"]
        ff = find_ffmpeg(cfg.get("ffmpeg_path"))
        cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--write-info-json",
               "-f", f"bv*[height<={d['max_height']}]+ba/b[height<={d['max_height']}]/b",
               "--merge-output-format", "mp4", "--ffmpeg-location", str(Path(ff).parent),
               "-o", str(work / "source.%(ext)s")]
        js_rt = d.get("js_runtime", "auto")
        if js_rt == "auto":
            import shutil
            vendor_deno = C.REPO_DIR / "vendor" / "deno" / "deno.exe"
            deno_bin = str(vendor_deno) if vendor_deno.is_file() else shutil.which("deno")
            if deno_bin:
                cmd += ["--js-runtimes", f"deno:{deno_bin}"]
            elif shutil.which("node"):
                cmd += ["--js-runtimes", "node"]
        elif js_rt:
            cmd += ["--js-runtimes", str(js_rt)]
        if d.get("proxy"):
            cmd += ["--proxy", d["proxy"]]
        if d.get("cookies_file"):
            cmd += ["--cookies", d["cookies_file"]]
        elif d.get("cookies_from_browser"):
            cmd += ["--cookies-from-browser", str(d["cookies_from_browser"])]
        cmd.append(url)
        log.info("下载: %s", url)
        run(cmd, timeout=1800)
        existing = [p for p in work.glob("source.*") if p.suffix.lower() in VIDEO_EXT]
    if not existing:
        raise RenderError(f"yt-dlp 未产出视频文件: {url}")
    info: dict = {}
    ij = work / "source.info.json"
    if ij.exists():
        try:
            info = json.loads(ij.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return existing[0], info


def pick_bgm(cfg: dict, rng: random.Random) -> Path | None:
    d = C.bgm_dir(cfg)
    if not d.exists():
        return None
    files = sorted(p for p in d.iterdir() if p.suffix.lower() in AUDIO_EXT)
    return rng.choice(files) if files else None


def effective_seed(cfg: dict, job: Job) -> int:
    if job.seed is not None:
        return int(job.seed)
    if cfg.get("seed") is not None:
        return int(cfg["seed"])
    return zlib.crc32(job.job_id.encode("utf-8"))


def render_job(job: Job, cfg: dict, copywriter: Copywriter | None = None,
               source: Path | None = None) -> dict:
    """渲染单个任务。source 给定时直接使用（concat 产物）；否则按 job.input 处理。返回结果字典。"""
    ws = C.workspace_dir(cfg)
    job.job_id = safe_id(job.job_id)
    work = ws / "02_processing" / job.job_id
    ready = ws / "03_ready" / job.job_id
    work.mkdir(parents=True, exist_ok=True)
    ready.mkdir(parents=True, exist_ok=True)

    route = normalize_route(job.route, job.track)
    lang = job.lang or target_lang_for(route)
    seed = effective_seed(cfg, job)
    rng = random.Random(seed)
    ai = job.ai_generated if job.ai_generated is not None else (job.track == "A")
    copywriter = copywriter or get_copywriter(cfg)
    notes: list[str] = []  # 降级/跳过记录

    # 1. 源视频
    if source is None:
        if not job.input:
            raise RenderError("缺少 input")
        if is_url(job.input):
            source, info_json = download(cfg, job.input, work)
            job.source_url = job.source_url or job.input
            job.title = job.title or info_json.get("title", "")
            job.author = job.author or info_json.get("uploader", "") or info_json.get("channel", "")
        else:
            source = Path(job.input)
            if not source.exists():
                raise RenderError(f"输入文件不存在: {source}")
    pi = probe(cfg, source)
    if not pi["has_video"] or not pi["width"]:
        raise RenderError(f"输入没有视频流: {source}")
    log.info("源视频: %dx%d %.1fs audio=%s", pi["width"], pi["height"], pi["duration"], pi["has_audio"])

    # 2. 去重参数（同 seed 可复现）
    params = sample_params(rng, cfg["dedupe"])
    speed = params["speed"]
    out_dur = pi["duration"] / speed if pi["duration"] > 0 else 0.0

    # 3. 转写（可选）：弱口播素材 -> 不生成口播字幕
    segs = transcribe(cfg, source, work) if pi["has_audio"] else None
    if cfg["whisper"]["enabled"] and segs is None:
        notes.append("whisper 不可用，按无口播素材处理")
    transcript = ""
    if segs is not None:
        speech = sum(s["end"] - s["start"] for s in segs)
        if pi["duration"] > 0 and speech / pi["duration"] < cfg["whisper"]["weak_speech_ratio"]:
            notes.append("弱口播素材：仅 Hook + BGM（+可选 TTS）")
            segs = []
        transcript = " ".join(s["text"] for s in segs)[:2000]

    # 4. 文案
    ctx = {"title": job.title, "author": job.author, "source_url": job.source_url, "route": route,
           "track": job.track, "target_lang": lang, "duration": out_dur, "ai_generated": ai,
           "transcript": transcript}
    copy = copywriter.generate(ctx, rng)
    # 轨道 A 默认纯净无字电影版（除非显式传入 --hook 或配置 track_a_enabled=true）
    if job.track == "A" and not job.hook and not cfg["hook"].get("track_a_enabled", False):
        hook = ""
    else:
        hook = job.hook or copy.get(f"hook_{lang}") or ""

    # 5. 字幕文案 + 配音
    sub_cfg = cfg["subtitle"]
    mz, me = sub_cfg["max_chars_zh"], sub_cfg["max_chars_en"]
    cues: list[tuple[float, float, str]] = []
    tts_path: Path | None = None
    if segs:
        src_lang = segs[0].get("lang")
        texts = [s["text"] for s in segs]
        if src_lang and src_lang[:2] != lang:
            tr = copywriter.translate(texts, lang, src_lang)
            if tr is None:
                notes.append("翻译不可用，字幕保留原语言")
            else:
                texts = tr
        for s, t in zip(segs, texts):
            cues += split_cue(s["start"] / speed, s["end"] / speed, t, mz, me)
        narration = " ".join(texts)
    else:
        narration = " ".join(copy.get(f"narration_{lang}", []))

    if cfg["tts"]["enabled"]:
        res = synth_tts(cfg, narration, lang, work / "tts.mp3")
        if res and out_dur > 0:
            td = probe(cfg, res[0])["duration"]
            if td > out_dur:  # 配音比视频长：加快语速重合成一次
                pct = min(60, int((td / out_dur - 1) * 100) + 3)
                cfg_fast = {**cfg, "tts": {**cfg["tts"], "rate": f"+{pct}%"}}
                res = synth_tts(cfg_fast, narration, lang, work / "tts.mp3") or res
        if res:
            tts_path, bounds = res
            td = probe(cfg, tts_path)["duration"]
            cues = []  # 有配音时字幕跟随配音时间轴
            if bounds:
                for s, e, t in bounds:
                    cues += split_cue(s, e, t, mz, me)
            else:
                cues = split_cue(0, td, narration, mz, me)
        else:
            notes.append("edge-tts 不可用，已降级为无配音")

    # 6. ASS（Hook + 字幕）
    hs = cfg["hook"]["seconds"]
    hook_end = out_dur if hs <= 0 else (min(hs, out_dur) if out_dur > 0 else hs)
    if hook_end <= 0:
        hook_end = 3600.0  # 时长未知时全程显示
    ass_text = build_ass(width=cfg["video"]["width"], height=cfg["video"]["height"],
                         font=cfg["fonts"]["name"], hook_text=hook, hook_cfg=cfg["hook"],
                         hook_end=hook_end, cues=cues, sub_cfg=sub_cfg)
    (work / "subs.ass").write_text(ass_text, encoding="utf-8")

    # 7. FFmpeg 一遍成片
    bgm = pick_bgm(cfg, rng)
    if bgm is None:
        notes.append("assets/bgm 为空，已跳过 BGM")
    args: list = ["-i", str(source)]
    nxt = 1
    tts_idx = bgm_idx = silent_idx = None
    if tts_path:
        args += ["-i", str(tts_path)]
        tts_idx, nxt = nxt, nxt + 1
    if bgm:
        args += ["-stream_loop", "-1", "-i", str(bgm)]
        bgm_idx, nxt = nxt, nxt + 1
    if not pi["has_audio"]:
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        silent_idx, nxt = nxt, nxt + 1
    graph = build_filtergraph(src_w=pi["width"], src_h=pi["height"], params=params, cfg=cfg,
                              ass_name="subs.ass", has_audio=pi["has_audio"], tts_idx=tts_idx,
                              bgm_idx=bgm_idx, silent_idx=silent_idx)
    v = cfg["video"]
    out_video = ready / "video.mp4"
    cmd = [*args, "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]"]
    if out_dur > 0:
        cmd += ["-t", f"{out_dur:.3f}"]
    cmd += ["-c:v", "libx264", "-preset", v["preset"], "-crf", str(v["crf"]), "-pix_fmt", "yuv420p",
            "-r", str(v["fps"]), "-c:a", "aac", "-b:a", v["audio_bitrate"], "-ar", "44100",
            "-map_metadata", "-1", "-map_chapters", "-1",           # 元数据清洗
            "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact",
            "-movflags", "+faststart", str(out_video)]
    run_ffmpeg(cfg, cmd, cwd=work)

    # 8. 封面（取 Hook 已显示的帧）
    final = probe(cfg, out_video)
    cover = ready / "cover.jpg"
    t_cover = min(1.5, max(0.0, final["duration"] / 3))
    run_ffmpeg(cfg, ["-ss", f"{t_cover:.2f}", "-i", str(out_video), "-frames:v", "1", "-q:v", "2", str(cover)])

    # 9. meta.json（契约）
    src_url = job.source_url or (job.input if job.input and is_url(job.input) else "")
    meta = build_meta(job_id=job.job_id, track=job.track, route=route, copy=copy, ai_generated=ai,
                      source_url=src_url, account=job.account or cfg["publish"]["default_account"])
    (ready / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # 中间产物：参数/文案/降级记录（便于复现与排查）
    (work / "render_info.json").write_text(json.dumps({
        "seed": seed, "params": params, "lang": lang, "hook": hook, "notes": notes,
        "copywriter": copywriter.name, "source": str(source), "bgm": str(bgm) if bgm else None,
        "tts": bool(tts_path), "cues": len(cues), "filtergraph": graph,
        "source_probe": pi, "output_probe": final,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (work / "copy.json").write_text(json.dumps(copy, ensure_ascii=False, indent=2), encoding="utf-8")

    log.info("完成: %s (%dx%d %.1fs) notes=%s", out_video, final["width"], final["height"], final["duration"], notes)
    return {"job_id": job.job_id, "ready_dir": str(ready), "video": str(out_video), "cover": str(cover),
            "meta": meta, "probe": final, "notes": notes, "params": params, "seed": seed,
            "tts": bool(tts_path), "bgm": bool(bgm)}
