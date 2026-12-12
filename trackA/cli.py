"""命令行入口：gen / ingest / handoff / niches / selftest。"""
from __future__ import annotations

import argparse
import random
import sys
from datetime import datetime
from pathlib import Path

from . import __version__
from .paths import PROJECT_ROOT, candidates_file, load_config, prompts_dir, workspace_dir


def _utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m trackA", description="轨道 A：AI 视觉奇观 Prompt 工厂 + Veo 片段入库/交接（0 额外花费）")
    p.add_argument("--version", action="version", version=f"trackA {__version__}")
    p.add_argument("--workspace", help="workspace 根目录（默认 media-factory/workspace）")
    p.add_argument("--config", help="config.yaml 路径（默认 trackA/config.yaml）")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gen", help="批产分镜 Prompt 包")
    g.add_argument("--niche", required=True, help="细分方向 id/中文名；mix=混合全部；auto=按灵感种子自动匹配")
    g.add_argument("--count", type=int, default=20, help="idea 数量（默认 20）")
    g.add_argument("--out", help="输出 md 路径，默认 workspace/01_inbox/veo_prompts/<niche>_<日期>.md；批次名=文件名")
    g.add_argument("--seed", type=int, help="随机种子（相同 seed+参数 => 结果完全一致）；默认随机并写入包内")
    g.add_argument("--shots", type=int, choices=[3, 4, 5], help="每个 idea 的镜头数；默认 3~5 随机")
    g.add_argument("--from-candidates", nargs="?", const="__default__", metavar="PATH",
                   help="读取 candidates.json 的灵感条目作为种子（默认 workspace/01_inbox/candidates.json）")
    g.add_argument("--llm", choices=["auto", "off", "gemini"], default="auto",
                   help="auto=config 里有 GEMINI_API_KEY 才用；off=纯模板；gemini=强制尝试（失败仍降级）")

    i = sub.add_parser("ingest", help="把 Flow 下载的 mp4 入库并生成 plan.json")
    i.add_argument("--batch", required=True, help="批次名（= prompt 包文件名，不含扩展名）")
    i.add_argument("--clips-dir", required=True, help="Flow 下载目录")
    i.add_argument("--move", action="store_true", help="移动而不是复制")
    i.add_argument("--no-fallback", action="store_true", help="不按修改时间顺序兜底，只认文件名约定")
    i.add_argument("--recursive", action="store_true", help="递归扫描下载目录")
    i.add_argument("--force", action="store_true", help="已入库的镜头也覆盖")
    i.add_argument("--dry-run", action="store_true", help="只预览匹配结果，不复制/不写 plan")

    h = sub.add_parser("handoff", help="生成/执行 render concat 命令")
    h.add_argument("--batch", required=True)
    h.add_argument("--execute", action="store_true", help="真正执行（render 不可用时自动降级为 dry-run）")
    h.add_argument("--allow-partial", action="store_true", help="镜头不全的 idea 也交接")
    h.add_argument("--only", nargs="*", help="只处理这些 idea_id，如 idea_01 idea_03")

    sub.add_parser("niches", help="列出细分方向")
    sub.add_parser("selftest", help="离线自测（临时 workspace，不依赖网络）")
    return p


def _cmd_niches() -> int:
    from .engine import _combo_total, load_niches

    doc = load_niches()
    for nid, n in doc["niches"].items():
        print(f"{nid:<18} {n['name_zh']}  ({n['name_en']})  词库主体组合={_combo_total(n)}")
    return 0


def _cmd_gen(a, ws: Path, cfg: dict) -> int:
    from .engine import generate_pack, load_niches
    from .pack import write_pack
    from .seeds import load_seeds

    doc = load_niches()
    seeds = []
    if a.from_candidates:
        cpath = candidates_file(ws) if a.from_candidates == "__default__" else Path(a.from_candidates)
        seeds = load_seeds(cpath, limit=a.count)
        print(f"[灵感] 从 {cpath} 读取到 {len(seeds)} 条灵感种子")
        if not seeds:
            print("[灵感] 没有 route=track_a_inspiration 或已勾选的 reddit/aivideo 条目，其余 idea 纯随机生成")

    llm = None
    key = cfg.get("GEMINI_API_KEY")
    if a.llm != "off" and (key or a.llm == "gemini"):
        if not key:
            print("[Gemini] 未配置 GEMINI_API_KEY，使用本地模板")
        else:
            from .llm import make_gemini_llm
            try:
                llm = make_gemini_llm(key, cfg.get("gemini_model", "gemini-2.5-flash"))
            except ImportError:
                print("[Gemini] 未安装 google-genai（pip install google-genai），使用本地模板")

    seed = a.seed if a.seed is not None else random.SystemRandom().randrange(1, 10**9)
    if a.out:
        out = Path(a.out)
    else:
        out = prompts_dir(ws) / f"{a.niche}_{datetime.now():%Y%m%d_%H%M}.md"
    if out.suffix.lower() != ".md":
        out = out.with_name(out.name + ".md")
    batch = out.stem

    pack = generate_pack(doc, a.niche, a.count, seed, batch, shots=a.shots, seeds=seeds, llm=llm)
    paths = write_pack(pack, out)
    for w in pack["warnings"]:
        print("[警告]", w)
    n_shots = sum(len(i["shots"]) for i in pack["ideas"])
    print(f"[完成] batch={batch} niche={a.niche} seed={seed} mode={pack['mode']} "
          f"ideas={len(pack['ideas'])} shots={n_shots}")
    for k, v in paths.items():
        print(f"  {k:<5}: {v}")
    print(f"下一步：双击打开 {paths['html'].name} 开始在 Flow 里逐条生成")
    return 0


def _cmd_ingest(a, ws: Path) -> int:
    from .ingest import ingest

    r = ingest(a.batch, Path(a.clips_dir), ws, move=a.move, fallback=not a.no_fallback,
               dry_run=a.dry_run, force=a.force, recursive=a.recursive)
    tag = "[dry-run] " if r["dry_run"] else ""
    for x in r["actions"]:
        print(f"{tag}{x['idea']}_shot_{x['shot']}  <- {Path(x['src']).name}  ({x['method']})")
    if r["skipped_existing"]:
        print("已存在而跳过（用 --force 覆盖）:", ", ".join(r["skipped_existing"]))
    if r["duplicates"]:
        print("同一镜头有多个文件，已取最新，忽略旧文件:", ", ".join(Path(p).name for p in r["duplicates"]))
    if r["unmatched_extra"]:
        print("多余/无法匹配的文件（未处理）:", ", ".join(Path(p).name for p in r["unmatched_extra"]))
    print(f"缺失镜头 {len(r['missing'])} 个" + (": " + ", ".join(r["missing"][:12]) + (" ..." if len(r["missing"]) > 12 else "") if r["missing"] else ""))
    for i in r["plan"]["ideas"]:
        print(f"  {i['idea_id']}: {i['status']:<8} {len(i['clips'])}/{i['shots_expected']}  {i['title_zh']}")
    if not r["dry_run"]:
        print(f"[完成] {r['dest']}\\plan.json")
    return 0


def _cmd_handoff(a, ws: Path) -> int:
    from .handoff import handoff

    handoff(a.batch, ws, execute=a.execute, allow_partial=a.allow_partial, only=a.only)
    return 0


def main(argv: list[str] | None = None) -> int:
    _utf8()
    a = build_parser().parse_args(argv)
    cfg = load_config(Path(a.config) if a.config else None)
    ws = workspace_dir(a.workspace, cfg)
    try:
        if a.cmd == "niches":
            return _cmd_niches()
        if a.cmd == "gen":
            return _cmd_gen(a, ws, cfg)
        if a.cmd == "ingest":
            return _cmd_ingest(a, ws)
        if a.cmd == "handoff":
            return _cmd_handoff(a, ws)
        if a.cmd == "selftest":
            from .selftest import run
            return run()
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"[错误] {e}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
