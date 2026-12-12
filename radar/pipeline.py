"""主流程：拉取 -> 过滤 -> 打分 -> 去重 -> 去 seen -> 截断 limit -> 写出。"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from . import dedup
from .models import SOURCES, utcnow
from .scoring import apply_scores, passes_filters

log = logging.getLogger("radar.pipeline")


def inbox_dir(workspace: Path) -> Path:
    return Path(workspace) / "01_inbox"


def collect(cfg: dict, sources: list[str], workspace: Path, offline: bool, http=None,
            now: datetime | None = None) -> tuple[list[dict], dict]:
    """逐个来源拉取，返回 (原始候选, 各来源报告)。单个来源失败不影响其他来源。"""
    from .sources import bilibili, manual, reddit, youtube
    now = now or utcnow()
    report: dict[str, dict] = {}
    cands: list[dict] = []
    if http is None and not offline:
        from .net import Http
        http = Http.from_config(cfg)

    def run(name: str, fn_online, fn_offline):
        if not (cfg.get(name) or {}).get("enabled", True):
            report[name] = {"status": "disabled", "count": 0}
            return
        try:
            items = fn_offline() if offline else fn_online()
            report[name] = {"status": "ok", "count": len(items)}
            cands.extend(items)
        except Exception as e:
            report[name] = {"status": "error", "count": 0, "error": str(e)}
            log.error("来源 %s 失败：%s", name, e)
        if warns.get(name):
            report[name]["warnings"] = list(dict.fromkeys(warns[name]))

    inbox = inbox_dir(workspace) / "inbox.txt"
    warns: dict[str, list[str]] = {"bilibili": [], "youtube": []}
    table = {
        "reddit": (lambda: reddit.fetch(cfg, http, now), lambda: reddit.fetch_offline(cfg, now)),
        "youtube": (lambda: youtube.fetch(cfg, http, now, warnings=warns["youtube"]),
                    lambda: youtube.fetch_offline(cfg, now)),
        "bilibili": (lambda: bilibili.fetch(cfg, http, now, warnings=warns["bilibili"]),
                     lambda: bilibili.fetch_offline(cfg, now)),
        "manual": (lambda: manual.fetch(cfg, inbox, now), lambda: manual.fetch_offline(cfg, now)),
    }
    for name in sources:
        if name not in table:
            report[name] = {"status": "error", "count": 0, "error": f"未知来源，可选：{', '.join(SOURCES)}"}
            continue
        run(name, *table[name])
    return cands, report


def process(cands: list[dict], cfg: dict, now: datetime, seen: dict | None, limit: int) -> list[dict]:
    """过滤 + 打分 + 去重 + (可选)去 seen + (可选)同作者上限 + 排序截断。manual 来源不受限制。"""
    # 手动来源是用户明确指定的，不受时长/时效硬过滤约束
    cands = [c for c in cands if c["source"] == "manual" or passes_filters(c, cfg, now)]
    apply_scores(cands, cfg, now)
    cands = dedup.dedupe(cands)
    manual = [c for c in cands if c["source"] == "manual"]
    auto = [c for c in cands if c["source"] != "manual"]
    if seen is not None:
        auto = dedup.filter_seen(auto, seen)
    auto.sort(key=lambda c: (c["score"], (c.get("metrics") or {}).get("views", 0)), reverse=True)
    per_author = int((cfg.get("run") or {}).get("per_author_limit", 0) or 0)
    if per_author > 0:
        counts: dict[tuple[str, str], int] = {}
        capped: list[dict] = []
        for c in auto:
            author = (c.get("author") or "").strip().lower()
            if not author:
                capped.append(c)
                continue
            key = (c.get("source", ""), author)
            if counts.get(key, 0) < per_author:
                counts[key] = counts.get(key, 0) + 1
                capped.append(c)
        auto = capped
    if limit and limit > 0:
        auto = auto[:limit]
    manual.sort(key=lambda c: c["score"], reverse=True)
    out = manual + auto
    out.sort(key=lambda c: (c["source"] != "manual", -c["score"], -((c.get("metrics") or {}).get("views", 0))))
    return out


def write_candidates(path: Path, cands: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cands, ensure_ascii=False, indent=2), encoding="utf-8")


def read_candidates(path: Path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"candidates.json 应为数组：{path}")
    return data
