"""控制台 CLI 启动入口：python -m console。"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import webbrowser

from aiohttp import web

from console.config import DEFAULT_HOST, ConsoleConfig, load_console_config
from console.server import create_app

ENV_NO_BROWSER = "MEDIA_FACTORY_NO_BROWSER"


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m console",
        description="Media Factory 本地 Web 控制台启动器",
    )
    parser.add_argument(
        "--host",
        default=None,
        help=f"监听主机地址（默认 {DEFAULT_HOST}）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="监听端口（默认 8787，可被 MEDIA_FACTORY_CONSOLE_PORT 覆盖；传 0 自动分配空闲端口）",
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="覆盖 workspace 目录路径（默认项目根目录下 workspace/，可被 MEDIA_FACTORY_WORKSPACE 覆盖）",
    )
    parser.add_argument(
        "--assets",
        default=None,
        help="覆盖 assets 品牌素材目录路径（默认项目根目录下 assets/）",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="启动后不自动打开系统默认浏览器",
    )
    return parser


def _should_open_browser(no_browser_flag: bool) -> bool:
    if no_browser_flag:
        return False
    env_val = os.environ.get(ENV_NO_BROWSER, "").strip().lower()
    if env_val in ("1", "true", "yes", "on"):
        return False
    return True


def _resolve_display_host(host: str) -> str:
    if host in ("0.0.0.0", "::", "[::]"):
        return "127.0.0.1"
    if host == "::1":
        return "[::1]"
    return host


async def _serve(cfg: ConsoleConfig, open_browser: bool) -> None:
    app = create_app(cfg)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, host=cfg.host, port=cfg.port)
        await site.start()

        actual_port = cfg.port
        if site._server and getattr(site._server, "sockets", None):
            sockname = site._server.sockets[0].getsockname()
            if isinstance(sockname, tuple) and len(sockname) >= 2:
                actual_port = int(sockname[1])

        display_host = _resolve_display_host(cfg.host)
        url = f"http://{display_host}:{actual_port}/"
        ffmpeg_text = "就绪" if cfg.is_ffmpeg_ready() else "未检测到（部分渲染功能可能受限）"

        print("=" * 60)
        print("Media Factory 本地 Web 控制台已启动")
        print(f"访问地址 : {url}")
        print(f"工作区   : {cfg.workspace_dir}")
        print(f"品牌素材 : {cfg.assets_dir}")
        print(f"FFmpeg   : {ffmpeg_text}")
        print("提示     : 按 Ctrl+C 即可安全停止服务并清理后台任务")
        print("=" * 60, flush=True)

        if open_browser:
            try:
                webbrowser.open(url)
            except Exception as exc:  # noqa: BLE001
                print(f"[提示] 自动打开浏览器失败，请手动访问 {url}（原因: {exc}）", flush=True)

        stop_event = asyncio.Event()
        await stop_event.wait()
    finally:
        await runner.cleanup()


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    args = build_parser().parse_args(argv)
    try:
        cfg = load_console_config(
            workspace=args.workspace,
            assets=args.assets,
            host=args.host,
            port=args.port,
        )
    except ValueError as exc:
        print(f"[参数错误] {exc}", file=sys.stderr)
        return 2

    open_browser = _should_open_browser(args.no_browser)
    try:
        asyncio.run(_serve(cfg, open_browser=open_browser))
    except KeyboardInterrupt:
        print("\n[控制台] 收到停止信号，已安全退出。", flush=True)
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
