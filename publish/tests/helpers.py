"""测试辅助：假 job 生成器、固定时间。全部使用 tmp_path，不访问外网。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import yaml

from publish.config import EXAMPLE_CONFIG

NOW = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)     # 固定「现在」，让时间校验可复现


def default_cfg() -> dict:
    """纯默认配置（忽略本机可能存在的 publish/config.yaml，保证测试可复现）。"""
    return yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))


def make_job(
    ready: Path,
    job_id: str,
    targets: list[dict] | None = None,
    *,
    ai: bool = True,
    cover: bool = True,
    **overrides,
) -> Path:
    """在 ready 下生成一个假的 job 目录（video.mp4 只是几个字节）。"""
    d = ready / job_id
    d.mkdir(parents=True)
    (d / "video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
    if cover:
        (d / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0fake")
    meta = {
        "job_id": job_id,
        "track": "A",
        "route": "ai_original",
        "video_path": "video.mp4",
        "cover_path": "cover.jpg" if cover else "",
        "title_en": f"Amazing thing {job_id}",
        "title_zh": f"神奇的东西 {job_id}",
        "desc_en": "English description",
        "desc_zh": "中文简介",
        "tags_en": ["ai", "satisfying", "#shorts"],
        "tags_zh": ["AI", "治愈", "奇观"],
        "ai_generated": ai,
        "source_url": "",
        "targets": targets
        if targets is not None
        else [
            {"platform": "youtube", "account": "main", "lang": "en", "publish_at": None},
            {"platform": "douyin", "account": "dy1", "lang": "zh", "publish_at": None},
        ],
    }
    meta.update(overrides)
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return d


def read_meta(job_dir: Path) -> dict:
    return json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
