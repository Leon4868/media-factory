"""X.com (Twitter) 适配器：复用 publish/.venv_sau 的 Patchright 浏览器自动发视频推文。

- 0 额外花费，适配免费 X 账号（≤ 280 字符文案 + ≤ 2分20秒 MP4 视频）。
- 自动走系统/环境变量代理（不禁用代理）。
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from publish.adapters import domestic
from publish.adapters.base import Adapter, AuthError, PublishError, PublishResult
from publish.config import COOKIES_DIR
from publish.models import PublishContext, safe_name

X_COOKIE_DIR = COOKIES_DIR / "x"
X_WORKER = Path(__file__).resolve().parent / "_x_worker.py"
MAX_TWEET_LEN = 275


def cookie_path(account: str) -> Path:
    return X_COOKIE_DIR / f"{safe_name(account)}.json"


def build_tweet_text(ctx: PublishContext) -> str:
    """构造 ≤275 字符的英文推文（适配免费 X 账号上限 280 字符）。"""
    title = (ctx.title or "").strip()
    tags = [f"#{t.replace(' ', '')}" for t in (ctx.tags or [])[:4] if t.strip()]
    tags_str = " ".join(tags)
    if title and tags_str and len(title) + 2 + len(tags_str) <= MAX_TWEET_LEN:
        return f"{title}\n\n{tags_str}"
    if title:
        return title[:MAX_TWEET_LEN]
    clean_desc = re.sub(r"\s+", " ", (ctx.desc or "")).strip()
    return clean_desc[:MAX_TWEET_LEN]


def login(cfg: dict, account: str, timeout: int = 300) -> int:
    py = domestic.sau_python(cfg)
    cp = cookie_path(account)
    cp.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [py, str(X_WORKER), "login", "--cookie", str(cp), "--timeout", str(timeout)],
        env=env, check=False,
    ).returncode


def check_login(cfg: dict, account: str) -> tuple[bool, str]:
    py = domestic.sau_python(cfg)
    cp = cookie_path(account)
    if not cp.is_file():
        return False, "cookie 文件不存在"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [py, str(X_WORKER), "check", "--cookie", str(cp)],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0, out.strip()


class XAdapter(Adapter):
    platform = "x"

    def check(self, ctx: PublishContext) -> tuple[list[str], list[str]]:
        warns = []
        if not cookie_path(ctx.account).is_file():
            warns.append(
                f"X 账号 {ctx.account!r} 尚未登录，请先执行: "
                f"python -m publish login x --account {ctx.account}"
            )
        return [], warns

    def describe(self, ctx: PublishContext) -> list[str]:
        text = build_tweet_text(ctx)
        return [
            f"[x] 以账号 {ctx.account!r} 经 Patchright 发布视频推文: {ctx.video.name}",
            f"  cookie: {cookie_path(ctx.account)}",
            f"  text  : {text.replace(chr(10), ' ')}",
        ]

    def publish(self, ctx: PublishContext) -> PublishResult:
        cp = cookie_path(ctx.account)
        if not cp.is_file():
            raise AuthError(
                f"X 账号 {ctx.account!r} 未登录，请先运行: python -m publish login x --account {ctx.account}"
            )
        py = domestic.sau_python(self.cfg)
        text = build_tweet_text(ctx)
        x_cfg = self.cfg.get("x") or {}
        cmd = [py, str(X_WORKER), "post", "--cookie", str(cp), "--video", str(ctx.video), "--text", text]
        if x_cfg.get("headless", True):
            cmd.append("--headless")
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        proc = subprocess.run(
            cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300, check=False,
        )
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        if proc.returncode == 2:
            raise AuthError(f"X 登录态失效: {out}")
        if proc.returncode != 0 or "X_POST_SUCCESS" not in out:
            tail = "\n".join(out.splitlines()[-15:])
            raise PublishError(f"X 发布失败（退出码 {proc.returncode}）:\n{tail}")
        extra: dict[str, Any] = {"text": text}
        return PublishResult(
            video_id=None,
            url=None,
            ai_declaration="not_needed" if not ctx.ai_generated else "manual_required",
            extra=extra,
        )
