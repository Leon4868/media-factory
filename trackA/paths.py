"""路径与配置：统一解析 workspace、config.yaml。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

PKG_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PKG_DIR.parent  # media-factory/
NICHES_FILE = PKG_DIR / "niches.yaml"
CONFIG_FILE = PKG_DIR / "config.yaml"  # 真实配置，不入库


def load_config(path: Path | None = None) -> dict[str, Any]:
    """读取 trackA/config.yaml（不存在则返回空配置）。环境变量 GEMINI_API_KEY 可覆盖。"""
    import yaml

    cfg: dict[str, Any] = {}
    p = Path(path) if path else CONFIG_FILE
    if p.exists():
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    env_key = os.environ.get("GEMINI_API_KEY")
    if env_key and not cfg.get("GEMINI_API_KEY"):
        cfg["GEMINI_API_KEY"] = env_key
    return cfg


def workspace_dir(override: str | os.PathLike | None = None, cfg: dict | None = None) -> Path:
    """workspace 根目录：--workspace > 环境变量 MEDIA_FACTORY_WORKSPACE > config.workspace_dir > 默认。"""
    if override:
        return Path(override).resolve()
    env = os.environ.get("MEDIA_FACTORY_WORKSPACE")
    if env:
        return Path(env).resolve()
    if cfg and cfg.get("workspace_dir"):
        p = Path(cfg["workspace_dir"])
        return (p if p.is_absolute() else PROJECT_ROOT / p).resolve()
    return (PROJECT_ROOT / "workspace").resolve()


def prompts_dir(ws: Path) -> Path:
    return ws / "01_inbox" / "veo_prompts"


def clips_dir(ws: Path) -> Path:
    return ws / "01_inbox" / "veo_clips"


def candidates_file(ws: Path) -> Path:
    return ws / "01_inbox" / "candidates.json"
