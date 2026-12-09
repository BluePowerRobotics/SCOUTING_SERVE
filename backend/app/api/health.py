"""GET /api/health（契约 §0）。

把「能不能上场」需要的自检结果一次性摊开：DB、schema_ver、config_ver、
SQLite 能力（json1 / WAL / VACUUM INTO）、时钟漂移。
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..core.clock import clock_drift_seconds
from ..core.timeutil import local_iso_now
from ..db.connection import connection
from ..db.schema import read_app_config
from .deps import get_ctx

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health(request: Request) -> JSONResponse:
    ctx = get_ctx(request)
    try:
        with connection(ctx.db_file) as conn:
            conn.execute("SELECT 1").fetchone()
            config_row = read_app_config(conn)
    except sqlite3.Error as exc:
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "db": "error",
                "message": f"数据库不可用：{exc}",
                "time": local_iso_now(),
            },
        )
    payload = {
        "status": "ok",
        "db": "ok",
        "season": config_row.get("season", "2026-2027"),
        "game": config_row.get("game_name", "BIOBUZZ"),
        "schema_ver": int(config_row.get("schema_ver") or 1),
        # 设置项（PATCH /api/config/settings）也会改 app_config.config_ver，
        # 这里读库才能与 /api/config/forms、备份清单保持同一版本口径。
        "config_ver": config_row.get("config_ver") or ctx.config.config_ver,
        "sqlite_version": ctx.capability.get("sqlite_version"),
        "json1": bool(ctx.capability.get("json1")),
        "wal": bool(ctx.capability.get("wal")),
        "vacuum_into": bool(ctx.capability.get("vacuum_into")),
        "clock_drift_seconds": clock_drift_seconds(),
        "time": local_iso_now(),
        "env": ctx.env,
    }
    return JSONResponse(content=payload)
