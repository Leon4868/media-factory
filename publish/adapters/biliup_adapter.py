"""B 站 biliup 适配器（骨架，未经真实账号验证）。

为什么提供它：上游 social-auto-upload 的 `sau bilibili upload-video` 本质就是壳——
它会从 GitHub Release 下载 biliup 二进制，然后 `biliup -u <cookie> upload <mp4> --title --desc --tid
[--tag] [--cover] [--dtime]` 并丢弃 biliup 的输出（所以拿不到 BV 号），且只暴露这几个参数。
直接调 biliup 的好处：
  - 能拿到 BV 号（解析 biliup 输出，见 BVID_RE，格式未经真机验证）；
  - 可用 --copyright/--source（转载声明）、--submit、--tid-v2、--extra-fields 等 sau 未暴露的参数；
  - 纯 HTTP，没有浏览器，更稳；不再依赖 sau 在运行时联网更新 biliup。
实测的 biliup 1.3.8 `upload --help` 参数见 README「B 站：sau vs biliup」。

cookie 文件与 sau 共用同一格式/路径（publish/cookies/bilibili/<account>.json），两条路径可互换。
启用：config.yaml 里 domestic.bilibili.backend: biliup
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from publish.adapters.base import Adapter, AuthError, PublishError, PublishResult
from publish.adapters.domestic import SAU_TZ_NAME, _tail, cookie_file
from publish.models import PublishContext
from publish.timeutil import get_tz

BVID_RE = re.compile(r"\b(BV[0-9A-Za-z]{10})\b")


def find_biliup(cfg: dict) -> Path | None:
    """查找 biliup 可执行文件：配置 > PATH > sau 自动下载的位置。"""
    explicit = ((cfg.get("domestic") or {}).get("bilibili") or {}).get("biliup_path")
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    on_path = shutil.which("biliup")
    if on_path:
        return Path(on_path)
    root = Path.home() / ".social-auto-upload" / "tools" / "biliup"      # 上游 runtime.py 的下载目录
    for cand in root.rglob("biliup*") if root.is_dir() else []:
        if cand.is_file() and cand.name.lower() in ("biliup", "biliup.exe"):
            return cand
    return None


def build_biliup_args(ctx: PublishContext, cfg: dict, biliup: str = "biliup") -> list[str]:
    """biliup 命令行（纯函数）。--dtime 为 10 位时间戳，且需距提交 >4 小时（biliup 帮助文本）。"""
    bcfg = (cfg.get("domestic") or {}).get("bilibili") or {}
    desc = ctx.desc or ctx.title
    args = [
        biliup, "-u", str(cookie_file("bilibili", ctx.account)), "upload", str(ctx.video),
        "--title", ctx.title, "--desc", desc, "--tid", str(bcfg.get("tid", 21)),
        "--copyright", str(bcfg.get("copyright", 1)),
    ]
    if str(bcfg.get("copyright", 1)) == "2":
        args += ["--source", ctx.source_url or ""]
    if ctx.tags:
        args += ["--tag", ",".join(t.replace(",", "") for t in ctx.tags)]
    if ctx.cover:
        args += ["--cover", str(ctx.cover)]
    if ctx.publish_at is not None:
        args += ["--dtime", str(int(ctx.publish_at.astimezone(get_tz(SAU_TZ_NAME)).timestamp()))]
    if bcfg.get("extra_fields"):
        args += ["--extra-fields", str(bcfg["extra_fields"])]
    return args


class BiliupAdapter(Adapter):
    platform = "bilibili"

    def check(self, ctx: PublishContext) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warns: list[str] = []
        if find_biliup(self.cfg) is None:
            warns.append("未找到 biliup 可执行文件（配置 domestic.bilibili.biliup_path，或放入 PATH，"
                         "或先跑一次 `sau bilibili login` 让上游自动下载）")
        if not cookie_file("bilibili", ctx.account).is_file():
            warns.append(f"账号 {ctx.account!r} 未登录：python -m publish login bilibili --account {ctx.account}")
        if ctx.ai_generated and not ((self.cfg.get("domestic") or {}).get("bilibili") or {}).get("extra_fields"):
            msg = "biliup 无专用的 AI 声明参数；需自行抓包后填 domestic.bilibili.extra_fields，否则发布后手动补勾"
            if (self.cfg.get("ai_declaration") or {}).get("unsupported_policy") == "fail":
                errors.append(msg + "；unsupported_policy=fail，拒绝发布")
            else:
                warns.append(msg)
        return errors, warns

    def describe(self, ctx: PublishContext) -> list[str]:
        argv = build_biliup_args(ctx, self.cfg)
        return [
            f"[bilibili/biliup] 以账号 {ctx.account!r} 发布: {ctx.video.name}",
            "  cmd: " + " ".join(f'"{a}"' if (" " in a or not a) else a for a in argv),
        ]

    def publish(self, ctx: PublishContext) -> PublishResult:
        exe = find_biliup(self.cfg)
        if exe is None:
            raise PublishError("找不到 biliup 可执行文件，请配置 domestic.bilibili.biliup_path")
        if not cookie_file("bilibili", ctx.account).is_file():
            raise AuthError(f"B 站账号 {ctx.account!r} 未登录，请先: python -m publish login bilibili --account {ctx.account}")
        argv = build_biliup_args(ctx, self.cfg, biliup=str(exe))
        timeout = int((self.cfg.get("domestic") or {}).get("timeout_sec", 3600))
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, env={**os.environ, "RUST_LOG": "info"}, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise PublishError(f"biliup 超过 {timeout}s 未完成") from exc
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            raise PublishError(f"biliup 退出码 {proc.returncode}:\n{_tail(out)}")
        m = BVID_RE.search(out)
        ai = "not_needed" if not ctx.ai_generated else "manual_required"
        if ctx.ai_generated:
            ctx.warnings.append("B 站 AI 声明需手动补勾（biliup 无对应参数）")
        return PublishResult(
            video_id=m.group(1) if m else None,
            url=f"https://www.bilibili.com/video/{m.group(1)}" if m else None,
            ai_declaration=ai,
            extra={"backend": "biliup", "output_tail": _tail(out, 6)},
        )

