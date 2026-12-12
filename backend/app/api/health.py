"""GET /api/health（契约 §0）。

把「能不能上场」需要的自检结果一次性摊开：DB、schema_ver、config_ver、
SQLite 能力（json1 / WAL / VACUUM INTO）、时钟漂移。

A2：这是公网不需要登录就能打的端点，所以只给布尔能力与版本号，
不吐 sqlite 具体版本、不吐运行环境名、不把数据库异常原文回给浏览器。
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..core.clock import clock_drift_seconds
from ..core.logging_setup import log_event
from ..core.timeoffset import get_offset_seconds, logical_iso_now, real_iso_now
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
        # 异常原文进日志，浏览器只看得到固定文案
        log_event("health_db_error", error=str(exc))
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "db": "error",
                "message": "数据库不可用，请稍后重试；持续失败请联系技术负责人查看服务器日志",
                "time": logical_iso_now(),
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
        "json1": bool(ctx.capability.get("json1")),
        "wal": bool(ctx.capability.get("wal")),
        "vacuum_into": bool(ctx.capability.get("vacuum_into")),
        "clock_drift_seconds": clock_drift_seconds(),
        # 逻辑时间（含 P5 演练偏移）。time 是「系统认为的现在」，real_time 是真实时间；
        # 两者不同即表示偏移生效，前端首页/赛程页据此显示红条。
        "time": logical_iso_now(),
        "real_time": real_iso_now(),
        "time_offset_seconds": get_offset_seconds(),
    }
    return JSONResponse(content=payload)
