"""配置设置端点（t6 新增；docs/03 待 captain 统一收录）。

我方队号 ``app_config.my_team_keys`` 决定「下一场我们打谁」（``/api/matches?upcoming=1``
与 ``/api/report/tactic``），但此前只有建库默认值，没有任何 HTTP 写入入口——
换赛季/换队号/借别人机器部署时只能手工改 sqlite。这里补上读写入口：

- ``GET  /api/config/settings``  → 当前设置（my_team_keys / season / game_name / config_ver）
- ``PATCH /api/config/settings`` ← ``{"my_team_keys": ["19725"]}``（只允许改这一个字段）

错误码复用既有约定，不新造：``TEAM_KEY_INVALID``（队号格式）/ ``VALIDATION_ERROR``
（请求形状、只读字段、超过 4 个）。``config_ver`` 与 reload-config 同一口径：
补丁位 +1，写入 ``app_config`` 并同步内存，``/api/health``、``/api/config/forms`` 立即生效。
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from fastapi import APIRouter, Body, Depends

from ..core.errors import ApiError
from ..core.logging_setup import log_event
from ..db.connection import transaction
from .deps import TEAM_KEY_RE, get_ctx, get_db

router = APIRouter(prefix="/api/config", tags=["settings"])

# FTC 一队最多两支我方队；留一倍余量，超过 4 个通常是填错（不是合法场景）
MAX_MY_TEAM_KEYS = 4
_ALLOWED_FIELDS = frozenset({"my_team_keys"})
_READONLY_FIELDS = {"season": "赛季", "game_name": "比赛项目"}
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def _bump_config_ver(version: str) -> str:
    """补丁位 +1（0.1.0 → 0.1.1）。

    forms.json 保证 config_ver 是非空字符串；万一不是 x.y.z，退化为「末尾数字 +1」，
    空串给 0.1.1——宁可版本号难看，也不要让设置接口 500。
    """
    candidate = (version or "").strip()
    match = _SEMVER_RE.match(candidate)
    if match:
        major, minor, patch = match.groups()
        return f"{major}.{minor}.{int(patch) + 1}"
    head, sep, tail = candidate.rpartition(".")
    if sep and tail.isdigit():
        return f"{head}.{int(tail) + 1}"
    if candidate.isdigit():
        return str(int(candidate) + 1)
    return f"{candidate}.1" if candidate else "0.1.1"


def _settings_row(conn: sqlite3.Connection) -> dict[str, Any]:
    """读 app_config 单行；脏数据按「未配置」处理，绝不让设置页崩。"""
    row = conn.execute(
        "SELECT season, game_name, config_ver, my_team_keys FROM app_config WHERE id = 1"
    ).fetchone()
    if row is None:  # pragma: no cover - init_db 保证 id=1 始终存在
        return {"season": "2026-2027", "game_name": "BIOBUZZ", "config_ver": "", "my_team_keys": []}
    try:
        raw_keys = json.loads(row["my_team_keys"] or "[]")
    except (TypeError, json.JSONDecodeError):
        raw_keys = []
    keys = [str(item) for item in raw_keys if TEAM_KEY_RE.match(str(item))]
    return {
        "season": str(row["season"]),
        "game_name": str(row["game_name"]),
        "config_ver": str(row["config_ver"]),
        "my_team_keys": keys,
    }


@router.get("/settings")
def get_settings(conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    """前端设置页用：当前我方队号 + 只读的赛季/项目。"""
    row = _settings_row(conn)
    return {
        "my_team_keys": row["my_team_keys"],
        "season": row["season"],
        "game_name": row["game_name"],
        "config_ver": row["config_ver"],
    }


def _parse_my_team_keys(raw: Any) -> list[str]:
    """校验 → 去重（保持顺序）→ 上限 4 个。空数组合法（表示「还没配」）。"""
    if not isinstance(raw, list):
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            '请求体格式：{"my_team_keys": ["19725"]}；my_team_keys 必须是数组',
            "my_team_keys",
        )
    keys: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str):
            raise ApiError(
                400,
                "TEAM_KEY_INVALID",
                f"my_team_keys[{index}] 必须是字符串形式的队号（收到 {item!r}），例如 19725",
                "my_team_keys",
            )
        key = item.strip()
        if not TEAM_KEY_RE.match(key):
            raise ApiError(
                400,
                "TEAM_KEY_INVALID",
                f"my_team_keys[{index}] 不是 4~5 位数字队号（收到 {item!r}），例如 19725",
                "my_team_keys",
            )
        if key not in keys:  # 去重且保持提交顺序
            keys.append(key)
    if len(keys) > MAX_MY_TEAM_KEYS:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"我方队号最多 {MAX_MY_TEAM_KEYS} 个（去重后收到 {len(keys)} 个）；"
            "FTC 一队最多两支，超过通常意味着填错",
            "my_team_keys",
        )
    return keys


@router.patch("/settings")
def update_settings(
    body: dict[str, Any] = Body(..., description='{"my_team_keys": ["19725"]}'),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: Any = Depends(get_ctx),
) -> dict[str, Any]:
    """只改 my_team_keys；season / game_name 是只读字段（改赛季要走配置/重建库）。"""
    unknown = [key for key in body if key not in _ALLOWED_FIELDS]
    if unknown:
        readonly = [key for key in unknown if key in _READONLY_FIELDS]
        if readonly:
            labels = "、".join(f"{key}（{_READONLY_FIELDS[key]}）" for key in readonly)
            raise ApiError(
                400,
                "VALIDATION_ERROR",
                f"{labels} 是只读字段，不允许通过本接口修改；本接口只支持 my_team_keys",
                readonly[0],
            )
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"不支持的设置字段：{', '.join(unknown)}；本接口只支持 my_team_keys",
            unknown[0],
        )
    if "my_team_keys" not in body:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            '请求体缺少 my_team_keys（例如 {"my_team_keys": ["19725"]}）',
            "my_team_keys",
        )

    keys = _parse_my_team_keys(body["my_team_keys"])
    current = _settings_row(conn)
    new_ver = _bump_config_ver(current["config_ver"] or ctx.config.config_ver)
    with transaction(conn):
        conn.execute(
            "UPDATE app_config SET my_team_keys = ?, config_ver = ? WHERE id = 1",
            (json.dumps(keys, ensure_ascii=False), new_ver),
        )
    # 与 reload-config 同一套口径：库与内存都更新，health / forms 立即看到新版本
    ctx.config.set_runtime_config_ver(new_ver)
    log_event("settings_updated", my_team_keys=keys, config_ver=new_ver)
    return {"ok": True, "my_team_keys": keys, "config_ver": new_ver}
