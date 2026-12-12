"""配置加载：config.example.yaml 作为内置默认值，config.yaml（可选）深度覆盖。"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

PUBLISH_DIR = Path(__file__).resolve().parent
ROOT_DIR = PUBLISH_DIR.parent                       # media-factory/
EXAMPLE_CONFIG = PUBLISH_DIR / "config.example.yaml"
USER_CONFIG = PUBLISH_DIR / "config.yaml"
COOKIES_DIR = PUBLISH_DIR / "cookies"               # cookies/<platform>/<account>.json（已 gitignore）
RUNTIME_DIR = PUBLISH_DIR / "_runtime"              # 上游 CLI 运行时目录（已 gitignore）
VENDOR_SAU_DIR = ROOT_DIR / "vendor" / "social-auto-upload"
SAU_VENV_DIR = PUBLISH_DIR / ".venv_sau"


def deep_merge(base: dict, override: dict) -> dict:
    """递归合并，override 优先；返回新字典。"""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_config(path: Path | str | None = None, overrides: dict | None = None) -> dict[str, Any]:
    """加载配置。path 为 None 时使用 publish/config.yaml（不存在则仅用默认值）。"""
    with EXAMPLE_CONFIG.open(encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    user_path = Path(path) if path else USER_CONFIG
    if user_path.exists():
        with user_path.open(encoding="utf-8") as fh:
            cfg = deep_merge(cfg, yaml.safe_load(fh) or {})
    elif path:
        raise FileNotFoundError(f"配置文件不存在: {user_path}")
    if overrides:
        cfg = deep_merge(cfg, overrides)
    return cfg


def workspace_dir(cfg: dict) -> Path:
    ws = cfg.get("workspace")
    return Path(ws).resolve() if ws else ROOT_DIR / "workspace"


def ready_dir(cfg: dict) -> Path:
    return workspace_dir(cfg) / "03_ready"


def published_dir(cfg: dict) -> Path:
    return workspace_dir(cfg) / "04_published"
