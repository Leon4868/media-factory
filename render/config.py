"""配置加载：默认值 + render/config.yaml（可选）深度合并。"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

RENDER_DIR = Path(__file__).resolve().parent
REPO_DIR = RENDER_DIR.parent

DEFAULTS: dict[str, Any] = {
    "workspace_dir": None,
    "ffmpeg_path": None,
    "ffprobe_path": None,
    "seed": None,
    "video": {"width": 1080, "height": 1920, "fps": 30, "crf": 20,
              "preset": "veryfast", "audio_bitrate": "128k"},
    "dedupe": {
        "enabled": True,
        "zoom": [0.94, 0.98],
        "speed": [0.97, 1.05],
        "brightness": [-0.03, 0.03],
        "contrast": [0.96, 1.06],
        "saturation": [0.94, 1.08],
        "hue": [-4, 4],
        "mirror": "never",
        "watermark_regions": [],
    },
    "hook": {"enabled": True, "track_a_enabled": False, "style": "minimal",
             "seconds": 3.0, "font_size": 56, "margin_top": 240,
             "max_chars_zh": 12, "max_chars_en": 24},
    "subtitle": {"enabled": True, "font_size": 52, "margin_bottom": 300,
                 "max_chars_zh": 14, "max_chars_en": 32},
    "fonts": {"name": "Microsoft YaHei", "dir": "C:/Windows/Fonts"},
    "assets": {"bgm_dir": None},
    "mix": {"orig_volume": 1.0, "orig_volume_with_tts": 0.35,
            "bgm_volume": 0.18, "tts_volume": 1.0},
    "whisper": {"enabled": False, "model": "small", "device": "cpu",
                "compute_type": "int8", "language": None, "weak_speech_ratio": 0.2},
    "tts": {"enabled": False,
            "voices": {"en": "en-US-AriaNeural", "zh": "zh-CN-XiaoxiaoNeural"},
            "rate": "+0%", "timeout_sec": 60},
    "copywriter": {"provider": "auto",
                   "gemini": {"api_key": None, "model": "gemini-2.0-flash", "timeout_sec": 30}},
    "download": {"proxy": None, "cookies_file": None, "cookies_from_browser": None,
                 "js_runtime": "auto", "max_height": 1080},
    "publish": {"default_account": "default"},
}


def deep_merge(base: dict, over: dict) -> dict:
    """递归合并，over 覆盖 base（返回新字典）。"""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | os.PathLike | None = None, overrides: dict | None = None) -> dict:
    """加载配置。path 为空时尝试 render/config.yaml，不存在则只用默认值。"""
    cfg = copy.deepcopy(DEFAULTS)
    p = Path(path) if path else RENDER_DIR / "config.yaml"
    if p.exists():
        with open(p, "r", encoding="utf-8") as f:
            cfg = deep_merge(cfg, yaml.safe_load(f) or {})
    elif path:
        raise FileNotFoundError(f"配置文件不存在: {p}")
    if overrides:
        cfg = deep_merge(cfg, overrides)
    return cfg


def workspace_dir(cfg: dict) -> Path:
    return Path(cfg["workspace_dir"]) if cfg.get("workspace_dir") else REPO_DIR / "workspace"


def bgm_dir(cfg: dict) -> Path:
    d = cfg.get("assets", {}).get("bgm_dir")
    return Path(d) if d else RENDER_DIR / "assets" / "bgm"
