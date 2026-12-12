"""publish_log.jsonl：只追加的发布日志（每行一个 JSON）。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from publish.timeutil import now_utc

LOG_NAME = "publish_log.jsonl"

# status 取值
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"            # 例如 X 占位适配器（not_implemented）
RESOLVED = {STATUS_SUCCESS, STATUS_SKIPPED}


def log_path(published_dir: Path) -> Path:
    return Path(published_dir) / LOG_NAME


def make_record(
    *,
    job_id: str,
    platform: str,
    account: str,
    lang: str,
    status: str,
    publish_at: str | None = None,
    video_id: str | None = None,
    url: str | None = None,
    error: str | None = None,
    error_type: str | None = None,
    ai_generated: bool | None = None,
    ai_declaration: str | None = None,
    extra: dict[str, Any] | None = None,
    ts: datetime | None = None,
) -> dict[str, Any]:
    """统一记录结构。success 为布尔便于 jq/pandas 过滤。"""
    return {
        "ts": (ts or now_utc()).replace(microsecond=0).isoformat(),
        "job_id": job_id,
        "platform": platform,
        "account": account,
        "lang": lang,
        "status": status,
        "success": status == STATUS_SUCCESS,
        "publish_at": publish_at,
        "video_id": video_id,
        "url": url,
        "error": error,
        "error_type": error_type,
        "ai_generated": ai_generated,
        "ai_declaration": ai_declaration,
        "extra": extra or {},
    }


def append_record(published_dir: Path, record: dict[str, Any]) -> Path:
    """追加一行；目录不存在时自动创建。返回日志路径。"""
    path = log_path(published_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line + "\n")
        fh.flush()
    return path


def read_records(published_dir: Path) -> list[dict[str, Any]]:
    """读取全部记录；损坏的行跳过（不因一行坏数据让整个发布器崩溃）。"""
    path = log_path(published_dir)
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def resolved_keys(records: Iterable[dict], job_id: str) -> dict[tuple[str, str], dict]:
    """某个 job 已「解决」（success/skipped）的 (platform, account) -> 最近一条记录。

    用于重跑时跳过已成功的目标，避免重复发布。
    """
    out: dict[tuple[str, str], dict] = {}
    for rec in records:
        if rec.get("job_id") == job_id and rec.get("status") in RESOLVED:
            out[(str(rec.get("platform")), str(rec.get("account")))] = rec
    return out


def last_status(records: Iterable[dict], job_id: str) -> dict[tuple[str, str], dict]:
    """某个 job 每个 (platform, account) 的最近一条记录（不论成败）。"""
    out: dict[tuple[str, str], dict] = {}
    for rec in records:
        if rec.get("job_id") == job_id:
            out[(str(rec.get("platform")), str(rec.get("account")))] = rec
    return out
