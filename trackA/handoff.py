"""交接：为每个 idea 生成 render concat 命令（render 不可用时仅 dry-run）。"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .paths import PROJECT_ROOT, clips_dir


def render_available() -> bool:
    """render 模块是否已具备可执行入口（由另一 agent 开发，只读检测）。"""
    r = PROJECT_ROOT / "render"
    return (r / "__main__.py").exists() or (r / "cli.py").exists()


def ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def build_argv(idea: dict, batch_dir: Path, python: str = "python") -> list[str]:
    files = [str((batch_dir / c["file"]).resolve()) for c in idea["clips"]]
    return [python, "-m", "render", "concat", "--clips", *files,
            "--job-id", idea["job_id"], "--track", "A", "--route", "ai_original",
            "--title-en", idea["title_en"], "--title-zh", idea["title_zh"]]


_SAFE = re.compile(r"[\w\-./:\\]+")


def argv_to_ps(argv: list[str]) -> str:
    """生成可直接粘贴到 PowerShell 的命令行：含空格/特殊字符的参数用单引号包裹。"""
    return " ".join(a if _SAFE.fullmatch(a) else ps_quote(a) for a in argv)


def handoff(batch: str, ws: Path, execute: bool = False, allow_partial: bool = False,
            only: list[str] | None = None, out=print) -> dict[str, Any]:
    batch_dir = clips_dir(ws) / batch
    plan_file = batch_dir / "plan.json"
    if not plan_file.exists():
        raise FileNotFoundError(f"找不到 {plan_file}，请先运行 python -m trackA ingest --batch {batch} --clips-dir ...")
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    avail = render_available()
    run_it = execute and avail
    if execute and not avail:
        out("[提示] render 模块尚不可用（render/__main__.py 不存在），降级为 dry-run 仅打印命令。")

    cmds, skipped, results = [], [], []
    for idea in plan["ideas"]:
        if only and idea["idea_id"] not in only:
            continue
        ok = idea["status"] == "complete" or (allow_partial and idea["status"] == "partial")
        if not ok:
            skipped.append({"idea": idea["idea_id"], "status": idea["status"]})
            out(f"[跳过] {idea['idea_id']} 状态={idea['status']}"
                f"（{len(idea['clips'])}/{idea['shots_expected']} 个镜头）；补齐后重新 ingest，或加 --allow-partial")
            continue
        argv = build_argv(idea, batch_dir, python=sys.executable if run_it else "python")
        cmds.append(argv)
        out(f"# {idea['idea_id']}  {idea['title_en']} / {idea['title_zh']}  BGM: {idea['bgm']}")
        out(argv_to_ps(argv))
        if run_it:
            rc = subprocess.call(argv, cwd=str(PROJECT_ROOT))
            results.append({"idea": idea["idea_id"], "returncode": rc})
            out(f"  -> 退出码 {rc}")

    script = batch_dir / "handoff_commands.ps1"
    script.write_text("# 由 trackA handoff 生成；在 media-factory 根目录执行\n" +
                      "\n".join(argv_to_ps(c) for c in cmds) + "\n", encoding="utf-8")
    out(f"\n共 {len(cmds)} 条命令，已写入 {script}" + ("" if run_it else "（dry-run，未执行）"))
    return {"commands": cmds, "skipped": skipped, "executed": run_it, "results": results, "script": str(script)}
