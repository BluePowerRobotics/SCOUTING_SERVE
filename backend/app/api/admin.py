"""管理端点（契约 §7）：重载配置、备份数据库、导入官方 RP。

这几个接口是「现场救火」用的：

- ``POST /api/admin/reload-config``：改完 forms.json / members.json 不用重启；
  校验不过就 400，**旧配置继续生效**（不能因为手滑改坏 JSON 让全队填不了表）。
- ``POST /api/admin/backup``：VACUUM INTO 快照 + uploads.tar，比赛开始前点一下。
- ``POST /api/admin/import-rp``：上传官方场均 RP（FTCScout 排行榜导出 CSV），
  覆盖式写入 ``team_rp``；报告里的「RP贡献」列立刻有值（D-164）。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Body, Depends, File, Form, UploadFile

from ..core.backup import perform_backup
from ..core.config_store import ConfigError
from ..core.csvio import parse_rp_csv
from ..core.errors import ApiError
from ..core.logging_setup import log_event
from ..core.timeoffset import (
    MAX_OFFSET_SECONDS,
    get_offset_seconds,
    logical_iso_now,
    real_iso_now,
    set_offset_seconds,
)
from ..core.timeutil import local_iso_now
from ..db.connection import transaction
from ..db.schema import SCHEMA_VER
from .deps import get_ctx, get_db

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.post("/reload-config")
def reload_config(
    conn: sqlite3.Connection = Depends(get_db),
    ctx: Any = Depends(get_ctx),
) -> dict[str, Any]:
    try:
        store = ctx.config.reload()
    except ConfigError as exc:
        log_event("config_reload_failed", errors=exc.errors)
        raise ApiError(
            400,
            "CONFIG_INVALID",
            "配置校验失败，已保留上一次可用配置（逐条修好再试）",
            extra={"errors": exc.errors},
        )
    # 配置版本落库，/api/health 与备份清单读它
    conn.execute(
        "UPDATE app_config SET config_ver = ?, schema_ver = ? WHERE id = 1",
        (store.config_ver, SCHEMA_VER),
    )
    form_types = list(store.forms.keys())
    result = {
        "ok": True,
        "reloaded_at": local_iso_now(),
        "schema_ver": SCHEMA_VER,
        "config_ver": store.config_ver,
        "forms_count": len(form_types),
        "form_types": form_types,
        "members_count": len(store.members),
    }
    log_event("config_reloaded", **{k: v for k, v in result.items() if k != "ok"})
    return result


@router.post("/backup")
def backup(
    conn: sqlite3.Connection = Depends(get_db),
    ctx: Any = Depends(get_ctx),
) -> dict[str, Any]:
    cfg = conn.execute("SELECT * FROM app_config WHERE id = 1").fetchone()
    config_ver = cfg["config_ver"] if cfg else ctx.config.config_ver
    manifest = perform_backup(
        db_file=ctx.db_file,
        uploads_dir=ctx.uploads,
        backups_dir=ctx.backups,
        schema_ver=SCHEMA_VER,
        config_ver=config_ver,
    )
    manifest = {"ok": True, **manifest}
    log_event("backup_done", backup_dir=manifest.get("backup_dir"), verified=manifest.get("verified"))
    return manifest


def _time_offset_payload() -> dict[str, Any]:
    return {
        "offset_seconds": get_offset_seconds(),
        "time": logical_iso_now(),
        "real_time": real_iso_now(),
        "max_offset_seconds": MAX_OFFSET_SECONDS,
    }


@router.get("/time-offset")
def get_time_offset() -> dict[str, Any]:
    """P5 逻辑时间偏移（演练用）：当前偏移与逻辑/真实时间。

    偏移只存在进程内存，重启归零；不是「校准电脑时钟」，真实时钟不对请用 Windows 对时。
    """
    return _time_offset_payload()


@router.put("/time-offset")
def set_time_offset(
    body: dict[str, Any] = Body(..., description='{"offset_seconds": 7200}'),
) -> dict[str, Any]:
    """设置逻辑时间偏移；``offset_seconds=0`` 即清零。

    范围 ±7 天。正数把系统时间往后拨（「以为现在是两小时后」），负数往前拨。
    """
    unknown = [key for key in body if key != "offset_seconds"]
    if unknown:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"不支持的字段：{', '.join(unknown)}；本接口只支持 offset_seconds",
            unknown[0],
        )
    if "offset_seconds" not in body:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            '请求体缺少 offset_seconds（例如 {"offset_seconds": 7200}；0 = 清零）',
            "offset_seconds",
        )
    raw = body["offset_seconds"]
    # bool 是 int 的子类，必须单独挡掉（JSON true 不该被当成 1 秒）
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "offset_seconds 必须是整数秒（正数=把系统时间往后拨，负数=往前拨）",
            "offset_seconds",
        )
    if abs(raw) > MAX_OFFSET_SECONDS:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "偏移最多 ±7 天（604800 秒）",
            "offset_seconds",
        )
    value = set_offset_seconds(raw)
    log_event(
        "time_offset_set",
        offset_seconds=value,
        logical_time=logical_iso_now(),
        real_time=real_iso_now(),
    )
    return {"ok": True, **_time_offset_payload()}


@router.post("/import-rp")
async def import_rp(
    file: UploadFile = File(..., description="官方场均 RP 的 CSV 导出（FTCScout 排行榜）"),
    event_code: str | None = Form(default=None, description="赛事代码，例如 CNSHQ4；缺省用 CSV 里的 event_code 列"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """导入官方场均 RP（D-164，docs/04 §14）。

    语义：**覆盖快照**，不是流水。同一队重复导入只保留最新一次；队伍库里没有的队号
    跳过并写进 warnings（外键不允许凭空造队）；从未导入过的队 rp_estimate 仍是 null。
    """
    data = await file.read()
    if not data.strip():
        raise ApiError(400, "CSV_INVALID", "上传的 CSV 是空文件", "file")
    rows, skipped, warnings = parse_rp_csv(data)
    code = (event_code or "").strip()
    if not code:
        code = next((row["event_code"] for row in rows if row["event_code"]), "")

    known = {row["team_key"] for row in conn.execute("SELECT team_key FROM team")}
    existing = {row["team_key"] for row in conn.execute("SELECT team_key FROM team_rp")}
    imported = updated = 0
    with transaction(conn):
        for row in rows:
            if row["team_key"] not in known:
                warnings.append(f"队号 {row['team_key']} 不在队伍库，已跳过（先导入队伍 CSV 再导 RP）")
                continue
            if row["team_key"] in existing:
                updated += 1
            else:
                imported += 1
            conn.execute(
                """
                INSERT INTO team_rp (team_key, event_code, rank, rp, matches_played, source, updated_at)
                VALUES (?, ?, ?, ?, ?, 'ftcscout', strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                ON CONFLICT(team_key) DO UPDATE SET
                    event_code = excluded.event_code,
                    rank = excluded.rank,
                    rp = excluded.rp,
                    matches_played = excluded.matches_played,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (row["team_key"], code, row["rank"], row["rp"], row["matches_played"]),
            )
    log_event(
        "rp_imported",
        event_code=code,
        imported=imported,
        updated=updated,
        skipped=len(skipped),
        warnings=len(warnings),
    )
    return {
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "warnings": warnings,
        "total_rows": len(rows),
        "event_code": code,
    }
