"""离线自测：临时 workspace，生成批次 -> 假 mp4 -> ingest -> handoff dry-run。"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path


def run(verbose: bool = True) -> int:
    from .engine import generate_pack, load_niches
    from .handoff import handoff
    from .ingest import ingest
    from .pack import load_pack, write_pack
    from .paths import clips_dir, prompts_dir

    log = print if verbose else (lambda *a, **k: None)
    fails: list[str] = []

    def check(cond: bool, msg: str) -> None:
        log(("  [OK]   " if cond else "  [FAIL] ") + msg)
        if not cond:
            fails.append(msg)

    with tempfile.TemporaryDirectory(prefix="trackA_selftest_") as tmp:
        ws = Path(tmp) / "workspace"
        dl = Path(tmp) / "Downloads"
        dl.mkdir(parents=True)

        log("1) 生成批次（mix 全部方向, 4 个 idea, seed=7）")
        doc = load_niches()
        pack = generate_pack(doc, "mix", 4, 7, "selftest", shots=3)
        paths = write_pack(pack, prompts_dir(ws) / "selftest.md")
        check(all(p.exists() for p in paths.values()), "md/json/html 三个文件已写出")
        check(len(load_pack("selftest", ws)["ideas"]) == 4, "load_pack 读取 4 个 idea")

        log("2) 模拟 Flow 下载：idea_01 按命名约定；idea_02 用乱名文件，靠修改时间兜底；多一个无关文件")
        now = time.time()
        for n in (1, 2, 3):
            (dl / f"idea_01_shot_{n}.mp4").write_bytes(b"")
        for k, n in enumerate((1, 2, 3)):
            f = dl / f"Flow_{int(now)}_{k}.mp4"
            f.write_bytes(b"")
            os.utime(f, (now + k, now + k))
        (dl / "idea_03_shot_1.mp4").write_bytes(b"")  # idea_03 只有 1 个镜头 -> partial
        (dl / "readme.txt").write_text("ignore", encoding="utf-8")

        r = ingest("selftest", dl, ws)
        by = {i["idea_id"]: i for i in r["plan"]["ideas"]}
        check(by["idea_01"]["status"] == "complete", "idea_01 按文件名匹配，状态 complete")
        check(by["idea_02"]["status"] == "complete" and all(c["method"] == "mtime" for c in by["idea_02"]["clips"]),
              "idea_02 按修改时间兜底匹配")
        check(by["idea_03"]["status"] == "partial" and len(by["idea_03"]["clips"]) == 1, "idea_03 仅 1 个镜头 -> partial")
        check((clips_dir(ws) / "selftest" / "plan.json").exists(), "plan.json 已生成")
        plan = json.loads((clips_dir(ws) / "selftest" / "plan.json").read_text(encoding="utf-8"))
        check(plan["ideas"][0]["title_zh"] and plan["ideas"][0]["tags_en"] and plan["ideas"][0]["bgm"],
              "plan 含中英标题/标签/BGM")

        log("3) handoff dry-run")
        out_lines: list[str] = []
        h = handoff("selftest", ws, execute=False, out=out_lines.append)
        check(len(h["commands"]) >= 2, f"生成了 {len(h['commands'])} 条 render concat 命令")
        check(all(c[:4] == ["python", "-m", "render", "concat"] and "--track" in c for c in h["commands"]),
              "命令格式符合 render 约定")
        check(not h["executed"], "dry-run 未执行任何命令")
        for line in out_lines[:4]:
            log("     " + line)

    log("\n自测" + ("全部通过" if not fails else f"失败 {len(fails)} 项"))
    return 0 if not fails else 1
