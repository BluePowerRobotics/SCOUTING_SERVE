"""逻辑时间偏移（docs/17 §6 P5）：演练用「让系统以为现在是 X」。

语义（用户 2026-12-12 拍板）：

- ``offset_seconds = 逻辑时间 - 真实时间``，可正可负，范围 ±7 天；
- **默认 0，重启归零**：只存在进程内存，不落库、不跨重启，防止比赛日带着偏移跑；
- 只有「现在到哪了」的判断读逻辑时间：``repo.next_own_match``（进而
  ``/api/matches?upcoming=1``、``/api/report/tactic``），以及 ``/api/health`` 展示；
- 入库时间戳、日志、审计一律用真实时间，偏移不影响留痕；
- 环境变量 ``SCOUTING_TIME_OFFSET_SECONDS`` 只在启动时兜底（脚本演练用），运行时
  通过 ``PUT /api/admin/time-offset`` 设置即为本次进程内存值。

管理员设置界面按「选一个目标服务器时间 → 与电脑时钟比对算偏移」交互，
所以这个模块只认 ``offset_seconds``，不认「目标时间」，换算放在前端做。
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

MAX_OFFSET_SECONDS = 7 * 24 * 3600


def _clamp(value: int) -> int:
    return max(-MAX_OFFSET_SECONDS, min(MAX_OFFSET_SECONDS, value))


def _env_offset() -> int:
    raw = os.environ.get("SCOUTING_TIME_OFFSET_SECONDS", "").strip()
    if not raw:
        return 0
    try:
        return _clamp(int(raw))
    except ValueError:
        return 0


_offset_seconds = _env_offset()


def get_offset_seconds() -> int:
    return _offset_seconds


def set_offset_seconds(value: int) -> int:
    global _offset_seconds
    _offset_seconds = _clamp(int(value))
    return _offset_seconds


def clear_offset() -> None:
    global _offset_seconds
    _offset_seconds = 0


def logical_now() -> datetime:
    """逻辑时间（本地时区、带 tzinfo）。"""
    return datetime.now().astimezone() + timedelta(seconds=_offset_seconds)


def logical_utc_now() -> datetime:
    """逻辑时间（UTC），给「现在到哪了」的比较用。"""
    return datetime.now(timezone.utc) + timedelta(seconds=_offset_seconds)


def logical_iso_now() -> str:
    """逻辑时间，出接口格式（本地时区带偏移）。"""
    return logical_now().isoformat(timespec="seconds")


def real_iso_now() -> str:
    """真实时间，出接口格式（管理页显示「真实时间」用）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")
