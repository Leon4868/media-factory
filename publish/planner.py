"""调度：为就绪 job 的 targets 分配 publish_at。

规则：
  * 国内 / 海外各用自己的「黄金时段」与时区（config.schedule.groups）；
  * 每个 (platform, account) 独立排队：第 i 个 job 取第 i 个时段，每天最多 per_day 条；
  * 每个时段加 ±jitter_min 分钟随机抖动（防风控），同账号任意两次发布间隔 ≥ min_gap_min；
  * 时间不早于 max(--start, 现在 + 该平台 min_lead_min)；
  * 默认只填 publish_at 为空的 target；--overwrite 才重排已有时间（已有时间在不覆盖时仍占位）。
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterator

from publish.models import Job, group_of
from publish.timeutil import get_tz, iso, now_utc, parse_dt

MAX_DAYS = 400          # 防御：最多往后找 400 天，避免死循环


@dataclass
class Change:
    job_id: str
    index: int
    platform: str
    account: str
    old: str | None
    new: str


def _hhmm(text: str) -> int:
    h, m = text.strip().split(":")
    return int(h) * 60 + int(m)


def pick_hours(hours: list[str], per_day: int) -> list[int]:
    """返回每天使用的时段（距 0 点的分钟数，升序）。

    hours 按「优先级」排列：per_day 小于列表长度时取前 per_day 个；
    大于列表长度时，在 09:00–23:00 之间按「离已选时段最远」依次补足。
    """
    if per_day < 1:
        raise ValueError("per_day 必须 ≥ 1")
    chosen = [_hhmm(h) for h in hours][:per_day]
    chosen = list(dict.fromkeys(chosen))
    grid = list(range(9 * 60, 23 * 60 + 1, 30))
    while len(chosen) < per_day:
        remaining = [g for g in grid if g not in chosen]
        if not remaining:
            raise ValueError(f"per_day={per_day} 过大：一天排不下这么多时段")
        if not chosen:
            chosen.append(remaining[len(remaining) // 2])
            continue
        chosen.append(max(remaining, key=lambda g: min(abs(g - c) for c in chosen)))
    return sorted(chosen)


def generate_slots(group_cfg: dict, per_day: int, earliest: datetime) -> Iterator[datetime]:
    """按升序产出 ≥ earliest 的时段（带时区）。"""
    tz = get_tz(group_cfg.get("timezone", "Asia/Shanghai"))
    minutes = pick_hours(group_cfg.get("hours") or ["12:00"], per_day)
    day: date = earliest.astimezone(tz).date() - timedelta(days=1)
    for offset in range(MAX_DAYS + 2):
        d = day + timedelta(days=offset)
        for m in minutes:
            slot = datetime.combine(d, time(m // 60, m % 60), tzinfo=tz)
            if slot >= earliest:
                yield slot


def _gap_for(cfg: dict, platform: str) -> timedelta:
    sch = cfg.get("schedule") or {}
    by_platform = sch.get("min_gap_min_by_platform") or {}
    return timedelta(minutes=int(by_platform.get(platform, sch.get("min_gap_min", 120))))


def plan_jobs(
    jobs: list[Job],
    cfg: dict,
    start: datetime,
    per_day: int,
    jitter_min: int | None = None,
    seed: int | None = None,
    now: datetime | None = None,
    overwrite: bool = False,
    platforms: set[str] | None = None,
) -> list[Change]:
    """原地修改 job.meta['targets'][i]['publish_at']，返回变更清单（调用方负责落盘）。"""
    now = now or now_utc()
    sch = cfg.get("schedule") or {}
    jitter = int(sch.get("jitter_min", 30) if jitter_min is None else jitter_min)
    rng = random.Random(seed)
    groups = sch.get("groups") or {}
    base_tz = get_tz(cfg.get("timezone", "Asia/Shanghai"))

    # 每个账号已占用的时间（用于间隔 / 每日上限判断）
    occupied: dict[tuple[str, str], list[datetime]] = {}
    pending: list[tuple[Job, int, str, str]] = []
    for job in jobs:
        for idx, tgt in enumerate(job.targets):
            if not isinstance(tgt, dict) or not tgt.get("platform") or not tgt.get("account"):
                continue
            platform, account = tgt["platform"], tgt["account"]
            if platforms and platform not in platforms:
                continue
            key = (platform, account)
            raw = tgt.get("publish_at")
            if raw and not overwrite:
                try:
                    occupied.setdefault(key, []).append(parse_dt(str(raw), base_tz)[0])
                except ValueError:
                    pass                           # 非法时间交给校验报错，这里当作无时间重排
                else:
                    continue
            occupied.setdefault(key, [])
            pending.append((job, idx, platform, account))

    slot_iters: dict[tuple[str, str], Iterator[datetime]] = {}
    changes: list[Change] = []
    for job, idx, platform, account in pending:
        key = (platform, account)
        gname = group_of(platform)
        gcfg = groups.get(gname) or {}
        gtz = get_tz(gcfg.get("timezone", "Asia/Shanghai"))
        min_lead = int((((cfg.get("platforms") or {}).get(platform)) or {}).get("min_lead_min", 0))
        earliest = max(start, now + timedelta(minutes=min_lead))
        if key not in slot_iters:
            slot_iters[key] = generate_slots(gcfg, per_day, earliest)
        gap = _gap_for(cfg, platform)
        taken = occupied[key]
        chosen: datetime | None = None
        for slot in slot_iters[key]:
            t = slot + timedelta(minutes=rng.uniform(-jitter, jitter)) if jitter else slot
            t = max(t, earliest).replace(second=0, microsecond=0)
            local_day = t.astimezone(gtz).date()
            if any(abs(t - a) < gap for a in taken):
                continue
            if sum(1 for a in taken if a.astimezone(gtz).date() == local_day) >= per_day:
                continue
            chosen = t.astimezone(gtz)
            break
        if chosen is None:
            raise RuntimeError(f"{platform}/{account} 在 {MAX_DAYS} 天内找不到可用时段，请调小 min_gap_min 或增大 per_day")
        taken.append(chosen)
        tgt = job.targets[idx]
        old = tgt.get("publish_at")
        tgt["publish_at"] = iso(chosen)
        changes.append(Change(job.job_id, idx, platform, account, old, tgt["publish_at"]))
    return changes
