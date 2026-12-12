"""语音：faster-whisper 转写（可选）+ edge-tts 配音（可选）。任何失败均降级返回 None。"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from .ffutil import RenderError, run_ffmpeg

log = logging.getLogger("render.speech")


def transcribe(cfg: dict, src: Path, work: Path) -> list[dict] | None:
    """转写原音频，返回 [{start,end,text,lang}]（源时间轴）。未启用/缺依赖/缺模型 -> None。"""
    wc = cfg["whisper"]
    if not wc.get("enabled"):
        return None
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception as e:  # noqa: BLE001
        log.warning("未安装 faster-whisper，跳过转写（视为无口播素材）: %s", e)
        return None
    try:
        wav = work / "audio16k.wav"
        run_ffmpeg(cfg, ["-i", str(src), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
        model = WhisperModel(wc["model"], device=wc["device"], compute_type=wc["compute_type"])
        segs, info = model.transcribe(str(wav), language=wc.get("language"), vad_filter=True)
        out = [{"start": s.start, "end": s.end, "text": s.text.strip(), "lang": info.language}
               for s in segs if s.text.strip()]
        return out
    except Exception as e:  # noqa: BLE001  模型下载失败/离线等
        log.warning("whisper 转写失败，跳过（视为无口播素材）: %s", e)
        return None


async def _tts_async(text: str, voice: str, rate: str, out: Path) -> list[tuple[float, float, str]]:
    import edge_tts
    comm = edge_tts.Communicate(text, voice, rate=rate)
    bounds: list[tuple[float, float, str]] = []
    with open(out, "wb") as f:
        async for ch in comm.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "SentenceBoundary":
                s = ch["offset"] / 1e7
                bounds.append((s, s + ch["duration"] / 1e7, ch["text"]))
    return bounds


def synth_tts(cfg: dict, text: str, lang: str, out: Path) -> tuple[Path, list[tuple[float, float, str]]] | None:
    """edge-tts 合成。成功返回 (音频路径, 句级时间戳)；失败返回 None（降级为无配音）。"""
    tc = cfg["tts"]
    if not text.strip():
        return None
    voice = tc["voices"].get(lang) or tc["voices"].get("en")
    try:
        bounds = asyncio.run(asyncio.wait_for(_tts_async(text, voice, tc.get("rate", "+0%"), out),
                                              timeout=tc.get("timeout_sec", 60)))
        if not out.exists() or out.stat().st_size < 1000:
            raise RenderError("TTS 输出为空")
        return out, bounds
    except Exception as e:  # noqa: BLE001
        log.warning("edge-tts 失败，降级为无配音: %s", e)
        if out.exists():
            out.unlink()
        return None
