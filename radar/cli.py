"""命令行入口：python -m radar run|render。"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from . import __version__
from .config import load_config, resolve_workspace
from .models import SOURCES, utcnow


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m radar", description="爆款雷达：发现可搬运/可借鉴的短视频爆款")
    p.add_argument("--version", action="version", version=f"radar {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    p.add_argument("--config", help="配置文件路径（默认 radar/config.yaml，不存在则用 config.example.yaml）")
    p.add_argument("--workspace", help="workspace 目录（默认 media-factory/workspace）")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="拉取数据源并生成 candidates.json 与 radar.html")
    r.add_argument("--sources", help=f"逗号分隔，可选：{','.join(SOURCES)}（默认读配置 run.sources）")
    r.add_argument("--limit", type=int, help="最多输出条数（manual 不受限）")
    r.add_argument("--dry-run", "--offline-sample", dest="offline", action="store_true",
                   help="离线样例模式：不访问外网、不写 seen.json，用内置样例生成 candidates.json 与 radar.html")
    r.add_argument("--include-seen", action="store_true", help="不过滤 seen.json 中已推荐过的条目")
    r.add_argument("--no-seen-update", action="store_true", help="本次不更新 seen.json")

    sub.add_parser("render", help="仅用现有 candidates.json 重新生成 radar.html")
    return p


def cmd_run(args, cfg, ws) -> int:
    from . import dedup, pipeline, render

    run_cfg = cfg.get("run") or {}
    sources = [s.strip() for s in (args.sources or ",".join(run_cfg.get("sources", SOURCES))).split(",") if s.strip()]
    limit = args.limit if args.limit is not None else int(run_cfg.get("limit", 50))
    now = utcnow()
    inbox = pipeline.inbox_dir(ws)
    seen_path = inbox / "seen.json"

    raw, report = pipeline.collect(cfg, sources, ws, offline=args.offline, now=now)
    use_seen = bool(run_cfg.get("skip_seen", True)) and not args.include_seen and not args.offline
    seen = dedup.load_seen(seen_path)
    final = pipeline.process(raw, cfg, now, seen if use_seen else None, limit)

    pipeline.write_candidates(inbox / "candidates.json", final)
    render.write_html(inbox / "radar.html", final, now.astimezone().strftime("%Y-%m-%d %H:%M:%S"))
    if not args.offline and not args.no_seen_update:
        dedup.save_seen(seen_path, dedup.mark_seen([c for c in final if c["source"] != "manual"], seen))
    (inbox / "radar_last_run.json").write_text(json.dumps(
        {"time": now.isoformat(timespec="seconds"), "offline": args.offline, "sources": report,
         "output_count": len(final)}, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[radar] 模式：{'离线样例' if args.offline else '在线'}")
    for name, rep in report.items():
        extra = f"  原因：{rep['error']}" if rep.get("error") else ""
        print(f"[radar]   {name:9s} {rep['status']:8s} 原始 {rep['count']} 条{extra}")
        for w in rep.get("warnings") or []:
            print(f"[radar]     ⚠ {w}")
    print(f"[radar] 输出 {len(final)} 条 -> {inbox / 'candidates.json'}")
    print(f"[radar] 选品页 -> {inbox / 'radar.html'}")
    # 所有请求的来源都失败才视为失败
    active = [r for r in report.values() if r["status"] != "disabled"]
    return 1 if active and all(r["status"] == "error" for r in active) else 0


def cmd_render(args, cfg, ws) -> int:
    from . import pipeline, render
    inbox = pipeline.inbox_dir(ws)
    path = inbox / "candidates.json"
    if not path.exists():
        print(f"[radar] 找不到 {path}，请先运行 `python -m radar run`（或加 --offline-sample）", file=sys.stderr)
        return 2
    cands = pipeline.read_candidates(path)
    out = render.write_html(inbox / "radar.html", cands, utcnow().astimezone().strftime("%Y-%m-%d %H:%M:%S"))
    print(f"[radar] 已从 {len(cands)} 条候选重新生成 -> {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(args.config)
    except Exception as e:
        print(f"[radar] 配置加载失败：{e}", file=sys.stderr)
        return 2
    ws = resolve_workspace(cfg, args.workspace)
    return {"run": cmd_run, "render": cmd_render}[args.cmd](args, cfg, ws)
