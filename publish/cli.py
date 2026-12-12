"""命令行入口：python -m publish <plan|run|status|auth|login|setup-domestic|doctor>"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from publish import __version__
from publish.config import (
    COOKIES_DIR,
    SAU_VENV_DIR,
    VENDOR_SAU_DIR,
    load_config,
    published_dir,
    ready_dir,
)
from publish.models import DOMESTIC_PLATFORMS, PLATFORMS, MetaError, discover_jobs, load_job, save_meta
from publish.planner import plan_jobs
from publish.timeutil import get_tz, parse_dt


def _csv_set(value: str | None, allowed: tuple[str, ...] | None = None, what: str = "值") -> set[str] | None:
    if not value:
        return None
    items = {x.strip() for x in value.split(",") if x.strip()}
    if allowed:
        bad = items - set(allowed)
        if bad:
            raise SystemExit(f"未知{what}: {', '.join(sorted(bad))}；可选: {', '.join(allowed)}")
    return items


def _paths(args, cfg) -> tuple[Path, Path]:
    ready = Path(args.ready) if getattr(args, "ready", None) else ready_dir(cfg)
    pub = Path(args.published) if getattr(args, "published", None) else published_dir(cfg)
    return ready, pub


# ------------------------------------------------------------------ plan
def cmd_plan(args, cfg) -> int:
    ready, _ = _paths(args, cfg)
    base_tz = get_tz(cfg.get("timezone", "Asia/Shanghai"))
    try:
        start, _naive = parse_dt(args.start, base_tz)
    except ValueError as exc:
        print(f"--start 无效: {exc}", file=sys.stderr)
        return 2
    jobs = []
    for jdir in discover_jobs(ready):
        try:
            jobs.append(load_job(jdir))
        except MetaError as exc:
            print(f"跳过 {jdir.name}: {exc}", file=sys.stderr)
    if not jobs:
        print(f"{ready} 下没有就绪 job")
        return 0
    try:
        changes = plan_jobs(
            jobs, cfg, start=start, per_day=args.per_day, jitter_min=args.jitter_min,
            seed=args.seed, overwrite=args.overwrite, platforms=_csv_set(args.platform, PLATFORMS, "平台"),
        )
    except (ValueError, RuntimeError) as exc:
        print(f"plan 失败: {exc}", file=sys.stderr)
        return 2
    if not changes:
        print("没有需要分配时间的 target（均已有 publish_at；用 --overwrite 重排）")
        return 0
    print(f"{'job_id':<28}{'platform':<13}{'account':<14}publish_at")
    for c in changes:
        print(f"{c.job_id:<28}{c.platform:<13}{c.account:<14}{c.new}")
    if args.dry_run:
        print(f"\n[DRY-RUN] 共 {len(changes)} 个 target，未写回 meta.json")
        return 0
    touched = {c.job_id for c in changes}
    for job in jobs:
        if job.job_id in touched:
            save_meta(job)
    print(f"\n已写回 {len(touched)} 个 meta.json，共 {len(changes)} 个 target")
    return 0


# ------------------------------------------------------------------ run
def cmd_run(args, cfg) -> int:
    from publish.runner import run_jobs

    ready, pub = _paths(args, cfg)
    summary = run_jobs(
        cfg, ready, pub,
        dry_run=args.dry_run,
        platforms=_csv_set(args.platform, PLATFORMS, "平台"),
        job_ids=_csv_set(args.job),
        limit=args.limit,
        move=not args.no_move,
        force=args.force,
    )
    return summary.exit_code


# ------------------------------------------------------------------ status
def cmd_status(args, cfg) -> int:
    from publish.runner import collect_status, count_published

    ready, pub = _paths(args, cfg)
    rows = collect_status(ready, pub)
    if rows:
        print(f"{'job_id':<28}{'platform':<13}{'account':<14}{'publish_at':<27}state")
        for r in sorted(rows, key=lambda r: (str(r["publish_at"] or "9"), r["job_id"])):
            print(f"{r['job_id']:<28}{str(r['platform']):<13}{str(r['account']):<14}"
                  f"{str(r['publish_at'] or '-'):<27}{r['state']}")
    else:
        print(f"{ready} 队列为空")
    dirs, ok = count_published(pub)
    print(f"\n待发布 target: {len(rows)}；已归档 job: {dirs}；日志成功记录: {ok}（{pub / 'publish_log.jsonl'}）")
    return 0


# ------------------------------------------------------------------ auth / login
def cmd_auth(args, cfg) -> int:
    from publish.adapters.base import PublishError
    from publish.adapters.youtube import authorize

    try:
        path = authorize(args.account, cfg, open_browser=not args.no_browser)
    except PublishError as exc:
        print(f"授权失败: {exc}", file=sys.stderr)
        return 1
    print(f"授权成功，token 已保存: {path}")
    return 0


def cmd_login(args, cfg) -> int:
    if args.platform == "x":
        from publish.adapters import x as x_mod
        if args.check:
            ok, tail = x_mod.check_login(cfg, args.account)
            print(("valid" if ok else "invalid") + (f"\n{tail}" if tail else ""))
            return 0 if ok else 1
        return x_mod.login(cfg, args.account)
    from publish.adapters import domestic

    if args.check:
        ok, tail = domestic.check_login(cfg, args.platform, args.account)
        print(("valid" if ok else "invalid") + (f"\n{tail}" if tail else ""))
        return 0 if ok else 1
    return domestic.login(cfg, args.platform, args.account)


# ------------------------------------------------------------------ setup-domestic
def cmd_setup_domestic(args, cfg) -> int:
    """建独立 venv，装上游依赖（取自上游 pyproject.toml），并安装 patchright 的 chromium。"""
    import os
    import tomllib

    pyproject = VENDOR_SAU_DIR / "pyproject.toml"
    if not pyproject.is_file():
        print(f"缺少 {pyproject}，请先: git clone https://github.com/dreammis/social-auto-upload {VENDOR_SAU_DIR}")
        return 1
    deps = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["dependencies"]
    if sys.version_info[:2] not in ((3, 10), (3, 11), (3, 12)):
        print("警告：上游声明 Python >=3.10,<3.13，当前解释器版本可能不兼容")
    py = SAU_VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not py.is_file():
        print(f"创建 venv: {SAU_VENV_DIR}")
        subprocess.run([sys.executable, "-m", "venv", str(SAU_VENV_DIR)], check=True)
    print(f"安装上游依赖: {', '.join(deps)}")
    subprocess.run([str(py), "-m", "pip", "install", "--disable-pip-version-check", *deps], check=True)
    if args.skip_browser:
        print("已跳过 chromium 安装（--skip-browser）")
        return 0
    env = os.environ.copy()
    if args.mirror:
        env["PLAYWRIGHT_DOWNLOAD_HOST"] = "https://npmmirror.com/mirrors/playwright"
    print("安装 patchright chromium（体积较大，需要联网）...")
    rc = subprocess.run([str(py), "-m", "patchright", "install", "chromium"], env=env, check=False).returncode
    return rc


# ------------------------------------------------------------------ doctor
def cmd_doctor(args, cfg) -> int:
    from publish.adapters import domestic
    from publish.adapters.biliup_adapter import find_biliup
    from publish.adapters.youtube import YT_COOKIE_DIR

    def line(ok: bool | None, text: str) -> None:
        print(f"[{'OK' if ok else ('--' if ok is None else '!!')}] {text}")

    print(f"publish {__version__}  python {sys.version.split()[0]}")
    line(True, f"workspace: ready={ready_dir(cfg)} published={published_dir(cfg)}")
    # YouTube
    try:
        import googleapiclient  # noqa: F401
        import google_auth_oauthlib  # noqa: F401
        line(True, "Google 依赖已安装")
    except ImportError:
        line(False, "缺少 Google 依赖：pip install -r publish/requirements.txt")
    secrets = sorted(YT_COOKIE_DIR.glob("client_secret*.json")) if YT_COOKIE_DIR.is_dir() else []
    line(bool(secrets), f"YouTube client_secret: {[s.name for s in secrets] or '未找到，见 README'}")
    tokens = sorted(YT_COOKIE_DIR.glob("token_*.json")) if YT_COOKIE_DIR.is_dir() else []
    line(bool(tokens) or None, f"YouTube 已授权账号: {[t.stem[6:] for t in tokens] or '无'}")
    # 国内
    sau_ok = (VENDOR_SAU_DIR / "sau_cli.py").is_file()
    line(sau_ok, f"vendor/social-auto-upload: {'存在' if sau_ok else '缺失'}")
    if sau_ok:
        try:
            rev = subprocess.run(["git", "-C", str(VENDOR_SAU_DIR), "rev-parse", "--short", "HEAD"],
                                 capture_output=True, text=True, check=False).stdout.strip()
            line(True, f"上游 commit: {rev or '未知'}")
        except OSError:
            pass
    venv_ok = SAU_VENV_DIR.exists()
    line(venv_ok, f"sau venv: {SAU_VENV_DIR if venv_ok else '未创建，运行 python -m publish setup-domestic'}")
    if sau_ok and (venv_ok or (cfg.get("domestic") or {}).get("sau_python")):
        ok, tail = domestic.selfcheck(cfg)
        line(ok, "上游自检（导入 + patch）:\n      " + tail.replace("\n", "\n      "))
    for plat in (*DOMESTIC_PLATFORMS, "x"):
        d = COOKIES_DIR / plat
        names = sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []
        line(bool(names) or None, f"{plat} 已登录账号: {names or '无'}")
    line(find_biliup(cfg) is not None or None, f"biliup: {find_biliup(cfg) or '未找到（仅 backend=biliup 时需要）'}")
    return 0


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="配置文件路径，默认 publish/config.yaml（可不存在）")

    p = argparse.ArgumentParser(prog="python -m publish", description="Media Factory 统一发布器")
    p.add_argument("--version", action="version", version=f"publish {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def add_paths(sp):
        sp.add_argument("--ready", help="03_ready 目录，默认取 workspace/03_ready")
        sp.add_argument("--published", help="04_published 目录，默认取 workspace/04_published")

    sp = sub.add_parser("plan", parents=[common], help="为就绪 job 自动分配 publish_at 并写回 meta.json")
    add_paths(sp)
    sp.add_argument("--start", required=True, help='起始时间，如 "2026-12-14 12:00"（按配置 timezone 解释）')
    sp.add_argument("--per-day", type=int, default=3, help="同一账号每天最多几条（默认 3）")
    sp.add_argument("--jitter-min", type=int, default=None, help="随机抖动±分钟，默认取配置（30）")
    sp.add_argument("--seed", type=int, default=None, help="随机种子（复现同一排期）")
    sp.add_argument("--overwrite", action="store_true", help="重排已有 publish_at 的 target")
    sp.add_argument("--platform", help="只排这些平台，逗号分隔")
    sp.add_argument("--dry-run", action="store_true", help="只打印排期，不写回 meta.json")
    sp.set_defaults(func=cmd_plan)

    sp = sub.add_parser("run", parents=[common], help="执行发布（--dry-run 不触网、不启浏览器）")
    add_paths(sp)
    sp.add_argument("--dry-run", action="store_true", help="仅校验并打印将执行的动作")
    sp.add_argument("--platform", help="只发这些平台，逗号分隔，如 youtube,douyin")
    sp.add_argument("--job", help="只发这些 job_id，逗号分隔")
    sp.add_argument("--limit", type=int, help="最多处理前 N 个 job")
    sp.add_argument("--no-move", action="store_true", help="全部成功后也不归档（调试用）")
    sp.add_argument("--force", action="store_true",
                    help="忽略日志里已成功的记录，强制重发（务必搭配 --platform/--job，并先在平台删除旧作品）")
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("status", parents=[common], help="查看发布队列")
    add_paths(sp)
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("auth", parents=[common], help="OAuth 授权（目前仅 youtube）")
    sp.add_argument("platform", choices=["youtube"])
    sp.add_argument("--account", required=True, help="账号别名（token 按别名分别保存）")
    sp.add_argument("--no-browser", action="store_true", help="不自动打开浏览器，只打印授权链接")
    sp.set_defaults(func=cmd_auth)

    sp = sub.add_parser("login", parents=[common], help="浏览器/扫码登录（国内平台 + X.com）")
    sp.add_argument("platform", choices=[*DOMESTIC_PLATFORMS, "x"])
    sp.add_argument("--account", required=True, help="账号别名，cookie 存 publish/cookies/<platform>/<account>.json")
    sp.add_argument("--check", action="store_true", help="只检查已保存的登录态（会联网并启动无头浏览器）")
    sp.set_defaults(func=cmd_login)

    sp = sub.add_parser("setup-domestic", parents=[common], help="创建 publish/.venv_sau 并安装上游依赖与 chromium")
    sp.add_argument("--skip-browser", action="store_true", help="不下载 chromium")
    sp.add_argument("--mirror", action="store_true", help="用 npmmirror 镜像下载 chromium（国内网络）")
    sp.set_defaults(func=cmd_setup_domestic)

    sp = sub.add_parser("doctor", parents=[common], help="环境自检（不触网）")
    sp.set_defaults(func=cmd_doctor)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):          # Windows 控制台默认 GBK，统一成 UTF-8 避免 ✓✗ 报错
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 2
    return int(args.func(args, cfg) or 0)


if __name__ == "__main__":
    sys.exit(main())
