"""发布执行：校验 -> 分发到适配器 -> 逐目标记日志 -> 全部完成后归档 job。"""
from __future__ import annotations

import shutil
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from publish import publog
from publish.adapters import get_adapter
from publish.adapters.base import Adapter, NotImplementedPlatform, PublishError
from publish.models import (
    Job,
    MetaError,
    PublishContext,
    build_context,
    discover_jobs,
    load_job,
    validate_job,
)
from publish.timeutil import now_utc

Printer = Callable[[str], None]


@dataclass
class RunSummary:
    jobs: int = 0
    success: int = 0
    failed: int = 0
    skipped: int = 0
    invalid: int = 0              # 校验未通过（dry-run 与真实运行都计入）
    already_done: int = 0
    archived: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return 1 if (self.failed or self.invalid) else 0


def archive_job(job_dir: Path, published_dir: Path, now: datetime | None = None) -> Path:
    """把 job 目录整体移动到 04_published/；同名已存在时加时间后缀，绝不覆盖。"""
    published_dir.mkdir(parents=True, exist_ok=True)
    dest = published_dir / job_dir.name
    if dest.exists():
        stamp = (now or now_utc()).strftime("%Y%m%dT%H%M%S")
        dest = published_dir / f"{job_dir.name}__{stamp}"
    shutil.move(str(job_dir), str(dest))
    return dest


def _record_for(ctx: PublishContext, status: str, **kw) -> dict:
    return publog.make_record(
        job_id=ctx.job_id,
        platform=ctx.platform,
        account=ctx.account,
        lang=ctx.lang,
        status=status,
        publish_at=ctx.publish_at.isoformat() if ctx.publish_at else None,
        ai_generated=ctx.ai_generated,
        **kw,
    )


def _fail_record(job: Job, idx: int, error: str, error_type: str) -> dict:
    """校验阶段失败（尚未构造 ctx）时的日志记录。"""
    t = job.targets[idx] if idx < len(job.targets) and isinstance(job.targets[idx], dict) else {}
    return publog.make_record(
        job_id=job.job_id,
        platform=str(t.get("platform")),
        account=str(t.get("account")),
        lang=str(t.get("lang")),
        status=publog.STATUS_FAILED,
        publish_at=t.get("publish_at"),
        ai_generated=job.meta.get("ai_generated"),
        error=error,
        error_type=error_type,
    )


def run_jobs(
    cfg: dict,
    ready_dir: Path,
    published_dir: Path,
    *,
    dry_run: bool = False,
    platforms: set[str] | None = None,
    job_ids: set[str] | None = None,
    limit: int | None = None,
    move: bool = True,
    force: bool = False,
    now: datetime | None = None,
    out: Printer = print,
    adapter_factory: Callable[[str, dict], Adapter] = get_adapter,
) -> RunSummary:
    now = now or now_utc()
    summary = RunSummary()
    tag = "[DRY-RUN] " if dry_run else ""
    records = publog.read_records(published_dir)
    allow_skipped = bool((cfg.get("archive") or {}).get("allow_skipped", True))

    job_dirs = discover_jobs(ready_dir)
    if job_ids:
        job_dirs = [d for d in job_dirs if d.name in job_ids]
    if limit:
        job_dirs = job_dirs[:limit]
    if not job_dirs:
        out(f"{tag}{ready_dir} 下没有待发布的 job（需要 <job_id>/meta.json）")
        return summary

    for jdir in job_dirs:
        summary.jobs += 1
        out(f"\n{tag}=== job {jdir.name} ===")
        try:
            job = load_job(jdir)
        except MetaError as exc:
            out(f"  ✗ {exc}")
            summary.invalid += 1
            continue

        report = validate_job(job, cfg, now=now, platforms=platforms)
        for w in report.warnings:
            out(f"  ! {w}")
        for e in report.job_errors:
            out(f"  ✗ {e}")
        for errs in report.target_errors.values():
            for e in errs:
                out(f"  ✗ {e}")

        done = publog.resolved_keys(records, job.job_id)
        for idx, tgt in enumerate(job.targets):
            if not isinstance(tgt, dict):
                continue
            platform = tgt.get("platform")
            if platforms and platform not in platforms:
                continue
            key = (str(platform), str(tgt.get("account")))
            if key in done and not force:
                out(f"  - {platform}/{tgt.get('account')}: 已完成（{done[key].get('status')}），跳过")
                summary.already_done += 1
                continue

            errs = list(report.job_errors) + report.target_errors.get(idx, [])
            if errs:
                if dry_run:
                    summary.invalid += 1
                else:
                    rec = _fail_record(job, idx, "; ".join(errs), "validation")
                    publog.append_record(published_dir, rec)
                    records.append(rec)
                    summary.failed += 1
                continue

            ctx = build_context(job, idx, cfg)
            for w in ctx.warnings:
                out(f"  ! {w}")
            try:
                adapter = adapter_factory(ctx.platform, cfg)
            except ValueError as exc:
                out(f"  ✗ {ctx.platform}/{ctx.account}: {exc}")
                summary.invalid += 1
                continue
            cerrs, cwarns = adapter.check(ctx)
            for w in cwarns:
                out(f"  ! {ctx.platform}/{ctx.account}: {w}")

            if dry_run:
                for e in cerrs:
                    out(f"  ✗ {ctx.platform}/{ctx.account}: {e}")
                    summary.invalid += 1
                if not cerrs:
                    for line in adapter.describe(ctx):
                        out("  " + line)
                continue

            if cerrs:
                rec = _record_for(ctx, publog.STATUS_FAILED, error="; ".join(cerrs), error_type="precheck")
                publog.append_record(published_dir, rec)
                records.append(rec)
                summary.failed += 1
                out(f"  ✗ {ctx.platform}/{ctx.account}: {rec['error']}")
                continue

            out(f"  → 发布 {ctx.platform}/{ctx.account} ...")
            try:
                result = adapter.publish(ctx)
            except NotImplementedPlatform as exc:
                rec = _record_for(ctx, publog.STATUS_SKIPPED, error=str(exc), error_type=exc.error_type)
                summary.skipped += 1
                out(f"  ~ {ctx.platform}/{ctx.account}: 已跳过（{exc}）")
            except PublishError as exc:
                rec = _record_for(ctx, publog.STATUS_FAILED, error=str(exc), error_type=exc.error_type,
                                  extra={"warnings": ctx.warnings} if ctx.warnings else None)
                summary.failed += 1
                out(f"  ✗ {ctx.platform}/{ctx.account} [{exc.error_type}]: {exc}")
            except Exception as exc:  # noqa: BLE001 - 任何未预期异常都要落日志，不拖垮其它目标
                rec = _record_for(ctx, publog.STATUS_FAILED, error=f"{type(exc).__name__}: {exc}",
                                  error_type="unexpected",
                                  extra={"traceback": traceback.format_exc(limit=6)})
                summary.failed += 1
                out(f"  ✗ {ctx.platform}/{ctx.account} 未预期异常: {type(exc).__name__}: {exc}")
            else:
                extra = dict(result.extra)
                if ctx.warnings:
                    extra["warnings"] = ctx.warnings
                rec = _record_for(ctx, publog.STATUS_SUCCESS, video_id=result.video_id, url=result.url,
                                  ai_declaration=result.ai_declaration, extra=extra)
                summary.success += 1
                out(f"  ✓ {ctx.platform}/{ctx.account}: {result.url or '(平台未返回链接)'}"
                    f"  ai_declaration={result.ai_declaration}")
                for w in ctx.warnings:
                    out(f"    ! {w}")
            publog.append_record(published_dir, rec)
            records.append(rec)
            done = publog.resolved_keys(records, job.job_id)

        # ---- 归档判定：meta 里所有目标都已「解决」才移动整个目录 ----
        ok_status = {publog.STATUS_SUCCESS} | ({publog.STATUS_SKIPPED} if allow_skipped else set())
        latest = publog.resolved_keys(records, job.job_id)
        all_done = bool(job.targets) and all(
            isinstance(t, dict)
            and (str(t.get("platform")), str(t.get("account"))) in latest
            and latest[(str(t.get("platform")), str(t.get("account")))].get("status") in ok_status
            for t in job.targets
        )
        if all_done:
            if dry_run:
                out(f"  ⇒ 全部目标已完成，真实运行时会归档到 {published_dir / job.dir.name}")
            elif move:
                dest = archive_job(job.dir, published_dir, now)
                summary.archived.append(job.job_id)
                out(f"  ⇒ 已归档: {dest}")
        elif not dry_run:
            out("  ⇒ 仍有未完成目标，job 保留在 03_ready（修复后重跑 run 只会重试未完成的目标）")
    out(
        f"\n{tag}汇总: job={summary.jobs} 成功={summary.success} 失败={summary.failed} "
        f"跳过={summary.skipped} 校验未通过={summary.invalid} 已完成(跳过)={summary.already_done} "
        f"归档={len(summary.archived)}"
    )
    return summary


# ---------------------------------------------------------------- status
def collect_status(ready_dir: Path, published_dir: Path) -> list[dict]:
    """队列视图：03_ready 里每个 target 的计划时间与最近一次发布状态。"""
    records = publog.read_records(published_dir)
    rows: list[dict] = []
    for jdir in discover_jobs(ready_dir):
        try:
            job = load_job(jdir)
        except MetaError as exc:
            rows.append({"job_id": jdir.name, "platform": "-", "account": "-", "publish_at": None,
                         "state": f"meta 错误: {exc}"})
            continue
        last = publog.last_status(records, job.job_id)
        for t in job.targets:
            if not isinstance(t, dict):
                continue
            rec = last.get((str(t.get("platform")), str(t.get("account"))))
            state = "pending"
            if rec:
                state = rec["status"] + (f" ({rec.get('error_type')})" if rec["status"] == "failed" else "")
            rows.append({
                "job_id": job.job_id, "platform": t.get("platform"), "account": t.get("account"),
                "publish_at": t.get("publish_at"), "state": state,
            })
    return rows


def count_published(published_dir: Path) -> tuple[int, int]:
    """(已归档的 job 目录数, 日志中的成功记录数)"""
    dirs = 0
    if published_dir.is_dir():
        dirs = sum(1 for p in published_dir.iterdir() if p.is_dir())
    ok = sum(1 for r in publog.read_records(published_dir) if r.get("success"))
    return dirs, ok
