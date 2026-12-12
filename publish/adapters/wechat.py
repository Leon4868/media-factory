"""微信公众号（wechat）图文适配器：封装 social-auto-upload 的 wechat upload-article。

将短视频成片自动抽取 3 张高清关键帧，生成 Markdown 图文原稿并调用上游发表。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from publish.adapters import domestic
from publish.adapters.base import Adapter, AuthError, PublishError, PublishResult
from publish.models import PublishContext


def _find_ffmpeg() -> str:
    root = Path(__file__).resolve().parents[2]
    vendor_ff = root / "vendor" / "ffmpeg" / "bin" / "ffmpeg.exe"
    if vendor_ff.is_file():
        return str(vendor_ff)
    return shutil.which("ffmpeg") or "ffmpeg"


def _find_ffprobe() -> str:
    root = Path(__file__).resolve().parents[2]
    vendor_fp = root / "vendor" / "ffmpeg" / "bin" / "ffprobe.exe"
    if vendor_fp.is_file():
        return str(vendor_fp)
    return shutil.which("ffprobe") or "ffprobe"


def _video_duration(video: Path) -> float:
    try:
        out = subprocess.check_output(
            [_find_ffprobe(), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
            text=True, timeout=15, stderr=subprocess.DEVNULL,
        ).strip()
        return max(3.0, float(out))
    except Exception:  # noqa: BLE001
        return 20.0


def extract_article_frames(video: Path, out_dir: Path) -> list[Path]:
    """从视频前/中/后三段抽取 3 张高清关键帧用于公众号图文配图。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    dur = _video_duration(video)
    timestamps = [min(2.0, dur * 0.15), dur * 0.5, max(dur - 2.5, dur * 0.8)]
    ff = _find_ffmpeg()
    frames: list[Path] = []
    for idx, ts in enumerate(timestamps, 1):
        dst = out_dir / f"frame_{idx:02d}.jpg"
        subprocess.run(
            [ff, "-y", "-ss", f"{ts:.2f}", "-i", str(video), "-vframes", "1", "-q:v", "2", str(dst)],
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
        )
        if dst.is_file() and dst.stat().st_size > 1024:
            frames.append(dst)
    return frames


def build_article_markdown(ctx: PublishContext, frames: list[Path]) -> Path:
    """生成微信公众号图文 Markdown 原稿，图片使用绝对路径确保上游可靠定位。"""
    work_dir = ctx.job.dir / "_wechat_article"
    work_dir.mkdir(parents=True, exist_ok=True)
    clean_desc = re.sub(r"#\S+", "", ctx.desc or "").strip()
    tags_line = "  ".join(f"#{t}" for t in ctx.tags[:6]) if ctx.tags else ""
    parts: list[str] = []
    if clean_desc:
        parts.append(clean_desc)
    for i, img in enumerate(frames, 1):
        parts.append(f"![画面瞬间 {i}]({img.as_posix()})")
    if tags_line:
        parts.append(tags_line)
    if ctx.ai_generated:
        parts.append("> 注：本文视觉画面由 AI 辅助创作生成。")
    md_path = work_dir / "article.md"
    md_path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    return md_path


class WechatAdapter(Adapter):
    platform = "wechat"

    def check(self, ctx: PublishContext) -> tuple[list[str], list[str]]:
        errs, warns = [], []
        if not domestic.cookie_file("wechat", ctx.account).is_file():
            warns.append(
                f"wechat 账号 {ctx.account!r} 尚未扫码登录，请先执行: "
                f"python -m publish login wechat --account {ctx.account}"
            )
        return errs, warns

    def describe(self, ctx: PublishContext) -> list[str]:
        wx_cfg = ((self.cfg.get("domestic") or {}).get("wechat")) or {}
        broadcast = bool(wx_cfg.get("broadcast", False))
        return [
            f"[wechat] 以账号 {ctx.account!r} 经 social-auto-upload 发表微信公众号图文",
            f"  title    : {(ctx.title or ctx.job.job_id)[:64]}",
            f"  mode     : {'群发通知' if broadcast else '发表不群发(--no-broadcast)'}",
            f"  source   : 从 {ctx.video.name} 自动抽取 3 张高清帧生成图文",
        ]

    def publish(self, ctx: PublishContext) -> PublishResult:
        if not domestic.cookie_file("wechat", ctx.account).is_file():
            raise AuthError(
                f"wechat 账号 {ctx.account!r} 未登录，请先运行: "
                f"python -m publish login wechat --account {ctx.account}"
            )
        work_dir = ctx.job.dir / "_wechat_article"
        frames = extract_article_frames(ctx.video, work_dir)
        md_path = build_article_markdown(ctx, frames)
        cover = ctx.cover if (ctx.cover and ctx.cover.is_file()) else (frames[0] if frames else None)

        wx_cfg = ((self.cfg.get("domestic") or {}).get("wechat")) or {}
        title = (ctx.title or ctx.job.job_id).strip()[:64]
        digest = re.sub(r"#\S+", "", ctx.desc or title).strip()[:120]
        args = [
            "wechat", "upload-article",
            "--account", ctx.account,
            "--title", title,
            "--content-file", str(md_path),
            "--digest", digest,
        ]
        if cover:
            args += ["--cover", str(cover)]
        author = str(wx_cfg.get("author", "")).strip()[:8]
        if author:
            args += ["--author", author]
        if not wx_cfg.get("broadcast", False):
            args.append("--no-broadcast")
        if wx_cfg.get("headless", False):
            args.append("--headless")
        else:
            args.append("--headed")

        timeout = int((self.cfg.get("domestic") or {}).get("timeout_sec", 600))
        rc, out = domestic.run_launcher(self.cfg, args, ai_generated=ctx.ai_generated, timeout=timeout)
        if rc != 0:
            tail = "\n".join((out or "").splitlines()[-20:])
            raise PublishError(f"微信公众号发表失败（退出码 {rc}）:\n{tail}")

        extra: dict[str, Any] = {
            "article_md": str(md_path),
            "frames": len(frames),
            "output_tail": "\n".join((out or "").splitlines()[-10:]),
        }
        return PublishResult(
            video_id=None,
            url=None,
            ai_declaration="confirmed" if ctx.ai_generated else "not_needed",
            extra=extra,
        )
