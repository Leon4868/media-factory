"""控制台运行时配置、路径解析与子进程环境注入模块。"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from console import __version__

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
ENV_WORKSPACE = "MEDIA_FACTORY_WORKSPACE"
ENV_PORT = "MEDIA_FACTORY_CONSOLE_PORT"


def _default_repo_root() -> Path:
    """推导仓库根目录（console/ 的上一级目录）。"""
    return Path(__file__).resolve().parent.parent


def _parse_port(raw: int | str | None, default: int = DEFAULT_PORT) -> int:
    """解析并校验监听端口（允许 0 供测试动态分配空闲端口）。"""
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise ValueError(f"端口号不能为布尔值: {raw!r}")
    try:
        port = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效端口号: {raw!r}") from exc
    if port < 0 or port > 65535:
        raise ValueError(f"端口号超出有效范围 (0..65535): {port}")
    return port


def _inject_env_dict(
    env: dict[str, str],
    vendor_ffmpeg_bin: Path,
    vendor_deno_dir: Path,
) -> dict[str, str]:
    """向给定环境变量字典注入 vendor 工具路径与 UTF-8 / 无缓冲参数。"""
    prepend_dirs: list[str] = []
    for tool_dir in (vendor_ffmpeg_bin, vendor_deno_dir):
        if tool_dir.is_dir():
            prepend_dirs.append(str(tool_dir))

    if prepend_dirs:
        current_path = env.get("PATH", "")
        parts = [p for p in current_path.split(os.pathsep) if p] if current_path else []
        norm_existing = {os.path.normcase(os.path.normpath(p)) for p in parts}
        new_head: list[str] = []
        for d in prepend_dirs:
            norm_d = os.path.normcase(os.path.normpath(d))
            if norm_d not in norm_existing:
                new_head.append(d)
                norm_existing.add(norm_d)
        if new_head:
            env["PATH"] = os.pathsep.join([*new_head, *parts]) if parts else os.pathsep.join(new_head)

    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


@dataclass(frozen=True)
class ConsoleConfig:
    """控制台运行时不可变配置对象。"""

    repo_root: Path
    workspace_dir: Path
    assets_dir: Path
    publish_dir: Path
    cookies_dir: Path
    static_dir: Path
    logs_dir: Path
    vendor_ffmpeg_bin: Path
    vendor_deno_dir: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    version: str = __version__

    @property
    def inbox_dir(self) -> Path:
        return self.workspace_dir / "01_inbox"

    @property
    def processing_dir(self) -> Path:
        return self.workspace_dir / "02_processing"

    @property
    def ready_dir(self) -> Path:
        return self.workspace_dir / "03_ready"

    @property
    def published_dir(self) -> Path:
        return self.workspace_dir / "04_published"

    @property
    def novels_dir(self) -> Path:
        return self.workspace_dir / "novels"

    @property
    def veo_prompts_dir(self) -> Path:
        return self.inbox_dir / "veo_prompts"

    @property
    def veo_clips_dir(self) -> Path:
        return self.inbox_dir / "veo_clips"

    @property
    def tracka_niches_path(self) -> Path:
        return self.repo_root / "trackA" / "niches.yaml"

    def ensure_runtime_env(self) -> dict[str, str]:
        """将 vendor/ffmpeg/bin、vendor/deno 与 UTF-8 参数注入当前进程 os.environ。"""
        _inject_env_dict(os.environ, self.vendor_ffmpeg_bin, self.vendor_deno_dir)
        return dict(os.environ)

    def build_subprocess_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        """构造供 CLI 子进程使用的干净环境变量副本。"""
        env = dict(os.environ)
        _inject_env_dict(env, self.vendor_ffmpeg_bin, self.vendor_deno_dir)
        if extra:
            env.update(extra)
        return env

    def is_ffmpeg_ready(self) -> bool:
        """检测 ffmpeg 是否可在当前运行环境中正常定位。"""
        for name in ("ffmpeg.exe", "ffmpeg.EXE", "ffmpeg"):
            if (self.vendor_ffmpeg_bin / name).is_file():
                return True
        return shutil.which("ffmpeg") is not None


def load_console_config(
    repo_root: Path | str | None = None,
    workspace: Path | str | None = None,
    assets: Path | str | None = None,
    host: str | None = None,
    port: int | str | None = None,
) -> ConsoleConfig:
    """加载控制台配置，兼容环境变量覆盖并立即注入运行时环境。"""
    root = Path(repo_root).resolve() if repo_root else _default_repo_root()

    raw_ws = workspace if workspace not in (None, "") else os.environ.get(ENV_WORKSPACE)
    if raw_ws:
        ws_path = Path(raw_ws)
        workspace_dir = (ws_path if ws_path.is_absolute() else (root / ws_path)).resolve()
    else:
        workspace_dir = (root / "workspace").resolve()

    if assets not in (None, ""):
        assets_path = Path(assets)
        assets_dir = (assets_path if assets_path.is_absolute() else (root / assets_path)).resolve()
    else:
        assets_dir = (root / "assets").resolve()

    publish_dir = (root / "publish").resolve()
    cookies_dir = (publish_dir / "cookies").resolve()
    static_dir = (Path(__file__).resolve().parent / "static").resolve()
    logs_dir = (Path(__file__).resolve().parent / "_logs").resolve()
    vendor_ffmpeg_bin = (root / "vendor" / "ffmpeg" / "bin").resolve()
    vendor_deno_dir = (root / "vendor" / "deno").resolve()

    resolved_host = (host or DEFAULT_HOST).strip() or DEFAULT_HOST
    raw_port = port if port is not None else os.environ.get(ENV_PORT)
    resolved_port = _parse_port(raw_port, DEFAULT_PORT)

    cfg = ConsoleConfig(
        repo_root=root,
        workspace_dir=workspace_dir,
        assets_dir=assets_dir,
        publish_dir=publish_dir,
        cookies_dir=cookies_dir,
        static_dir=static_dir,
        logs_dir=logs_dir,
        vendor_ffmpeg_bin=vendor_ffmpeg_bin,
        vendor_deno_dir=vendor_deno_dir,
        host=resolved_host,
        port=resolved_port,
        version=__version__,
    )
    cfg.ensure_runtime_env()
    return cfg
