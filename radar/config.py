"""配置加载：config.yaml（若存在）否则 config.example.yaml；缺失键回落到内置默认值。"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

RADAR_DIR = Path(__file__).resolve().parent
ROOT_DIR = RADAR_DIR.parent                      # media-factory/
DEFAULT_WORKSPACE = ROOT_DIR / "workspace"
EXAMPLE_CONFIG = RADAR_DIR / "config.example.yaml"
USER_CONFIG = RADAR_DIR / "config.yaml"


def deep_merge(base: dict, override: dict) -> dict:
    """递归合并：override 覆盖 base，返回新字典。"""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _read_yaml(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配置文件格式错误（顶层应为映射）：{path}")
    return data


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """加载配置。以 config.example.yaml 为默认底，再叠加用户配置。"""
    cfg = _read_yaml(EXAMPLE_CONFIG) if EXAMPLE_CONFIG.exists() else {}
    if path:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"找不到配置文件：{p}")
        cfg = deep_merge(cfg, _read_yaml(p))
    elif USER_CONFIG.exists():
        cfg = deep_merge(cfg, _read_yaml(USER_CONFIG))
    return cfg


def resolve_workspace(cfg: dict, override: str | Path | None = None) -> Path:
    if override:
        return Path(override)
    ws = (cfg.get("paths") or {}).get("workspace")
    if ws:
        p = Path(ws)
        return p if p.is_absolute() else ROOT_DIR / p
    return DEFAULT_WORKSPACE
