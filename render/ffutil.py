"""ffmpeg / ffprobe 定位、探测与执行封装。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path


class RenderError(RuntimeError):
    pass


_WINGET = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet"


def _search_winget(name: str) -> str | None:
    """在 WinGet 目录下搜索可执行文件（winget 刚安装、PATH 尚未刷新时有用）。"""
    for sub in ("Packages", "Links"):
        root = _WINGET / sub
        if root.exists():
            for p in root.rglob(name):
                return str(p)
    return None


@lru_cache(maxsize=8)
def find_ffmpeg(configured: str | None = None) -> str:
    """查找顺序：config.ffmpeg_path -> 环境变量 FFMPEG_PATH -> PATH -> WinGet -> imageio-ffmpeg。"""
    for cand in (configured, os.environ.get("FFMPEG_PATH")):
        if cand and Path(cand).exists():
            return str(cand)
    w = shutil.which("ffmpeg")
    if w:
        return w
    w = _search_winget("ffmpeg.exe")
    if w:
        return w
    try:
        import imageio_ffmpeg  # 降级：pip 自带的静态 ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # noqa: BLE001
        raise RenderError(
            "找不到 ffmpeg：请安装（winget install Gyan.FFmpeg）或在 config.yaml 设置 ffmpeg_path，"
            "或 pip install imageio-ffmpeg") from e


@lru_cache(maxsize=8)
def find_ffprobe(configured: str | None = None, ffmpeg: str | None = None) -> str | None:
    for cand in (configured, os.environ.get("FFPROBE_PATH")):
        if cand and Path(cand).exists():
            return str(cand)
    w = shutil.which("ffprobe")
    if w:
        return w
    if ffmpeg:  # 与 ffmpeg 同目录
        sib = Path(ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if sib.exists():
            return str(sib)
    w = _search_winget("ffprobe.exe")
    return w


def run(cmd: list[str], cwd: str | os.PathLike | None = None, timeout: int | None = None) -> subprocess.CompletedProcess:
    """执行命令，失败抛 RenderError（附 stderr 末尾）。"""
    cmd = [str(c) for c in cmd]
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise RenderError(f"命令超时: {' '.join(cmd[:3])}...") from e
    r.stdout_text = r.stdout.decode("utf-8", errors="replace") if r.stdout else ""  # type: ignore[attr-defined]
    r.stderr_text = r.stderr.decode("utf-8", errors="replace") if r.stderr else ""  # type: ignore[attr-defined]
    if r.returncode != 0:
        tail = "\n".join(r.stderr_text.strip().splitlines()[-15:])  # type: ignore[attr-defined]
        raise RenderError(f"命令失败 (code {r.returncode}): {cmd[0]}\n{tail}")
    return r


def run_ffmpeg(cfg: dict, args: list, cwd=None, timeout: int | None = 1800) -> subprocess.CompletedProcess:
    ff = find_ffmpeg(cfg.get("ffmpeg_path"))
    return run([ff, "-hide_banner", "-loglevel", "error", "-y", *args], cwd=cwd, timeout=timeout)


_DUR = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VID = re.compile(r"Stream #\d+:\d+.*?Video:.*?,\s*(\d{2,5})x(\d{2,5})")
_FPS = re.compile(r"(\d+(?:\.\d+)?)\s*fps")
_ROT = re.compile(r"rotation of (-?\d+(?:\.\d+)?) degrees")


def probe(cfg: dict, path: str | os.PathLike) -> dict:
    """返回 {width,height,duration,fps,has_audio,has_video}。优先 ffprobe，否则解析 ffmpeg -i。"""
    ff = find_ffmpeg(cfg.get("ffmpeg_path"))
    fp = find_ffprobe(cfg.get("ffprobe_path"), ff)
    if fp:
        r = run([fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
        j = json.loads(r.stdout_text)  # type: ignore[attr-defined]
        v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
        a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
        info = {"has_video": v is not None, "has_audio": a is not None,
                "width": 0, "height": 0, "fps": 0.0,
                "duration": float(j.get("format", {}).get("duration") or 0)}
        if v:
            info["width"], info["height"] = int(v["width"]), int(v["height"])
            num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
            info["fps"] = float(num) / float(den or 1) if float(den or 1) else 0.0
            rot = 0.0
            for sd in v.get("side_data_list", []) or []:
                if "rotation" in sd:
                    rot = float(sd["rotation"])
            rot = float(v.get("tags", {}).get("rotate", rot) or rot)
            if abs(rot) % 180 == 90:
                info["width"], info["height"] = info["height"], info["width"]
        return info
    # 降级：ffmpeg -i 总是返回非 0，这里直接 subprocess
    r = subprocess.run([ff, "-hide_banner", "-i", str(path)], capture_output=True)
    text = r.stderr.decode("utf-8", errors="replace")
    info = {"has_video": False, "has_audio": "Audio:" in text, "width": 0, "height": 0, "fps": 0.0, "duration": 0.0}
    m = _DUR.search(text)
    if m:
        info["duration"] = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    m = _VID.search(text)
    if m:
        info["has_video"] = True
        info["width"], info["height"] = int(m[1]), int(m[2])
        f = _FPS.search(text[m.start():])
        info["fps"] = float(f[1]) if f else 0.0
        rm = _ROT.search(text)
        if rm and abs(float(rm[1])) % 180 == 90:
            info["width"], info["height"] = info["height"], info["width"]
    if not info["has_video"] and "Invalid data" in text:
        raise RenderError(f"无法解析媒体文件: {path}")
    return info
