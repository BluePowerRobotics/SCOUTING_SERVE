"""时间口径（docs/04 §11，D-070）。

- 入库一律 **UTC 带 Z**：``2026-12-10T06:00:00Z``
- 出接口一律 **本地时区 ISO8601**：``2026-12-10T14:00:00+08:00``
- 前端、SQL 都不做时区转换，只在序列化层做一次。

本模块是全后端唯一做时间格式转换的地方。
"""

from __future__ import annotations

from datetime import datetime, timezone

UTC_STORE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# CSV 里可能出现的本地时间写法（无时区 → 按本机本地时区理解）
_EXTRA_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y",
)


def utc_now() -> str:
    """当前时间，存库格式（UTC + Z）。"""
    return datetime.now(timezone.utc).strftime(UTC_STORE_FORMAT)


def local_iso_now() -> str:
    """当前时间，出接口格式（本地时区带偏移）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def to_local_iso(value: str | None) -> str | None:
    """库里的 UTC 字符串 → 接口用的本地时区 ISO8601。

    解析不了就原样返回（宁可露出原始串，也不要丢信息）。
    """
    if not value:
        return None
    dt = parse_datetime(value)
    if dt is None:
        return value
    if dt.tzinfo is None:
        # 库里约定是 UTC，裸串按 UTC 理解
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().isoformat(timespec="seconds")


def parse_datetime(value: str) -> datetime | None:
    """尽力解析：ISO8601（含 Z / 偏移）+ 几种常见本地写法。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        try:
            return datetime.fromisoformat(text[:-1]).replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    for fmt in _EXTRA_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def to_utc_z(dt: datetime) -> str:
    """任意 datetime（naive 视为本地时间）→ 存库格式。"""
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone(timezone.utc).strftime(UTC_STORE_FORMAT)


def normalize_csv_datetime(value: str | None) -> tuple[str | None, bool]:
    """CSV 里的时间 → (UTC 带 Z, 是否解析成功)。

    CSV 没写时区 → 按本地时区解析后转 UTC 存（docs/04 §11）。
    """
    if value is None or not str(value).strip():
        return None, True
    dt = parse_datetime(str(value))
    if dt is None:
        return None, False
    return to_utc_z(dt), True
