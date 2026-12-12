"""Prompt 包的读写：Markdown（人读 + 可解析）+ JSON 旁路文件 + 内嵌数据的 Flow 辅助页。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .paths import PKG_DIR, prompts_dir

HELPER_TEMPLATE = PKG_DIR / "flow_batch_helper.html"
EMBED_MARK = "/*__EMBEDDED_PACK__*/null"
_FIELDS = ["title_en", "title_zh", "desc_en", "desc_zh", "tags_en", "tags_zh", "bgm", "niche", "source", "inspiration"]


# ----------------------------------------------------------------- 写出
def pack_to_markdown(pack: dict[str, Any]) -> str:
    L = [
        f"# Veo Prompt Pack: {pack['batch']}",
        "",
        f"- niche: {pack['niche']}",
        f"- seed: {pack['seed']}",
        f"- mode: {pack['mode']}",
        f"- aspect: {pack.get('aspect', '9:16')}",
        f"- created_at: {pack['created_at']}",
        f"- ideas: {len(pack['ideas'])}",
        "",
        "> 用法：在 Flow 中逐条粘贴 prompt（推荐用同目录的 *_helper.html 一键复制+进度记录）；",
        "> 下载后把文件改名为 `idea_XX_shot_N.mp4`（见每条 file），再执行 `python -m trackA ingest`。",
        "<!-- trackA-pack v1 -->",
        "",
    ]
    for idea in pack["ideas"]:
        L.append(f"## {idea['id']} · {idea['title_en']} / {idea['title_zh']}")
        L.append("")
        insp = idea.get("inspiration")
        for k in _FIELDS:
            v = idea.get(k)
            if k == "inspiration":
                v = json.dumps(insp, ensure_ascii=False) if insp else ""
            elif isinstance(v, list):
                v = ", ".join(v)
            L.append(f"- {k}: {v if v is not None else ''}")
        L.append("")
        for s in idea["shots"]:
            L.append(f"#### {idea['id']}_shot_{s['n']} · {s['role']}")
            L.append("")
            L.append("```text")
            L.append(s["prompt"])
            L.append("```")
            L.append("")
    return "\n".join(L)


def helper_html(pack: dict[str, Any]) -> str:
    """把 pack 数据内嵌进辅助页模板，得到“双击即用”的页面。"""
    tpl = HELPER_TEMPLATE.read_text(encoding="utf-8")
    data = json.dumps(pack, ensure_ascii=False).replace("</", "<\\/")
    return tpl.replace(EMBED_MARK, data)


def write_pack(pack: dict[str, Any], out_md: Path) -> dict[str, Path]:
    out_md = Path(out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    paths = {
        "md": out_md,
        "json": out_md.with_suffix(".json"),
        "html": out_md.with_name(out_md.stem + "_helper.html"),
    }
    paths["md"].write_text(pack_to_markdown(pack), encoding="utf-8")
    paths["json"].write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
    if HELPER_TEMPLATE.exists():
        paths["html"].write_text(helper_html(pack), encoding="utf-8")
    return paths


# ----------------------------------------------------------------- 读取
_IDEA_RE = re.compile(r"^## (idea_\d+) · (.*)$", re.M)
_SHOT_RE = re.compile(r"^#### (idea_\d+)_shot_(\d+) · (\S+)\s*\n+```text\n(.*?)\n```", re.M | re.S)


def parse_markdown(text: str) -> dict[str, Any]:
    """解析 pack_to_markdown 产出的 md（用户手改 prompt 后仍可 ingest）。"""
    head = {m.group(1): m.group(2).strip() for m in re.finditer(r"^- (\w+): (.*)$", text.split("## idea_")[0], re.M)}
    title = re.search(r"^# Veo Prompt Pack: (.+)$", text, re.M)
    pack: dict[str, Any] = {
        "version": 1, "batch": title.group(1).strip() if title else "batch",
        "niche": head.get("niche", ""), "seed": head.get("seed", ""), "mode": head.get("mode", ""),
        "aspect": head.get("aspect", "9:16"), "created_at": head.get("created_at", ""), "ideas": [],
    }
    parts = re.split(r"(?m)^(?=## idea_\d+ · )", text)
    for part in parts:
        m = _IDEA_RE.match(part)
        if not m:
            continue
        idea: dict[str, Any] = {"id": m.group(1), "shots": []}
        for fm in re.finditer(r"^- (\w+): (.*)$", part, re.M):
            k, v = fm.group(1), fm.group(2).strip()
            if k in ("tags_en", "tags_zh"):
                idea[k] = [t.strip() for t in v.split(",") if t.strip()]
            elif k == "inspiration":
                idea[k] = json.loads(v) if v else None
            elif k in _FIELDS:
                idea[k] = v
        for sm in _SHOT_RE.finditer(part):
            idea["shots"].append({"n": int(sm.group(2)), "role": sm.group(3),
                                  "file": f"{sm.group(1)}_shot_{int(sm.group(2))}.mp4", "prompt": sm.group(4).strip()})
        pack["ideas"].append(idea)
    return pack


def find_pack_file(batch: str, ws: Path) -> Path:
    """batch 可以是批次名，或直接是 .json/.md 路径。优先 json（信息最全）。"""
    p = Path(batch)
    if p.suffix in (".json", ".md") and p.exists():
        return p
    base = prompts_dir(ws) / batch
    for ext in (".json", ".md"):
        cand = Path(str(base) + ext)
        if cand.exists():
            return cand
    raise FileNotFoundError(f"找不到批次 {batch} 的 prompt 包（已查找 {base}.json / .md）")


def load_pack(batch: str, ws: Path) -> dict[str, Any]:
    f = find_pack_file(batch, ws)
    if f.suffix == ".json":
        return json.loads(f.read_text(encoding="utf-8"))
    return parse_markdown(f.read_text(encoding="utf-8"))
