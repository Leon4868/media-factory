"""读取雷达输出 candidates.json，提取轨道 A 灵感种子。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _is_inspiration(c: dict) -> bool:
    if c.get("route") == "track_a_inspiration":
        return True
    # 已勾选的 reddit/aivideo 灵感条目（契约里无 subreddit 字段，用 url/author/title 兜底判断）
    if c.get("selected") and c.get("source") == "reddit":
        blob = " ".join(str(c.get(k, "")) for k in ("url", "author", "subreddit", "id")).lower()
        return "aivideo" in blob
    return False


def load_seeds(path: Path, limit: int | None = None) -> list[dict[str, Any]]:
    """返回 [{id,title,text,url,source,score,selected}]，已勾选的优先，其次按 score 降序。"""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"找不到 candidates.json: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):  # 容错：{"items": [...]}
        data = data.get("items") or data.get("candidates") or []
    seeds = []
    for c in data:
        if not isinstance(c, dict) or not _is_inspiration(c):
            continue
        title = str(c.get("title", "")).strip()
        desc = " ".join(str(c.get(k, "")) for k in ("description", "desc", "selftext", "summary")).strip()
        seeds.append({
            "id": c.get("id", ""),
            "title": title,
            "text": f"{title} {desc}".strip(),
            "url": c.get("url", ""),
            "source": c.get("source", ""),
            "score": float(c.get("score") or 0),
            "selected": bool(c.get("selected")),
        })
    seeds.sort(key=lambda s: (not s["selected"], -s["score"]))
    return seeds[:limit] if limit else seeds
