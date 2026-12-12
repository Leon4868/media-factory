"""异步白名单 CLI 任务调度器、日志环缓冲与 Publish 强制二次确认守卫。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import secrets
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from console.config import ConsoleConfig
from console.validators import (
    CANDIDATE_SOURCES,
    META_PLATFORMS,
    META_ROUTES,
    META_TRACKS,
    PathSecurityError,
    ValidationError,
    safe_resolve_under,
    strip_ansi,
    validate_safe_id,
)

CONFIRM_PHRASE = "确认真实发布"
CONFIRM_TTL_SEC = 120.0
MAX_LOG_RING_LINES = 5000
DEFAULT_MAX_WORKERS = 2

_TRACKA_LLM_MODES = frozenset({"off", "auto", "gemini"})
_RENDER_COPYWRITERS = frozenset({"auto", "rule", "gemini"})


class TaskConflictError(Exception):
    """任务调度冲突异常（例如同时触发多个 publish.run），映射 HTTP 409。"""


class TaskNotFoundError(Exception):
    """任务 ID 不存在异常，映射 HTTP 404。"""


class PublishConfirmError(Exception):
    """Publish 真实发布二次确认失败异常，映射 HTTP 403。"""

    def __init__(self, message: str, code: str = "CONFIRM_REQUIRED") -> None:
        super().__init__(message)
        self.code = code


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _require_dict(val: Any, label: str = "params") -> dict[str, Any]:
    if val is None:
        return {}
    if not isinstance(val, dict):
        raise ValidationError(f"{label} 必须为 JSON 对象 (dict)")
    return val


def _require_bool(val: Any, name: str, default: bool = False) -> bool:
    if val is None:
        return default
    if not isinstance(val, bool):
        raise ValidationError(f"{name} 必须为布尔值 true 或 false")
    return val


def _require_int_range(
    val: Any,
    name: str,
    min_val: int,
    max_val: int,
    *,
    required: bool = False,
) -> int | None:
    if val is None:
        if required:
            raise ValidationError(f"缺少必填整数参数: {name}")
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValidationError(f"{name} 必须为整数（不能为布尔值）")
    if val < min_val or val > max_val:
        raise ValidationError(f"{name} 超出允许范围 ({min_val}..{max_val}): {val}")
    return val


def _require_float_range(
    val: Any,
    name: str,
    min_val: float,
    max_val: float,
) -> float | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValidationError(f"{name} 必须为有限数值（不能为布尔值）")
    fval = float(val)
    if fval < min_val or fval > max_val:
        raise ValidationError(f"{name} 超出允许范围 ({min_val}..{max_val}): {fval}")
    return fval


def _require_safe_flag_text(val: Any, name: str, *, required: bool = False) -> str | None:
    """校验自由文本参数：禁止空字符/控制字符与前导 '-'，防选项注入。"""
    if val is None:
        if required:
            raise ValidationError(f"缺少必填参数: {name}")
        return None
    if not isinstance(val, str):
        raise ValidationError(f"{name} 必须为字符串")
    if not val.strip():
        if required:
            raise ValidationError(f"{name} 不能为空")
        return None
    if "\x00" in val or any(ord(ch) < 32 for ch in val):
        raise ValidationError(f"{name} 包含非法控制字符")
    if val.lstrip().startswith("-"):
        raise ValidationError(f"{name} 不能以 '-' 开头")
    return val


def _require_str_list_subset(
    val: Any,
    name: str,
    allowed: frozenset[str],
) -> list[str] | None:
    if val is None:
        return None
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise ValidationError(f"{name} 必须为字符串数组或 null")
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in val:
        item = raw.strip()
        if not item:
            continue
        if item not in allowed:
            raise ValidationError(f"{name} 包含非法值 {item!r}，可选: {sorted(allowed)}")
        if item not in seen:
            seen.add(item)
            cleaned.append(item)
    return cleaned or None


def normalize_publish_filters(params: dict[str, Any] | None) -> dict[str, Any]:
    """统一规范化 publish 筛选参数，确保 token 生成与校验哈希完全一致。"""
    raw = _require_dict(params, "params")

    platforms = _require_str_list_subset(raw.get("platform"), "platform", META_PLATFORMS)

    raw_jobs = raw.get("job")
    jobs: list[str] | None = None
    if raw_jobs is not None:
        if not isinstance(raw_jobs, list):
            raise ValidationError("job 必须为字符串数组或 null")
        cleaned_jobs: list[str] = []
        seen_jobs: set[str] = set()
        for item in raw_jobs:
            if not isinstance(item, str):
                raise ValidationError("job 数组元素必须为字符串")
            stripped = item.strip()
            if not stripped:
                continue
            safe_jid = validate_safe_id(stripped, "job")
            if safe_jid not in seen_jobs:
                seen_jobs.add(safe_jid)
                cleaned_jobs.append(safe_jid)
        jobs = cleaned_jobs or None

    limit = _require_int_range(raw.get("limit"), "limit", 1, 100)
    no_move = _require_bool(raw.get("no_move"), "no_move", default=False)
    force = _require_bool(raw.get("force"), "force", default=False)

    return {
        "platform": sorted(platforms) if platforms else None,
        "job": sorted(jobs) if jobs else None,
        "limit": limit,
        "no_move": no_move,
        "force": force,
    }


def compute_publish_params_hash(canonical_filters: dict[str, Any]) -> str:
    """计算规范化 publish 参数的 SHA-256 摘要，防止确认后参数被篡改。"""
    payload = json.dumps(
        {
            "platform": canonical_filters.get("platform"),
            "job": canonical_filters.get("job"),
            "limit": canonical_filters.get("limit"),
            "no_move": bool(canonical_filters.get("no_move", False)),
            "force": bool(canonical_filters.get("force", False)),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class _PublishConfirmEntry:
    token: str
    params_hash: str
    created_mono: float
    expires_mono: float
    consumed: bool = False


@dataclass
class TaskRecord:
    """单个异步 CLI 任务记录与有界日志缓冲。"""

    task_id: str
    action: str
    title_zh: str
    command_preview: str
    cli_args: list[str]
    params: dict[str, Any]
    log_path: Path
    status: str = "queued"
    exit_code: int | None = None
    created_at: str = field(default_factory=_utc_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    duration_sec: float | None = None
    error_message: str | None = None
    log_count: int = 0
    _started_mono: float | None = field(default=None, repr=False)
    _ring: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_LOG_RING_LINES), repr=False)
    _process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    _worker_task: asyncio.Task[None] | None = field(default=None, repr=False)
    _cancel_requested: bool = field(default=False, repr=False)

    def append_line(self, line: str) -> None:
        self._ring.append(line)
        self.log_count += 1

    def read_lines_after(self, after_line: int) -> tuple[list[str], int]:
        if after_line < 0:
            after_line = 0
        total = self.log_count
        if after_line >= total:
            return ([], total)

        ring_len = len(self._ring)
        ring_start = total - ring_len
        if after_line >= ring_start:
            offset = after_line - ring_start
            lines = list(self._ring)[offset:]
            return (lines, total)

        # 请求起始行早于内存环缓冲窗口时，从落盘日志文件读取完整区间
        if self.log_path.is_file():
            try:
                disk_lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                sliced = disk_lines[after_line:]
                return (sliced, max(total, len(disk_lines)))
            except OSError:
                pass
        return (list(self._ring), total)

    def to_summary_dict(self, tail_count: int = 20) -> dict[str, Any]:
        tail = list(self._ring)[-tail_count:] if tail_count > 0 else []
        return {
            "task_id": self.task_id,
            "action": self.action,
            "title_zh": self.title_zh,
            "command_preview": self.command_preview,
            "status": self.status,
            "exit_code": self.exit_code,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_sec": self.duration_sec,
            "error_message": self.error_message,
            "log_count": self.log_count,
            "tail_lines": tail,
        }


def _format_cmd_preview(cli_args: list[str]) -> str:
    parts = ["python"]
    for arg in cli_args:
        if any(ch.isspace() for ch in arg):
            parts.append(f'"{arg}"')
        else:
            parts.append(arg)
    return " ".join(parts)


class TaskRunner:
    """异步白名单 CLI 任务调度器。"""

    def __init__(self, cfg: ConsoleConfig, max_workers: int = DEFAULT_MAX_WORKERS) -> None:
        self.cfg = cfg
        self.max_workers = max(1, int(max_workers))
        self._semaphore = asyncio.Semaphore(self.max_workers)
        self._tasks: dict[str, TaskRecord] = {}
        self._task_order: list[str] = []
        self._state_lock = asyncio.Lock()
        self._confirm_lock = asyncio.Lock()
        self._confirm_tokens: dict[str, _PublishConfirmEntry] = {}

    def _build_cli_spec(self, action: str, params: dict[str, Any]) -> tuple[str, list[str], dict[str, Any]]:
        """严格校验白名单动作与参数，返回 (中文标题, cli_args, 脱敏后的参数摘要)。"""
        ws = str(self.cfg.workspace_dir)

        if action == "radar.run":
            args = ["-m", "radar", "--workspace", ws, "run"]
            sources = _require_str_list_subset(params.get("sources"), "sources", CANDIDATE_SOURCES)
            limit = _require_int_range(params.get("limit"), "limit", 1, 200)
            dry_run = _require_bool(params.get("dry_run"), "dry_run", default=False)
            include_seen = _require_bool(params.get("include_seen"), "include_seen", default=False)
            no_seen_update = _require_bool(params.get("no_seen_update"), "no_seen_update", default=False)
            if sources:
                args.extend(["--sources", ",".join(sources)])
            if limit is not None:
                args.extend(["--limit", str(limit)])
            if dry_run:
                args.append("--offline-sample")
            if include_seen:
                args.append("--include-seen")
            if no_seen_update:
                args.append("--no-seen-update")
            title = "爆款雷达：离线样例拉取" if dry_run else "爆款雷达：拉取候选数据源"
            return title, args, {
                "sources": sources,
                "limit": limit,
                "dry_run": dry_run,
                "include_seen": include_seen,
                "no_seen_update": no_seen_update,
            }

        if action == "radar.render":
            return (
                "爆款雷达：重绘 radar.html",
                ["-m", "radar", "--workspace", ws, "render"],
                {},
            )

        if action == "trackA.gen":
            niche = _require_safe_flag_text(params.get("niche", "mix"), "niche", required=True)
            assert niche is not None
            count = _require_int_range(params.get("count"), "count", 1, 100)
            shots_raw = params.get("shots")
            shots: int | None = None
            if shots_raw is not None:
                shots = _require_int_range(shots_raw, "shots", 3, 5)
            seed = _require_int_range(params.get("seed"), "seed", 0, 2**31 - 1)
            batch_raw = params.get("batch")
            batch: str | None = None
            if batch_raw is not None and str(batch_raw).strip() != "":
                batch = validate_safe_id(batch_raw, "batch")
            from_candidates = _require_bool(params.get("from_candidates"), "from_candidates", default=False)
            llm_raw = params.get("llm")
            llm: str | None = None
            if llm_raw is not None:
                if not isinstance(llm_raw, str) or llm_raw not in _TRACKA_LLM_MODES:
                    raise ValidationError(f"llm 非法，可选: {sorted(_TRACKA_LLM_MODES)}")
                llm = llm_raw

            args = ["-m", "trackA", "--workspace", ws, "gen", f"--niche={niche}"]
            if count is not None:
                args.extend(["--count", str(count)])
            if shots is not None:
                args.extend(["--shots", str(shots)])
            if seed is not None:
                args.extend(["--seed", str(seed)])
            if batch is not None:
                out_path = self.cfg.workspace_dir / "01_inbox" / "veo_prompts" / f"{batch}.md"
                args.extend(["--out", str(out_path)])
            if from_candidates:
                args.append("--from-candidates")
            if llm is not None:
                args.extend(["--llm", llm])
            return (
                f"轨道 A：生成分镜 Prompt 包 ({niche})",
                args,
                {
                    "niche": niche,
                    "count": count,
                    "shots": shots,
                    "seed": seed,
                    "batch": batch,
                    "from_candidates": from_candidates,
                    "llm": llm,
                },
            )

        if action == "trackA.ingest":
            batch = validate_safe_id(params.get("batch"), "batch")
            raw_clips_dir = params.get("clips_dir")
            if not isinstance(raw_clips_dir, str) or not raw_clips_dir.strip():
                raise ValidationError("clips_dir 必须为非空字符串")
            if "\x00" in raw_clips_dir or any(ord(ch) < 32 for ch in raw_clips_dir):
                raise ValidationError("clips_dir 包含非法控制字符")
            if raw_clips_dir.lstrip().startswith("-"):
                raise ValidationError("clips_dir 不能以 '-' 开头")
            if any(part == ".." for part in raw_clips_dir.replace("\\", "/").split("/")):
                raise ValidationError("clips_dir 禁止包含 '..' 路径段")

            probe_dir = Path(raw_clips_dir)
            resolved_clips_dir = (
                probe_dir.resolve() if probe_dir.is_absolute() else (self.cfg.repo_root / probe_dir).resolve()
            )
            if not resolved_clips_dir.is_dir():
                raise ValidationError(f"clips_dir 目录不存在: {resolved_clips_dir}")

            dry_run = _require_bool(params.get("dry_run"), "dry_run", default=False)
            no_fallback = _require_bool(params.get("no_fallback"), "no_fallback", default=False)
            force = _require_bool(params.get("force"), "force", default=False)

            args = [
                "-m",
                "trackA",
                "--workspace",
                ws,
                "ingest",
                "--batch",
                batch,
                f"--clips-dir={resolved_clips_dir}",
            ]
            if dry_run:
                args.append("--dry-run")
            if no_fallback:
                args.append("--no-fallback")
            if force:
                args.append("--force")
            return (
                f"轨道 A：素材入库 ({batch})" + (" [预览]" if dry_run else ""),
                args,
                {
                    "batch": batch,
                    "clips_dir": str(resolved_clips_dir),
                    "dry_run": dry_run,
                    "no_fallback": no_fallback,
                    "force": force,
                },
            )

        if action == "trackA.handoff":
            batch = validate_safe_id(params.get("batch"), "batch")
            execute = _require_bool(params.get("execute"), "execute", default=False)
            allow_partial = _require_bool(params.get("allow_partial"), "allow_partial", default=False)
            only_raw = params.get("only")
            only_list: list[str] | None = None
            if only_raw is not None:
                if not isinstance(only_raw, list):
                    raise ValidationError("only 必须为字符串数组或 null")
                only_list = [validate_safe_id(x, "only") for x in only_raw if not (isinstance(x, str) and not x.strip())]

            args = ["-m", "trackA", "--workspace", ws, "handoff", "--batch", batch]
            if execute:
                args.append("--execute")
            if allow_partial:
                args.append("--allow-partial")
            if only_list:
                args.append("--only")
                args.extend(only_list)
            return (
                f"轨道 A：成片交接 ({batch})" + (" [执行]" if execute else " [预览]"),
                args,
                {"batch": batch, "execute": execute, "allow_partial": allow_partial, "only": only_list},
            )

        if action == "trackA.selftest":
            return ("轨道 A：离线自测", ["-m", "trackA", "selftest"], {})

        if action == "novel.outline":
            series = validate_safe_id(params.get("series"), "series")
            episodes = _require_int_range(params.get("episodes"), "episodes", 1, 50)
            offline = _require_bool(params.get("offline"), "offline", default=False)
            args = ["-m", "novel", "--workspace", ws, "outline", "--series", series]
            if episodes is not None:
                args.extend(["--episodes", str(episodes)])
            if offline:
                args.append("--offline")
            return (
                f"小说工厂：生成大纲 ({series})",
                args,
                {"series": series, "episodes": episodes, "offline": offline},
            )

        if action == "novel.write":
            series = validate_safe_id(params.get("series"), "series")
            ep = _require_int_range(params.get("ep"), "ep", 1, 100, required=True)
            offline = _require_bool(params.get("offline"), "offline", default=False)
            args = ["-m", "novel", "--workspace", ws, "write", "--series", series, "--ep", str(ep)]
            if offline:
                args.append("--offline")
            return (
                f"小说工厂：撰写第 {ep} 集正文 ({series})",
                args,
                {"series": series, "ep": ep, "offline": offline},
            )

        if action == "novel.storyboard":
            series = validate_safe_id(params.get("series"), "series")
            ep = _require_int_range(params.get("ep"), "ep", 1, 100, required=True)
            shots = _require_int_range(params.get("shots"), "shots", 1, 20)
            offline = _require_bool(params.get("offline"), "offline", default=False)
            args = ["-m", "novel", "--workspace", ws, "storyboard", "--series", series, "--ep", str(ep)]
            if shots is not None:
                args.extend(["--shots", str(shots)])
            if offline:
                args.append("--offline")
            return (
                f"小说工厂：拆解第 {ep} 集分镜 ({series})",
                args,
                {"series": series, "ep": ep, "shots": shots, "offline": offline},
            )

        if action == "novel.assemble":
            series = validate_safe_id(params.get("series"), "series")
            ep = _require_int_range(params.get("ep"), "ep", 1, 100, required=True)
            xfade = _require_float_range(params.get("xfade"), "xfade", 0.0, 2.0)
            no_tts = _require_bool(params.get("no_tts"), "no_tts", default=False)
            args = ["-m", "novel", "--workspace", ws, "assemble", "--series", series, "--ep", str(ep)]
            if xfade is not None:
                args.extend(["--xfade", str(xfade)])
            if no_tts:
                args.append("--no-tts")
            return (
                f"小说工厂：合成第 {ep} 集漫剧 ({series})",
                args,
                {"series": series, "ep": ep, "xfade": xfade, "no_tts": no_tts},
            )

        if action == "novel.selftest":
            return ("小说工厂：离线自测", ["-m", "novel", "selftest"], {})

        if action == "render.from_candidates":
            limit = _require_int_range(params.get("limit"), "limit", 1, 50)
            force = _require_bool(params.get("force"), "force", default=False)
            tts = _require_bool(params.get("tts"), "tts", default=False)
            cw_raw = params.get("copywriter")
            copywriter: str | None = None
            if cw_raw is not None:
                if not isinstance(cw_raw, str) or cw_raw not in _RENDER_COPYWRITERS:
                    raise ValidationError(f"copywriter 非法，可选: {sorted(_RENDER_COPYWRITERS)}")
                copywriter = cw_raw
            account_raw = params.get("account")
            account = validate_safe_id(account_raw, "account") if account_raw not in (None, "") else None

            args = ["-m", "render", "from-candidates", "--workspace", ws]
            if limit is not None:
                args.extend(["--limit", str(limit)])
            if force:
                args.append("--force")
            if tts:
                args.append("--tts")
            if copywriter is not None:
                args.extend(["--copywriter", copywriter])
            if account is not None:
                args.extend(["--account", account])
            return (
                "成片渲染：从 candidates 批量渲染",
                args,
                {"limit": limit, "force": force, "tts": tts, "copywriter": copywriter, "account": account},
            )

        if action == "render.concat":
            raw_clips = params.get("clips")
            if not isinstance(raw_clips, list) or not raw_clips:
                raise ValidationError("clips 必须为非空路径数组")
            abs_clips: list[str] = []
            for idx, item in enumerate(raw_clips):
                if not isinstance(item, str) or not item.strip():
                    raise ValidationError(f"clips[{idx}] 必须为非空字符串")
                resolved = safe_resolve_under(self.cfg.workspace_dir, item)
                if not resolved.exists():
                    raise ValidationError(f"clips[{idx}] 指向的文件或目录不存在: {item}")
                abs_clips.append(str(resolved))

            job_id_raw = params.get("job_id")
            job_id: str | None = None
            if job_id_raw is not None:
                job_id = validate_safe_id(job_id_raw, "job_id")

            track_raw = params.get("track")
            track: str | None = None
            if track_raw is not None:
                if track_raw not in META_TRACKS:
                    raise ValidationError(f"track 非法，可选: {sorted(META_TRACKS)}")
                track = track_raw

            route_raw = params.get("route")
            route: str | None = None
            if route_raw is not None:
                if route_raw not in META_ROUTES:
                    raise ValidationError(f"route 非法，可选: {sorted(META_ROUTES)}")
                route = route_raw

            xfade = _require_float_range(params.get("xfade"), "xfade", 0.0, 2.0)
            hook = _require_safe_flag_text(params.get("hook"), "hook", required=False)
            account_raw = params.get("account")
            account = validate_safe_id(account_raw, "account") if account_raw not in (None, "") else None

            args = ["-m", "render", "concat", "--workspace", ws, "--clips", *abs_clips]
            if job_id is not None:
                args.extend(["--job-id", job_id])
            if track is not None:
                args.extend(["--track", track])
            if route is not None:
                args.extend(["--route", route])
            if xfade is not None:
                args.extend(["--xfade", str(xfade)])
            if hook is not None:
                args.append(f"--hook={hook}")
            if account is not None:
                args.extend(["--account", account])
            return (
                f"成片渲染：拼接合成 ({job_id or 'trackA_concat'})",
                args,
                {
                    "clips": abs_clips,
                    "job_id": job_id,
                    "track": track,
                    "route": route,
                    "xfade": xfade,
                    "hook": hook,
                    "account": account,
                },
            )

        if action == "render.selftest":
            return ("成片渲染：离线自测", ["-m", "render", "selftest"], {})

        if action == "publish.doctor":
            return ("发布器：环境体检 (doctor)", ["-m", "publish", "doctor"], {})

        if action == "publish.plan":
            start = _require_safe_flag_text(params.get("start"), "start", required=True)
            assert start is not None
            per_day = _require_int_range(params.get("per_day"), "per_day", 1, 20)
            jitter_min = _require_int_range(params.get("jitter_min"), "jitter_min", 0, 120)
            platforms = _require_str_list_subset(params.get("platform"), "platform", META_PLATFORMS)
            overwrite = _require_bool(params.get("overwrite"), "overwrite", default=False)
            dry_run = _require_bool(params.get("dry_run"), "dry_run", default=True)

            args = [
                "-m",
                "publish",
                "plan",
                "--ready",
                str(self.cfg.ready_dir),
                "--published",
                str(self.cfg.published_dir),
                f"--start={start}",
            ]
            if per_day is not None:
                args.extend(["--per-day", str(per_day)])
            if jitter_min is not None:
                args.extend(["--jitter-min", str(jitter_min)])
            if platforms:
                args.extend(["--platform", ",".join(platforms)])
            if overwrite:
                args.append("--overwrite")
            if dry_run:
                args.append("--dry-run")
            return (
                "发布排期：" + ("干跑预览" if dry_run else "写入排期时间"),
                args,
                {
                    "start": start,
                    "per_day": per_day,
                    "jitter_min": jitter_min,
                    "platform": platforms,
                    "overwrite": overwrite,
                    "dry_run": dry_run,
                },
            )

        if action == "publish.run":
            # 严格布尔校验：仅 None 默认 True；非 bool（如 "false" / 0）直接返回 422
            raw_dry_run = params.get("dry_run")
            if raw_dry_run is None:
                dry_run = True
            elif not isinstance(raw_dry_run, bool):
                raise ValidationError("dry_run 必须为布尔值 true 或 false")
            else:
                dry_run = raw_dry_run

            canonical = normalize_publish_filters(params)
            args = [
                "-m",
                "publish",
                "run",
                "--ready",
                str(self.cfg.ready_dir),
                "--published",
                str(self.cfg.published_dir),
            ]
            if dry_run:
                args.append("--dry-run")
            if canonical["platform"]:
                args.extend(["--platform", ",".join(canonical["platform"])])
            if canonical["job"]:
                args.extend(["--job", ",".join(canonical["job"])])
            if canonical["limit"] is not None:
                args.extend(["--limit", str(canonical["limit"])])
            if canonical["no_move"]:
                args.append("--no-move")
            if canonical["force"]:
                args.append("--force")

            return (
                "多平台发布：干跑预览 (dry-run)" if dry_run else "多平台发布：真实外发执行",
                args,
                {**canonical, "dry_run": dry_run},
            )

        raise ValidationError(f"不在白名单内的任务动作: {action!r}")

    # ------------------------------------------------------------------
    # Publish 强制二次确认令牌管理（SPEC 6.3）
    # ------------------------------------------------------------------
    def _prune_expired_tokens_unlocked(self, now_mono: float) -> None:
        expired = [k for k, v in self._confirm_tokens.items() if v.consumed or v.expires_mono <= now_mono]
        for k in expired:
            self._confirm_tokens.pop(k, None)

    async def create_publish_confirm_token(
        self,
        filters: dict[str, Any],
        summary: dict[str, Any],
    ) -> dict[str, Any]:
        """生成一次性高熵 confirm_token（TTL 120s），绑定规范化参数哈希。"""
        canonical = normalize_publish_filters(filters)
        params_hash = compute_publish_params_hash(canonical)
        token = f"pub_{secrets.token_urlsafe(24)}"
        now_mono = time.monotonic()

        async with self._confirm_lock:
            self._prune_expired_tokens_unlocked(now_mono)
            self._confirm_tokens[token] = _PublishConfirmEntry(
                token=token,
                params_hash=params_hash,
                created_mono=now_mono,
                expires_mono=now_mono + CONFIRM_TTL_SEC,
                consumed=False,
            )

        return {
            "confirm_token": token,
            "expires_in_sec": int(CONFIRM_TTL_SEC),
            "required_phrase": CONFIRM_PHRASE,
            "summary": summary,
        }

    async def verify_and_consume_publish_token(self, params: dict[str, Any]) -> None:
        """在异步锁下校验一次性令牌、确认短语与参数哈希，并立即原子消费。"""
        raw = _require_dict(params, "params")
        token = raw.get("confirm_token")
        phrase = raw.get("confirm_phrase")

        if not isinstance(token, str) or not token.strip():
            raise PublishConfirmError("真实发布未通过后端二次确认校验：缺少 confirm_token")
        if not isinstance(phrase, str) or phrase.strip() != CONFIRM_PHRASE:
            raise PublishConfirmError(f"真实发布未通过后端二次确认校验：confirm_phrase 必须为 '{CONFIRM_PHRASE}'")

        canonical = normalize_publish_filters(raw)
        expected_hash = compute_publish_params_hash(canonical)
        now_mono = time.monotonic()

        async with self._confirm_lock:
            self._prune_expired_tokens_unlocked(now_mono)
            entry = self._confirm_tokens.get(token)
            if entry is None:
                raise PublishConfirmError("真实发布未通过后端二次确认校验：confirm_token 不存在、已过期或已使用")
            if entry.consumed:
                self._confirm_tokens.pop(token, None)
                raise PublishConfirmError("真实发布未通过后端二次确认校验：confirm_token 已被消费，请重新申请")
            if entry.expires_mono <= now_mono:
                self._confirm_tokens.pop(token, None)
                raise PublishConfirmError("真实发布未通过后端二次确认校验：confirm_token 已超时失效，请重新申请")
            if not secrets.compare_digest(entry.params_hash, expected_hash):
                raise PublishConfirmError("真实发布未通过后端二次确认校验：发布参数与确认挑战时不一致")

            # 校验通过后立即原子消费销毁，彻底防止重放
            entry.consumed = True
            self._confirm_tokens.pop(token, None)

    # ------------------------------------------------------------------
    # 任务提交、调度、日志与取消
    # ------------------------------------------------------------------
    async def submit_task(self, action: Any, params: Any = None) -> TaskRecord:
        if not isinstance(action, str) or not action.strip():
            raise ValidationError("action 必须为非空字符串")
        action_name = action.strip()
        params_dict = _require_dict(params, "params")

        title_zh, cli_args, sanitized_params = self._build_cli_spec(action_name, params_dict)

        async with self._state_lock:
            if action_name == "publish.run":
                has_active_publish = any(
                    rec.action == "publish.run" and rec.status in ("queued", "running")
                    for rec in self._tasks.values()
                )
                if has_active_publish:
                    raise TaskConflictError("当前已有 publish.run 任务正在排队或执行中，请等待完成或先取消")

            if action_name == "publish.run" and sanitized_params.get("dry_run") is False:
                await self.verify_and_consume_publish_token(params_dict)

            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            task_id = f"t_{stamp}_{secrets.token_hex(2)}"
            while task_id in self._tasks:
                task_id = f"t_{stamp}_{secrets.token_hex(2)}"

            self.cfg.logs_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.cfg.logs_dir / f"{task_id}.log"
            record = TaskRecord(
                task_id=task_id,
                action=action_name,
                title_zh=title_zh,
                command_preview=_format_cmd_preview(cli_args),
                cli_args=cli_args,
                params=sanitized_params,
                log_path=log_path,
            )
            self._tasks[task_id] = record
            self._task_order.append(task_id)
            record._worker_task = asyncio.create_task(self._run_task_worker(record))
            return record

    async def _run_task_worker(self, record: TaskRecord) -> None:
        log_fh = None
        try:
            async with self._semaphore:
                if record._cancel_requested or record.status == "cancelled":
                    record.status = "cancelled"
                    if record.finished_at is None:
                        record.finished_at = _utc_now_iso()
                    return

                record.status = "running"
                record.started_at = _utc_now_iso()
                record._started_mono = time.monotonic()

                env = self.cfg.build_subprocess_env()
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    *record.cli_args,
                    cwd=str(self.cfg.repo_root),
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                record._process = proc

                log_fh = record.log_path.open("w", encoding="utf-8", newline="\n")
                header = f"[console] 启动任务 {record.task_id}: {record.command_preview}"
                record.append_line(header)
                log_fh.write(header + "\n")
                log_fh.flush()

                if proc.stdout is not None:
                    while True:
                        raw_line = await proc.stdout.readline()
                        if not raw_line:
                            break
                        text = strip_ansi(raw_line.decode("utf-8", errors="replace").rstrip("\r\n"))
                        record.append_line(text)
                        log_fh.write(text + "\n")
                        log_fh.flush()

                rc = await proc.wait()
                record.exit_code = rc
                record.finished_at = _utc_now_iso()
                if record._started_mono is not None:
                    record.duration_sec = round(time.monotonic() - record._started_mono, 2)

                if record._cancel_requested:
                    record.status = "cancelled"
                    if not record.error_message:
                        record.error_message = "任务已被用户取消"
                elif rc == 0:
                    record.status = "succeeded"
                else:
                    record.status = "failed"
                    record.error_message = f"子进程退出码非零: {rc}"

        except asyncio.CancelledError:
            await self._terminate_process(record)
            record.status = "cancelled"
            record.finished_at = record.finished_at or _utc_now_iso()
            if record._started_mono is not None and record.duration_sec is None:
                record.duration_sec = round(time.monotonic() - record._started_mono, 2)
            record.error_message = record.error_message or "服务关闭或任务取消，已终止子进程"
        except Exception as exc:  # noqa: BLE001
            record.status = "failed"
            record.finished_at = _utc_now_iso()
            if record._started_mono is not None:
                record.duration_sec = round(time.monotonic() - record._started_mono, 2)
            record.error_message = f"调度执行异常: {exc}"
            err_line = f"[console][error] {record.error_message}"
            record.append_line(err_line)
            if log_fh is not None:
                try:
                    log_fh.write(err_line + "\n")
                    log_fh.flush()
                except OSError:
                    pass
        finally:
            record._process = None
            if log_fh is not None:
                try:
                    log_fh.close()
                except OSError:
                    pass

    async def _terminate_process(self, record: TaskRecord, timeout_sec: float = 3.0) -> None:
        proc = record._process
        if proc is None or proc.returncode is not None:
            return
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        except OSError:
            pass

        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout_sec)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                return
            except OSError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (asyncio.TimeoutError, ProcessLookupError):
                pass

    def get_task(self, task_id: str) -> TaskRecord:
        safe_tid = validate_safe_id(task_id, "task_id")
        rec = self._tasks.get(safe_tid)
        if rec is None:
            raise TaskNotFoundError(f"未找到任务: {safe_tid}")
        return rec

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        ids = list(reversed(self._task_order))
        if limit > 0:
            ids = ids[:limit]
        return [self._tasks[tid].to_summary_dict() for tid in ids if tid in self._tasks]

    def get_task_detail(self, task_id: str, after_line: int = 0) -> dict[str, Any]:
        rec = self.get_task(task_id)
        if after_line < 0:
            after_line = 0
        lines, next_line = rec.read_lines_after(after_line)
        return {
            "task": rec.to_summary_dict(),
            "lines": lines,
            "next_line": next_line,
            "after_line": after_line,
        }

    async def cancel_task(self, task_id: str) -> TaskRecord:
        rec = self.get_task(task_id)
        if rec.status in ("succeeded", "failed", "cancelled"):
            return rec

        rec._cancel_requested = True
        if rec.status == "queued":
            rec.status = "cancelled"
            rec.finished_at = _utc_now_iso()
            rec.error_message = "任务在排队阶段被用户取消"
            return rec

        await self._terminate_process(rec, timeout_sec=3.0)
        if rec._worker_task is not None and not rec._worker_task.done():
            try:
                await asyncio.wait_for(rec._worker_task, timeout=2.0)
            except asyncio.TimeoutError:
                rec._worker_task.cancel()
        if rec.status not in ("succeeded", "failed", "cancelled"):
            rec.status = "cancelled"
            rec.finished_at = rec.finished_at or _utc_now_iso()
            rec.error_message = rec.error_message or "任务已被用户取消"
        return rec

    async def shutdown(self) -> None:
        """服务关闭时终止所有仍在排队或运行的后台子进程，避免孤儿进程残留。"""
        active_records = [
            rec
            for rec in self._tasks.values()
            if rec.status in ("queued", "running") or (rec._worker_task is not None and not rec._worker_task.done())
        ]
        for rec in active_records:
            rec._cancel_requested = True
            if rec.status == "queued":
                rec.status = "cancelled"
                rec.finished_at = _utc_now_iso()
                rec.error_message = "控制台关闭，排队任务已取消"
            await self._terminate_process(rec, timeout_sec=3.0)

        workers = [rec._worker_task for rec in active_records if rec._worker_task is not None and not rec._worker_task.done()]
        for wt in workers:
            wt.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
