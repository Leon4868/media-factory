"""时间工具：时区解析、ISO8601 解析/格式化。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# 没装 tzdata（Windows 默认没有）时的兜底：仅 Asia/Shanghai 这类无夏令时的固定偏移
_FIXED_FALLBACK = {
    "UTC": timezone.utc,
    "Asia/Shanghai": timezone(timedelta(hours=8), "CST"),
    "Asia/Hong_Kong": timezone(timedelta(hours=8), "HKT"),
    "Asia/Tokyo": timezone(timedelta(hours=9), "JST"),
}
_OFFSET_RE = re.compile(r"^(?:UTC)?([+-])(\d{1,2})(?::?(\d{2}))?$")


def get_tz(name: str) -> tzinfo:
    """按名称取时区；支持 IANA 名称与 "+08:00"/"UTC+8" 形式的固定偏移。"""
    m = _OFFSET_RE.match(name.strip())
    if m:
        sign = 1 if m.group(1) == "+" else -1
        return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0)))
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name in _FIXED_FALLBACK:
            return _FIXED_FALLBACK[name]
        raise ValueError(f"未知时区 {name!r}，请 `pip install tzdata` 或改用 +08:00 形式") from None


def parse_dt(value: str, default_tz: tzinfo) -> tuple[datetime, bool]:
    """解析 ISO8601 / "YYYY-MM-DD HH:MM[:SS]"。返回 (带时区的 datetime, 是否原本不带时区)。"""
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"无法解析时间 {value!r}，应为 ISO8601 或 'YYYY-MM-DD HH:MM'") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=default_tz), True
    return dt, False


def iso(dt: datetime) -> str:
    """输出到秒的 ISO8601（带偏移），写回 meta.json 用。"""
    return dt.replace(microsecond=0).isoformat()


def rfc3339_utc(dt: datetime) -> str:
    """YouTube publishAt 要求的 RFC3339 UTC 格式。"""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
