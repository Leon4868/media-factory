"""国内平台适配层：通过 subprocess 调用 vendor/social-auto-upload 的统一 CLI（`sau`）。

上游真实接口（以仓库代码为准，commit 见 README）：
  sau <platform> login        --account <name> [--headed|--headless]
  sau <platform> check        --account <name>
  sau <platform> upload-video --account <name> --file <mp4> --title <t> [--desc] [--tags a,b]
                              [--schedule "YYYY-MM-DD HH:MM"(北京时间)] [--thumbnail <img>] ...
  抖音独有 --declaration "内容由AI生成"；B 站 --tid 必填且内部转调 biliup。
我们不直接用 `sau` 入口，而是用 adapters/_sau_launcher.py 作为入口——它在不改上游源码的前提下
注入 conf 垫片、重定向 cookie 目录、修正 AI 声明行为（见该文件顶部说明）。

上游 CLI 只打印「upload submitted」，不返回作品链接 / ID，所以日志里 url/video_id 为 null。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from publish.adapters.base import Adapter, AuthError, PublishError, PublishResult
from publish.config import (
    COOKIES_DIR,
    PUBLISH_DIR,
    RUNTIME_DIR,
    SAU_VENV_DIR,
    VENDOR_SAU_DIR,
)
from publish.models import DOMESTIC_PLATFORMS, PublishContext, safe_name
from publish.timeutil import get_tz

LAUNCHER = Path(__file__).resolve().parent / "_sau_launcher.py"
SAU_RUNTIME_DIR = RUNTIME_DIR / "sau"
SAU_TZ_NAME = "Asia/Shanghai"           # 上游 --schedule 一律按北京时间
SCHEDULE_FMT = "%Y-%m-%d %H:%M"
# 上游没有 AI 声明能力的平台（需要人工补勾）
NO_AI_SUPPORT = ("kuaishou", "bilibili")
XHS_MAX_TAGS = 10                        # 上游 CLI 硬限制


# ---------------------------------------------------------------- 路径 / 环境
def cookie_file(platform: str, account: str) -> Path:
    return COOKIES_DIR / platform / f"{safe_name(account)}.json"


def sau_python(cfg: dict) -> str:
    """运行上游的解释器：配置 > publish/.venv_sau > 当前解释器。"""
    explicit = (cfg.get("domestic") or {}).get("sau_python")
    if explicit:
        return str(explicit)
    for rel in ("Scripts/python.exe", "bin/python"):
        cand = SAU_VENV_DIR / rel
        if cand.is_file():
            return str(cand)
    return sys.executable


def sau_env(cfg: dict, ai_generated: bool | None = None) -> dict[str, str]:
    dom = cfg.get("domestic") or {}
    env = os.environ.copy()
    env.update(
        {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "PUBLISH_SAU_VENDOR": str(VENDOR_SAU_DIR),
            "PUBLISH_SAU_RUNTIME": str(SAU_RUNTIME_DIR),
            "PUBLISH_COOKIES_DIR": str(COOKIES_DIR),
            "PUBLISH_SAU_CONF": json.dumps(dom.get("conf_overrides") or {}, ensure_ascii=False),
            "PUBLISH_DOUYIN_DECL": str(dom.get("douyin_declaration", "内容由AI生成")),
            "PUBLISH_TENCENT_LABEL": str(dom.get("tencent_label", "含AI生成内容")),
            "PUBLISH_XHS_AI_LABEL": str(dom.get("xiaohongshu_ai_label", "笔记含AI合成内容")),
        }
    )
    if ai_generated is not None:
        env["PUBLISH_AI"] = "1" if ai_generated else "0"
    else:
        env.pop("PUBLISH_AI", None)
    return env


def launcher_argv(cfg: dict, sau_args: list[str]) -> list[str]:
    return [sau_python(cfg), str(LAUNCHER), *sau_args]


def _kill_tree(pid: int) -> None:
    """超时后连同浏览器子进程一起结束（Windows 的 Popen.kill 不会杀孙进程）。"""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
    else:  # pragma: no cover
        os.kill(pid, 9)


def run_launcher(
    cfg: dict, sau_args: list[str], ai_generated: bool | None = None,
    interactive: bool = False, timeout: int | None = None,
) -> tuple[int, str]:
    """执行启动器。interactive=True 时继承终端（登录扫码用），返回的输出为空。"""
    argv = launcher_argv(cfg, sau_args)
    SAU_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    env = sau_env(cfg, ai_generated)
    if interactive:
        return subprocess.run(argv, env=env, cwd=str(SAU_RUNTIME_DIR), check=False).returncode, ""
    proc = subprocess.Popen(
        argv, env=env, cwd=str(SAU_RUNTIME_DIR),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc.pid)
        out, _ = proc.communicate()
        return 124, (out or "") + f"\n[publish] 子进程超过 {timeout}s 被终止"
    return proc.returncode, out or ""


# ---------------------------------------------------------------- 参数构造（纯函数，便于单测）
def schedule_str(ctx: PublishContext) -> str | None:
    if ctx.publish_at is None:
        return None
    return ctx.publish_at.astimezone(get_tz(SAU_TZ_NAME)).strftime(SCHEDULE_FMT)


def build_sau_args(ctx: PublishContext, cfg: dict) -> list[str]:
    """把 PublishContext 转成上游 `upload-video` 的参数列表（不含启动器与解释器）。"""
    dom = cfg.get("domestic") or {}
    p = ctx.platform
    tags = [t.replace(",", "") for t in ctx.tags if t.replace(",", "").strip()]
    desc = ctx.desc
    if p == "xiaohongshu":
        tags = tags[:XHS_MAX_TAGS]
    elif p == "kuaishou":
        # 快手硬限制全篇最多 4 个 #话题；剥离 desc 自带 #tag 并限制 tags≤3，彻底避免超限拒发
        import re
        desc = re.sub(r"#\S+", "", desc or "").strip()
        tags = tags[:3]
    if p == "bilibili" and not desc:
        desc = ctx.title                       # 上游 --desc 对 B 站必填
    args = [p, "upload-video", "--account", ctx.account, "--file", str(ctx.video), "--title", ctx.title]
    if desc:
        args += ["--desc", desc]
    if tags:
        args += ["--tags", ",".join(tags)]
    sched = schedule_str(ctx)
    if sched:
        args += ["--schedule", sched]
    if ctx.cover:
        args += ["--thumbnail", str(ctx.cover)]
    if p == "douyin" and ctx.ai_generated:
        args += ["--declaration", str(dom.get("douyin_declaration", "内容由AI生成"))]
    if p == "bilibili":
        args += ["--tid", str((dom.get("bilibili") or {}).get("tid", 21))]
    else:                                      # B 站走 biliup，没有浏览器运行时参数
        args.append("--headless" if dom.get("headless", True) else "--headed")
    return args


def interpret_ai_declaration(platform: str, ai_generated: bool, output: str) -> str:
    """根据上游/启动器的输出判断 AI 声明结果。"""
    if not ai_generated:
        return "not_needed"
    if platform in NO_AI_SUPPORT:
        return "manual_required"
    if platform == "douyin":
        return "confirmed" if ("AI_DECLARATION=confirmed platform=douyin" in output or "自主声明已选择" in output) else "unconfirmed"
    if platform == "tencent":
        return "confirmed" if "视频标注已选择" in output else "unconfirmed"
    if platform == "xiaohongshu":
        if "AI_DECLARATION=attempted" in output:
            return "attempted_unverified"
        return "failed_manual_required"
    return "unconfirmed"


_AUTH_HINTS = re.compile(r"cookie.*(missing|expired)|login --account|请先.*登录|登录.*失效|account file is missing", re.I)


def _tail(text: str, n: int = 12) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return "\n".join(lines[-n:])


# ---------------------------------------------------------------- 适配器
class DomesticAdapter(Adapter):
    """抖音 / 小红书 / 快手 / 视频号 / B站（sau 路径）。"""

    def __init__(self, cfg: dict, platform: str):
        super().__init__(cfg)
        if platform not in DOMESTIC_PLATFORMS:
            raise ValueError(f"非国内平台: {platform}")
        self.platform = platform

    def check(self, ctx: PublishContext) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warns: list[str] = []
        if not (VENDOR_SAU_DIR / "sau_cli.py").is_file():
            errors.append(f"vendor 缺失：{VENDOR_SAU_DIR}（请 git clone dreammis/social-auto-upload 到 vendor/）")
        if sau_python(self.cfg) == sys.executable and not SAU_VENV_DIR.exists():
            warns.append("未找到 publish/.venv_sau，将用当前解释器运行上游（缺依赖会失败）；建议先 `python -m publish setup-domestic`")
        if not cookie_file(ctx.platform, ctx.account).is_file():
            warns.append(f"账号 {ctx.account!r} 未登录：python -m publish login {ctx.platform} --account {ctx.account}")
        if ctx.ai_generated and ctx.platform in NO_AI_SUPPORT:
            msg = (f"{ctx.platform} 上游不支持自动勾选「内容由AI生成」，发布后需到创作中心手动补勾"
                   "（日志 ai_declaration=manual_required）")
            if (self.cfg.get("ai_declaration") or {}).get("unsupported_policy") == "fail":
                errors.append(msg + "；unsupported_policy=fail，拒绝发布")
            else:
                warns.append(msg)
        if ctx.platform == "xiaohongshu" and len(ctx.tags) > XHS_MAX_TAGS:
            warns.append(f"小红书标签最多 {XHS_MAX_TAGS} 个，将只取前 {XHS_MAX_TAGS} 个")
        return errors, warns

    def describe(self, ctx: PublishContext) -> list[str]:
        argv = launcher_argv(self.cfg, build_sau_args(ctx, self.cfg))
        shown = " ".join(f'"{a}"' if (" " in a or not a) else a for a in argv)
        lines = [
            f"[{ctx.platform}] 以账号 {ctx.account!r} 经 social-auto-upload 发布: {ctx.video.name}",
            f"  PUBLISH_AI={'1' if ctx.ai_generated else '0'}  cookie={cookie_file(ctx.platform, ctx.account)}",
            f"  cmd: {shown}",
        ]
        if ctx.publish_at:
            lines.append(f"  定时(北京时间): {schedule_str(ctx)}")
        return lines

    def publish(self, ctx: PublishContext) -> PublishResult:
        ck = cookie_file(ctx.platform, ctx.account)
        if not ck.is_file():
            raise AuthError(
                f"{ctx.platform} 账号 {ctx.account!r} 未登录（缺少 {ck}）。"
                f"请先运行: python -m publish login {ctx.platform} --account {ctx.account}"
            )
        timeout = int((self.cfg.get("domestic") or {}).get("timeout_sec", 3600))
        rc, out = run_launcher(self.cfg, build_sau_args(ctx, self.cfg), ai_generated=ctx.ai_generated, timeout=timeout)
        if rc != 0:
            if _AUTH_HINTS.search(out):
                raise AuthError(
                    f"{ctx.platform} 登录态失效。请重新登录: python -m publish login {ctx.platform} --account {ctx.account}\n"
                    + _tail(out)
                )
            raise PublishError(f"social-auto-upload 退出码 {rc}:\n{_tail(out)}")
        ai = interpret_ai_declaration(ctx.platform, ctx.ai_generated, out)
        if ai in ("manual_required", "failed_manual_required", "unconfirmed", "attempted_unverified"):
            ctx.warnings.append(f"AI 声明状态={ai}：请到 {ctx.platform} 创作中心核对/手动补勾「内容由AI生成」")
        return PublishResult(
            video_id=None,
            url=None,
            ai_declaration=ai,
            extra={"note": "上游 CLI 不返回作品链接/ID，请到创作中心核对", "output_tail": _tail(out, 6)},
        )


def login(cfg: dict, platform: str, account: str) -> int:
    """扫码/浏览器登录封装：继承终端交互，cookie 落到 publish/cookies/<platform>/<account>.json。"""
    if platform not in DOMESTIC_PLATFORMS:
        raise ValueError(f"login 仅支持国内平台: {', '.join(DOMESTIC_PLATFORMS)}")
    args = [platform, "login", "--account", account]
    if platform not in ("bilibili", "wechat"):
        args.append("--headed" if (cfg.get("domestic") or {}).get("login_headed", True) else "--headless")
    rc, _ = run_launcher(cfg, args, interactive=True)
    ck = cookie_file(platform, account)
    print(f"cookie 文件: {ck}  {'(已生成)' if ck.is_file() else '(未生成)'}")
    return rc


def check_login(cfg: dict, platform: str, account: str) -> tuple[bool, str]:
    """调用上游 `check`（会联网 / 启动无头浏览器；仅供 `login --check` 手动使用）。"""
    rc, out = run_launcher(cfg, [platform, "check", "--account", account], timeout=180)
    return rc == 0, _tail(out, 4)


def selfcheck(cfg: dict) -> tuple[bool, str]:
    """doctor 用：验证上游可导入、patch 全部命中。不触网、不启浏览器。"""
    rc, out = run_launcher(cfg, ["--selfcheck"], ai_generated=True, timeout=180)
    return rc == 0, _tail(out, 20)
