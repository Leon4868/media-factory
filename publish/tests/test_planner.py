"""plan：时间分配。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from publish import cli
from publish.models import load_job
from publish.planner import generate_slots, pick_hours, plan_jobs
from publish.timeutil import get_tz, parse_dt
from publish.tests.helpers import NOW, make_job, read_meta

SH = get_tz("Asia/Shanghai")
START = datetime(2026, 12, 14, 12, 0, tzinfo=SH)


def _jobs(ready, n, targets=None):
    return [load_job(make_job(ready, f"j{i:02d}", targets)) for i in range(n)]


def _times(jobs, platform):
    return [parse_dt(t["publish_at"], SH)[0] for j in jobs for t in j.targets if t["platform"] == platform]


def test_pick_hours_priority_and_fill():
    assert pick_hours(["21:00", "12:00", "18:30"], 2) == [12 * 60, 21 * 60]      # 取前 2 个优先级，再排序
    five = pick_hours(["21:00", "12:00", "18:30"], 5)
    assert len(five) == 5 and len(set(five)) == 5 and five == sorted(five)
    assert all(9 * 60 <= m <= 23 * 60 for m in five)
    with pytest.raises(ValueError):
        pick_hours(["12:00"], 0)


def test_slots_start_not_before_earliest():
    gcfg = {"timezone": "Asia/Shanghai", "hours": ["21:00", "12:00", "18:30"]}
    slots = [s for _, s in zip(range(4), generate_slots(gcfg, 3, START))]
    assert slots[0] == START                                   # 12:00 恰好等于起点
    assert [s.strftime("%m-%d %H:%M") for s in slots] == ["12-14 12:00", "12-14 18:30", "12-14 21:00", "12-15 12:00"]


def test_plan_without_jitter_fills_three_per_day(ws, cfg):
    jobs = _jobs(ws["ready"], 7, [{"platform": "douyin", "account": "dy1", "lang": "zh", "publish_at": None}])
    changes = plan_jobs(jobs, cfg, START, per_day=3, jitter_min=0, seed=1, now=NOW)
    assert len(changes) == 7
    got = [t.strftime("%m-%d %H:%M") for t in _times(jobs, "douyin")]
    assert got == ["12-14 12:00", "12-14 18:30", "12-14 21:00",
                   "12-15 12:00", "12-15 18:30", "12-15 21:00", "12-16 12:00"]


def test_jitter_bounded_and_gap_respected(ws, cfg):
    jobs = _jobs(ws["ready"], 9, [{"platform": "douyin", "account": "dy1", "lang": "zh", "publish_at": None}])
    plan_jobs(jobs, cfg, START, per_day=3, jitter_min=30, seed=42, now=NOW)
    times = sorted(_times(jobs, "douyin"))
    assert len(set(times)) == 9
    assert times[0] >= START                                   # 抖动不会早于起点
    gap = timedelta(minutes=cfg["schedule"]["min_gap_min"])
    assert all(b - a >= gap for a, b in zip(times, times[1:]))
    # 每天 ≤3 条，且与最近的黄金时段偏差 ≤30 分钟
    per_day = {}
    for t in times:
        per_day[t.date()] = per_day.get(t.date(), 0) + 1
        mins = t.hour * 60 + t.minute
        assert min(abs(mins - h) for h in (12 * 60, 18 * 60 + 30, 21 * 60)) <= 30
    assert max(per_day.values()) <= 3


def test_same_seed_is_reproducible_and_seeds_differ(ws, cfg):
    tgt = [{"platform": "douyin", "account": "dy1", "lang": "zh", "publish_at": None}]
    a = _jobs(ws["ready"], 4, tgt)
    plan_jobs(a, cfg, START, 3, 30, seed=7, now=NOW)
    b = [load_job(j.dir) for j in a]
    for j in b:
        j.meta["targets"][0]["publish_at"] = None
    plan_jobs(b, cfg, START, 3, 30, seed=7, now=NOW)
    assert _times(a, "douyin") == _times(b, "douyin")
    for j in b:
        j.meta["targets"][0]["publish_at"] = None
    plan_jobs(b, cfg, START, 3, 30, seed=8, now=NOW)
    assert _times(a, "douyin") != _times(b, "douyin")


def test_overseas_uses_its_own_timezone(ws, cfg):
    jobs = _jobs(ws["ready"], 3, [{"platform": "youtube", "account": "main", "lang": "en", "publish_at": None}])
    plan_jobs(jobs, cfg, START, per_day=3, jitter_min=0, seed=1, now=NOW)
    ts = [parse_dt(j.targets[0]["publish_at"], SH)[0] for j in jobs]
    ny = [t.astimezone(get_tz("America/New_York")).strftime("%H:%M") for t in ts]
    assert ny == ["12:00", "17:00", "20:00"]
    assert all(j.targets[0]["publish_at"].endswith("-05:00") for j in jobs)     # 12 月美东为 EST


def test_accounts_are_independent_and_do_not_collide(ws, cfg):
    tg = [{"platform": "douyin", "account": "a", "lang": "zh", "publish_at": None},
          {"platform": "douyin", "account": "b", "lang": "zh", "publish_at": None}]
    jobs = _jobs(ws["ready"], 2, tg)
    plan_jobs(jobs, cfg, START, 3, 0, seed=1, now=NOW)
    a = [j.targets[0]["publish_at"] for j in jobs]
    b = [j.targets[1]["publish_at"] for j in jobs]
    assert a == b                                              # 各账号独立排同一时段序列


def test_existing_times_kept_and_occupy_slots(ws, cfg):
    tg = [{"platform": "douyin", "account": "dy1", "lang": "zh", "publish_at": None}]
    jobs = _jobs(ws["ready"], 2, tg)
    jobs[0].targets[0]["publish_at"] = "2026-12-14T12:10:00+08:00"          # 已有时间
    changes = plan_jobs(jobs, cfg, START, 3, 0, seed=1, now=NOW)
    assert len(changes) == 1
    assert jobs[0].targets[0]["publish_at"] == "2026-12-14T12:10:00+08:00"  # 保持不变
    # 12:00 与 12:10 间隔 <120 分钟，被占用 -> 新 job 顺延到 18:30
    assert jobs[1].targets[0]["publish_at"].startswith("2026-12-14T18:30")


def test_overwrite_replaces(ws, cfg):
    tg = [{"platform": "douyin", "account": "dy1", "lang": "zh", "publish_at": "2026-12-14T12:10:00+08:00"}]
    jobs = _jobs(ws["ready"], 1, tg)
    plan_jobs(jobs, cfg, START, 3, 0, seed=1, now=NOW, overwrite=True)
    assert jobs[0].targets[0]["publish_at"].startswith("2026-12-14T12:00")


def test_respects_platform_min_lead_from_now(ws, cfg):
    tg = [{"platform": "bilibili", "account": "b1", "lang": "zh", "publish_at": None}]
    jobs = _jobs(ws["ready"], 1, tg)
    now = datetime(2026, 12, 14, 11, 30, tzinfo=SH)             # 现在 11:30，B站要求 ≥250 分钟
    plan_jobs(jobs, cfg, START, 3, 0, seed=1, now=now)
    t = parse_dt(jobs[0].targets[0]["publish_at"], SH)[0]
    assert t - now >= timedelta(minutes=250)


def test_platform_filter(ws, cfg):
    jobs = _jobs(ws["ready"], 1)
    plan_jobs(jobs, cfg, START, 3, 0, seed=1, now=NOW, platforms={"youtube"})
    by = {t["platform"]: t["publish_at"] for t in jobs[0].targets}
    assert by["youtube"] and by["douyin"] is None


def test_cli_plan_writes_back_and_dry_run_does_not(ws, capsys):
    d = make_job(ws["ready"], "jobA")
    rc = cli.main(["plan", "--ready", str(ws["ready"]), "--start", "2099-12-14 12:00",
                   "--per-day", "3", "--jitter-min", "0", "--dry-run"])
    assert rc == 0 and all(t["publish_at"] is None for t in read_meta(d)["targets"])
    rc = cli.main(["plan", "--ready", str(ws["ready"]), "--start", "2099-12-14 12:00",
                   "--per-day", "3", "--jitter-min", "10", "--seed", "3"])
    assert rc == 0
    targets = read_meta(d)["targets"]
    assert all(t["publish_at"] for t in targets)
    assert parse_dt(targets[1]["publish_at"], SH)[0].year == 2099
    out = capsys.readouterr().out
    assert "jobA" in out and "已写回" in out


def test_cli_plan_rejects_bad_start(ws, capsys):
    make_job(ws["ready"], "jobA")
    assert cli.main(["plan", "--ready", str(ws["ready"]), "--start", "tomorrow noon"]) == 2
