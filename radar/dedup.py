"""去重与 seen.json（避免重复推荐）。"""
from __future__ import annotations

import json
from pathlib import Path

from .models import normalize_url, utcnow


def dedupe(cands: list[dict]) -> list[dict]:
    """按 id 与归一化 url 去重；保留分数更高者（同分保留先出现者），顺序按首次出现位置。"""
    kept: list[dict] = []
    by_key: dict[str, int] = {}
    for c in cands:
        keys = [f"id:{c['id']}"]
        nu = normalize_url(c.get("url", ""))
        if nu:
            keys.append(f"url:{nu}")
        idx = next((by_key[k] for k in keys if k in by_key), None)
        if idx is None:
            kept.append(c)
            idx = len(kept) - 1
        elif c.get("score", 0) > kept[idx].get("score", 0):
            kept[idx] = c
        for k in keys:
            by_key[k] = idx
    return kept


def load_seen(path: Path) -> dict:
    """seen.json 结构：{"version":1,"items":{id: {"url","title","first_seen"}}}。损坏时按空处理。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("items"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "items": {}}


def save_seen(path: Path, seen: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")


def is_seen(c: dict, seen: dict) -> bool:
    items = seen.get("items", {})
    if c["id"] in items:
        return True
    nu = normalize_url(c.get("url", ""))
    return bool(nu) and any(normalize_url(v.get("url", "")) == nu for v in items.values())


def filter_seen(cands: list[dict], seen: dict) -> list[dict]:
    return [c for c in cands if not is_seen(c, seen)]


def mark_seen(cands: list[dict], seen: dict) -> dict:
    now = utcnow().isoformat(timespec="seconds")
    for c in cands:
        seen["items"].setdefault(c["id"], {"url": c["url"], "title": c["title"], "first_seen": now})
    return seen
