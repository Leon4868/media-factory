"""meta.json 数据模型与校验（遵循 docs/CONTRACT.md）。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from publish.timeutil import get_tz, now_utc, parse_dt

OVERSEAS_PLATFORMS = ("youtube", "x")
DOMESTIC_PLATFORMS = ("douyin", "xiaohongshu", "kuaishou", "tencent", "bilibili", "wechat")
PLATFORMS = OVERSEAS_PLATFORMS + DOMESTIC_PLATFORMS
# 各平台的预期语言（不一致只告警，不拦截）
EXPECTED_LANG = {p: "en" for p in OVERSEAS_PLATFORMS} | {p: "zh" for p in DOMESTIC_PLATFORMS}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
COVER_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


class MetaError(Exception):
    """meta.json 无法读取 / 解析。"""


def group_of(platform: str) -> str:
    """调度分组：overseas / domestic。"""
    return "overseas" if platform in OVERSEAS_PLATFORMS else "domestic"


@dataclass
class Job:
    dir: Path
    meta: dict[str, Any]

    @property
    def job_id(self) -> str:
        return str(self.meta.get("job_id") or self.dir.name)

    @property
    def meta_path(self) -> Path:
        return self.dir / "meta.json"

    @property
    def targets(self) -> list[dict]:
        t = self.meta.get("targets")
        return t if isinstance(t, list) else []


def load_job(job_dir: Path) -> Job:
    meta_path = Path(job_dir) / "meta.json"
    if not meta_path.is_file():
        raise MetaError(f"缺少 meta.json: {meta_path}")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise MetaError(f"meta.json 不是合法 JSON ({meta_path}): {exc}") from exc
    if not isinstance(meta, dict):
        raise MetaError(f"meta.json 顶层必须是对象: {meta_path}")
    return Job(dir=Path(job_dir), meta=meta)


def save_meta(job: Job) -> None:
    """写回 meta.json（先写临时文件再替换，避免写一半崩溃）。"""
    tmp = job.meta_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(job.meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(job.meta_path)


def discover_jobs(ready_dir: Path) -> list[Path]:
    """03_ready 下含 meta.json 的子目录，按目录名排序（保证 plan 结果可复现）。"""
    if not ready_dir.is_dir():
        return []
    return sorted(p for p in ready_dir.iterdir() if p.is_dir() and (p / "meta.json").is_file())


def resolve_media_path(job_dir: Path, value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (job_dir / p)


def normalize_tags(tags: Any) -> list[str]:
    """去掉 '#'、空白与重复，保持原顺序。"""
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        tag = str(raw).strip().lstrip("#").strip()
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            out.append(tag)
    return out


@dataclass
class PublishContext:
    """交给适配器的一次发布请求（已完成语言选择、路径解析、时间解析）。"""

    job: Job
    platform: str
    account: str
    lang: str
    publish_at: datetime | None          # 带时区；None=立即发布
    video: Path
    cover: Path | None
    title: str
    desc: str
    tags: list[str]
    ai_generated: bool
    source_url: str
    cfg: dict
    warnings: list[str] = field(default_factory=list)

    @property
    def job_id(self) -> str:
        return self.job.job_id

    @property
    def route(self) -> str:
        return str(self.job.meta.get("route") or "")


@dataclass
class Report:
    """校验结果。target_errors 以 targets 下标为键，用于只拦截有问题的目标。"""

    job_errors: list[str] = field(default_factory=list)
    target_errors: dict[int, list[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.job_errors and not any(self.target_errors.values())

    def all_errors(self) -> list[str]:
        out = list(self.job_errors)
        for errs in self.target_errors.values():
            out.extend(errs)
        return out


def _lead_limits(cfg: dict, platform: str) -> tuple[int, int]:
    p = (cfg.get("platforms") or {}).get(platform) or {}
    return int(p.get("min_lead_min", 0)), int(p.get("max_lead_days", 0))


def check_publish_time(
    platform: str, publish_at: datetime | None, now: datetime, cfg: dict
) -> tuple[list[str], list[str]]:
    """检查 publish_at 是否合理。返回 (errors, warnings)。"""
    errors: list[str] = []
    warnings: list[str] = []
    if publish_at is None:
        return errors, warnings
    min_lead, max_days = _lead_limits(cfg, platform)
    lead = publish_at - now
    if lead <= timedelta(0):
        errors.append(f"publish_at 已过期（{publish_at.isoformat()}），请重新 `plan`")
    elif lead < timedelta(minutes=min_lead):
        errors.append(
            f"publish_at 距现在仅 {int(lead.total_seconds() // 60)} 分钟，"
            f"{platform} 要求至少 {min_lead} 分钟，请重新 `plan`"
        )
    elif max_days and lead > timedelta(days=max_days):
        warnings.append(f"publish_at 距现在超过 {max_days} 天，{platform} 可能不接受")
    return errors, warnings


def parse_target_time(target: dict, cfg: dict) -> tuple[datetime | None, list[str], list[str]]:
    """解析单个 target 的 publish_at。返回 (dt|None, errors, warnings)。"""
    raw = target.get("publish_at")
    if raw in (None, ""):
        return None, [], []
    if not isinstance(raw, str):
        return None, [f"publish_at 必须是 ISO8601 字符串或 null，实际为 {type(raw).__name__}"], []
    try:
        dt, naive = parse_dt(raw, get_tz(cfg.get("timezone", "Asia/Shanghai")))
    except ValueError as exc:
        return None, [str(exc)], []
    warns = [f"publish_at {raw!r} 不带时区，按配置时区 {cfg.get('timezone')} 解释"] if naive else []
    return dt, [], warns


def validate_job(
    job: Job,
    cfg: dict,
    now: datetime | None = None,
    platforms: set[str] | None = None,
) -> Report:
    """校验 meta.json：必填字段、文件存在、字段合法、时间合理。不触网。

    platforms 不为空时只校验这些平台的 target（其余目标忽略）。
    """
    now = now or now_utc()
    rep = Report()
    meta = job.meta

    # ---- 顶层字段 ----
    if not meta.get("job_id"):
        rep.job_errors.append("缺少 job_id")
    elif str(meta["job_id"]) != job.dir.name:
        rep.warnings.append(f"job_id={meta['job_id']!r} 与目录名 {job.dir.name!r} 不一致")
    for key in ("title_en", "title_zh", "desc_en", "desc_zh"):
        if key in meta and not isinstance(meta[key], str):
            rep.job_errors.append(f"{key} 必须是字符串")
    for key in ("tags_en", "tags_zh"):
        if key in meta and not (
            isinstance(meta[key], list) and all(isinstance(x, str) for x in meta[key])
        ):
            rep.job_errors.append(f"{key} 必须是字符串数组")
    if "ai_generated" in meta and not isinstance(meta["ai_generated"], bool):
        rep.job_errors.append("ai_generated 必须是布尔值 true/false")

    # ---- 视频 / 封面 ----
    vp = meta.get("video_path")
    if not vp or not isinstance(vp, str):
        rep.job_errors.append("缺少 video_path")
    else:
        video = resolve_media_path(job.dir, vp)
        if not video.is_file():
            rep.job_errors.append(f"视频文件不存在: {video}")
        elif video.stat().st_size == 0:
            rep.job_errors.append(f"视频文件为空: {video}")
        elif video.suffix.lower() not in VIDEO_EXTS:
            rep.warnings.append(f"视频扩展名 {video.suffix!r} 不常见，平台可能拒绝")
    cp = meta.get("cover_path")
    if cp:
        cover = resolve_media_path(job.dir, str(cp))
        if not cover.is_file():
            rep.warnings.append(f"封面文件不存在，将不设置封面: {cover}")
        elif cover.suffix.lower() not in COVER_EXTS:
            rep.warnings.append(f"封面扩展名 {cover.suffix!r} 不常见")

    # ---- targets ----
    targets = job.targets
    if not targets:
        rep.job_errors.append("targets 为空或缺失")
    seen: set[tuple[str, str]] = set()
    for idx, tgt in enumerate(targets):
        errs: list[str] = []
        label = f"targets[{idx}]"
        if not isinstance(tgt, dict):
            rep.target_errors[idx] = [f"{label} 必须是对象"]
            continue
        platform = tgt.get("platform")
        if platforms and platform not in platforms:
            continue
        label = f"targets[{idx}] {platform}/{tgt.get('account')}"
        if platform not in PLATFORMS:
            errs.append(f"未知平台 {platform!r}，可选: {', '.join(PLATFORMS)}")
        if not tgt.get("account") or not isinstance(tgt.get("account"), str):
            errs.append("缺少 account（账号别名）")
        lang = tgt.get("lang")
        if lang not in ("en", "zh"):
            errs.append(f"lang 必须是 en 或 zh，实际为 {lang!r}")
        else:
            if not str(meta.get(f"title_{lang}") or "").strip():
                errs.append(f"lang={lang} 但 title_{lang} 为空")
            if platform in EXPECTED_LANG and EXPECTED_LANG[platform] != lang:
                rep.warnings.append(f"{label}: 平台通常使用 lang={EXPECTED_LANG[platform]}，当前为 {lang}")
        key = (str(platform), str(tgt.get("account")))
        if key in seen:
            rep.warnings.append(f"{label}: 同一平台账号在 targets 中重复出现")
        seen.add(key)
        dt, terrs, twarns = parse_target_time(tgt, cfg)
        errs.extend(terrs)
        rep.warnings.extend(f"{label}: {w}" for w in twarns)
        if platform in PLATFORMS and dt is not None:
            e2, w2 = check_publish_time(platform, dt, now, cfg)
            errs.extend(e2)
            rep.warnings.extend(f"{label}: {w}" for w in w2)
        if errs:
            rep.target_errors[idx] = [f"{label}: {e}" for e in errs]
    return rep


def build_context(job: Job, idx: int, cfg: dict) -> PublishContext:
    """把 targets[idx] 展开成适配器使用的 PublishContext（假定已通过 validate_job）。"""
    meta = job.meta
    tgt = job.targets[idx]
    lang = tgt["lang"]
    platform = tgt["platform"]
    publish_at, _, _ = parse_target_time(tgt, cfg)
    # 媒体按语言选择：target.video_path > meta.video_path_<lang> > meta.video_path（不存在则逐级回退）
    video = resolve_media_path(job.dir, meta["video_path"])
    for cand in (tgt.get("video_path"), meta.get(f"video_path_{lang}")):
        if cand and resolve_media_path(job.dir, str(cand)).is_file():
            video = resolve_media_path(job.dir, str(cand))
            break
    cover: Path | None = None
    for cand in (tgt.get("cover_path"), meta.get(f"cover_path_{lang}"), meta.get("cover_path")):
        if cand and resolve_media_path(job.dir, str(cand)).is_file():
            cover = resolve_media_path(job.dir, str(cand))
            break
    title = str(meta.get(f"title_{lang}") or "").strip()
    warnings: list[str] = []
    title_max = int(((cfg.get("platforms") or {}).get(platform) or {}).get("title_max") or 0)
    if title_max and len(title) > title_max:
        warnings.append(f"标题 {len(title)} 字超过 {platform} 上限 {title_max}，已截断")
        title = title[:title_max]
    return PublishContext(
        job=job,
        platform=platform,
        account=tgt["account"],
        lang=lang,
        publish_at=publish_at,
        video=video,
        cover=cover,
        title=title,
        desc=str(meta.get(f"desc_{lang}") or "").strip(),
        tags=normalize_tags(meta.get(f"tags_{lang}")),
        ai_generated=bool(meta.get("ai_generated", False)),
        source_url=str(meta.get("source_url") or ""),
        cfg=cfg,
        warnings=warnings,
    )


_SAFE = re.compile(r"[^\w\-\.]+", re.UNICODE)   # 保留中文等 Unicode 字母数字


def safe_name(value: str) -> str:
    """账号别名等用于文件名时的清洗，防止路径穿越。"""
    cleaned = _SAFE.sub("_", value).strip("._")
    if not cleaned:
        raise ValueError(f"非法的名称: {value!r}")
    return cleaned
