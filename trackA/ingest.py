"""片段入库：把 Flow 下载的 mp4 匹配到 idea/shot，归档并生成 plan.json。"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from .pack import load_pack
from .paths import clips_dir

NAME_RE = re.compile(r"idea[_\-\s]?(\d+)[_\-\s]*(?:shot|s)[_\-\s]?(\d+)", re.I)
VIDEO_EXTS = (".mp4", ".mov", ".webm")


def safe_id(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", s).strip("_")


def job_id_for(batch: str, idea_id: str) -> str:
    return f"A_{safe_id(batch)}_{idea_id}"


def _scan(clips_src: Path, recursive: bool) -> list[Path]:
    it = clips_src.rglob("*") if recursive else clips_src.glob("*")
    return [p for p in it if p.is_file() and p.suffix.lower() in VIDEO_EXTS]


def _existing(dest_batch: Path, idea_id: str) -> dict[int, Path]:
    """目标目录里已入库的镜头（支持分多天陆续 ingest）。"""
    out: dict[int, Path] = {}
    d = dest_batch / idea_id
    if d.is_dir():
        for p in d.iterdir():
            m = re.fullmatch(rf"{idea_id}_shot_(\d+)\.\w+", p.name)
            if m:
                out[int(m.group(1))] = p
    return out


def ingest(batch: str, clips_src: Path, ws: Path, move: bool = False, fallback: bool = True,
           dry_run: bool = False, force: bool = False, recursive: bool = False) -> dict[str, Any]:
    pack = load_pack(batch, ws)
    bname = pack["batch"]
    clips_src = Path(clips_src)
    if not clips_src.is_dir():
        raise FileNotFoundError(f"下载目录不存在: {clips_src}")
    dest_batch = clips_dir(ws) / bname

    ideas = {i["id"]: i for i in pack["ideas"]}
    by_num = {int(re.search(r"\d+", k).group()): k for k in ideas}
    slots = [(i["id"], s["n"]) for i in pack["ideas"] for s in i["shots"]]
    have = {(iid, n) for iid in ideas for n in _existing(dest_batch, iid)}

    files = _scan(clips_src, recursive)
    assigned: dict[tuple[str, int], tuple[Path, str]] = {}
    duplicates: list[Path] = []
    unmatched: list[Path] = []

    # 1) 文件名约定匹配；同一槽位多个文件 -> 取修改时间最新的
    for f in sorted(files, key=lambda p: (p.stat().st_mtime, p.name)):
        m = NAME_RE.search(f.stem)
        key = None
        if m:
            iid = by_num.get(int(m.group(1)))
            if iid and int(m.group(2)) in {s["n"] for s in ideas[iid]["shots"]}:
                key = (iid, int(m.group(2)))
        if key is None:
            unmatched.append(f)
            continue
        if key in assigned:
            duplicates.append(assigned[key][0])  # 旧的被新的替代
        assigned[key] = (f, "name")

    # 2) 兜底：未命名文件按修改时间顺序依次填入空槽位
    skipped_existing = [k for k in assigned if k in have and not force]
    free = [s for s in slots if s not in assigned and s not in have]
    leftover: list[Path] = []
    if fallback:
        ordered = sorted(unmatched, key=lambda p: (p.stat().st_mtime, p.name))
        for f in ordered:
            if free:
                assigned[free.pop(0)] = (f, "mtime")
            else:
                leftover.append(f)
    else:
        leftover = list(unmatched)

    # 3) 归档
    old_plan = _read_plan(dest_batch)
    old_methods = {(i["idea_id"], c["shot"]): c.get("method", "") for i in old_plan.get("ideas", []) for c in i["clips"]}
    actions = []
    for (iid, n), (src, how) in sorted(assigned.items()):
        if (iid, n) in have and not force:
            continue
        dst = dest_batch / iid / f"{iid}_shot_{n}{src.suffix.lower()}"
        actions.append({"idea": iid, "shot": n, "src": str(src), "dst": str(dst), "method": how})
        old_methods[(iid, n)] = how
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():  # force 覆盖时清理旧扩展名
                dst.unlink()
            (shutil.move if move else shutil.copy2)(str(src), str(dst))

    # 4) 生成 plan（dry-run 时按“假设已归档”构造，便于预览，但不写盘）
    plan = _build_plan(pack, dest_batch, old_methods, planned={(a["idea"], a["shot"]): a["dst"] for a in actions} if dry_run else {})
    if not dry_run:
        dest_batch.mkdir(parents=True, exist_ok=True)
        _write_meta_hints(plan, dest_batch)
        (dest_batch / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    missing = [f"{iid}_shot_{n}" for iid, n in slots
               if (iid, n) not in have and (iid, n) not in assigned]
    return {
        "batch": bname, "dest": str(dest_batch), "plan": plan, "actions": actions,
        "skipped_existing": [f"{i}_shot_{n}" for i, n in skipped_existing],
        "duplicates": [str(p) for p in duplicates],
        "unmatched_extra": [str(p) for p in leftover],
        "missing": missing, "dry_run": dry_run,
    }


def _read_plan(dest_batch: Path) -> dict:
    p = dest_batch / "plan.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _build_plan(pack: dict, dest_batch: Path, methods: dict, planned: dict) -> dict[str, Any]:
    ideas_out = []
    for idea in pack["ideas"]:
        iid = idea["id"]
        exist = {n: str(p) for n, p in _existing(dest_batch, iid).items()}
        exist.update({n: d for (i2, n), d in planned.items() if i2 == iid})
        clips = []
        for s in sorted(idea["shots"], key=lambda x: x["n"]):
            if s["n"] in exist:
                rel = Path(exist[s["n"]]).name
                clips.append({"shot": s["n"], "role": s["role"], "file": f"{iid}/{rel}",
                              "method": methods.get((iid, s["n"]), "")})
        total = len(idea["shots"])
        status = "complete" if len(clips) == total else ("partial" if clips else "empty")
        ideas_out.append({
            "idea_id": iid, "job_id": job_id_for(pack["batch"], iid), "niche": idea.get("niche", pack.get("niche", "")),
            "title_en": idea.get("title_en", ""), "title_zh": idea.get("title_zh", ""),
            "desc_en": idea.get("desc_en", ""), "desc_zh": idea.get("desc_zh", ""),
            "tags_en": idea.get("tags_en", []), "tags_zh": idea.get("tags_zh", []),
            "bgm": idea.get("bgm", ""), "shots_expected": total, "status": status, "clips": clips,
        })
    return {
        "batch": pack["batch"], "niche": pack.get("niche", ""), "track": "A", "route": "ai_original",
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "clips_root": ".", "ideas": ideas_out,
    }


def _write_meta_hints(plan: dict, dest_batch: Path) -> None:
    """每个 idea 目录写一份与契约 meta.json 字段兼容的草稿，供 render/publish 参考（不替代 render 产出的 meta.json）。"""
    for i in plan["ideas"]:
        if not i["clips"]:
            continue
        hint = {
            "job_id": i["job_id"], "track": "A", "route": "ai_original",
            "title_en": i["title_en"], "title_zh": i["title_zh"], "desc_en": i["desc_en"], "desc_zh": i["desc_zh"],
            "tags_en": i["tags_en"], "tags_zh": i["tags_zh"], "ai_generated": True, "source_url": "",
            "bgm_style": i["bgm"],
        }
        d = dest_batch / i["idea_id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta_hint.json").write_text(json.dumps(hint, ensure_ascii=False, indent=2), encoding="utf-8")
