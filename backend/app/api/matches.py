"""赛程接口（契约 §3）：列赛程、CSV 导入、下一场我方比赛。"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile

from ..core.csvio import parse_matches_csv
from ..core.errors import ApiError
from ..core.team_marks import sync_qualification_marks
from ..db.connection import transaction
from ..db.repo import match_relation, my_team_keys, next_own_match
from ..db.rows import match_dict
from .deps import get_db, page_bounds, require_admin

router = APIRouter(prefix="/api", tags=["matches"])

MATCH_STATUSES = {"scheduled", "done", "cancelled"}


@router.get("/matches")
def list_matches(
    status: str | None = Query(default=None),
    upcoming: int = Query(default=0, ge=0, le=1),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    limit, offset = page_bounds(limit, offset)
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        if status not in MATCH_STATUSES:
            raise ApiError(
                400,
                "VALIDATION_ERROR",
                f"status 只能是 {' / '.join(sorted(MATCH_STATUSES))}（收到 {status!r}）",
                "status",
            )
        clauses.append("status = ?")
        params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total = int(conn.execute(f"SELECT count(*) FROM event_match{where}", params).fetchone()[0])
    rows = conn.execute(
        f"""
        SELECT * FROM event_match{where}
        ORDER BY (scheduled_at IS NULL), scheduled_at, match_no, id
        LIMIT ? OFFSET ?
        """,
        [*params, limit, offset],
    ).fetchall()
    payload: dict[str, Any] = {"total": total, "items": [match_dict(row) for row in rows]}

    if upcoming:
        mine = my_team_keys(conn)
        match_row = next_own_match(conn, mine)
        if match_row is None:
            payload["upcoming"] = None
            payload["upcoming_note"] = (
                "没有找到我方（" + ", ".join(mine) + "）的待打比赛；请导入赛程 CSV 或检查 app_config.my_team_keys"
                if mine
                else "app_config.my_team_keys 为空，无法判断哪场是我方比赛"
            )
        else:
            # FTC 是 2v2：同色（红红/蓝蓝）是同盟，异色才是对手（D-027 修正）。
            # 这里与 /api/report/tactic 用同一套 match_relation，避免两处口径打架。
            relation = match_relation(match_row, mine)
            opponents = []
            allies = []
            for key, rel in relation.items():
                if rel == "self":
                    continue
                team_row = conn.execute(
                    "SELECT team_key, team_name FROM team WHERE team_key = ?", (key,)
                ).fetchone()
                item = {"team_key": key, "team_name": team_row["team_name"] if team_row else None}
                if rel == "ally":
                    allies.append(item)
                else:
                    opponents.append(item)
            payload["upcoming"] = {
                **match_dict(match_row),
                "opponents": opponents,
                "allies": allies,
                "relation": relation,
            }
    return payload


@router.post("/matches/import", dependencies=[Depends(require_admin)])
async def import_matches(
    file: UploadFile = File(..., description="赛程 CSV：match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    data = await file.read()
    if not data.strip():
        raise ApiError(400, "CSV_INVALID", "上传的 CSV 是空文件", "file")
    matches, skipped, warnings = parse_matches_csv(data)
    known_teams = {row["team_key"] for row in conn.execute("SELECT team_key FROM team")}
    existing = {row["match_label"] for row in conn.execute("SELECT match_label FROM event_match")}

    for match in matches:
        for slot in ("red_1", "red_2", "blue_1", "blue_2"):
            key = match.get(slot)
            if key and key not in known_teams:
                # 外键约束不允许引用不存在的队伍：先置空并警告，队伍导入后再重导一次
                warnings.append(f"场次 {match['match_label']} 的 {slot}={key} 不在队伍库，已置空")
                match[slot] = None

    imported = updated = 0
    with transaction(conn):
        for match in matches:
            if match["match_label"] in existing:
                updated += 1
            else:
                imported += 1
            conn.execute(
                """
                INSERT INTO event_match
                    (match_label, match_no, scheduled_at, red_1, red_2, blue_1, blue_2)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(match_label) DO UPDATE SET
                    match_no     = excluded.match_no,
                    scheduled_at = excluded.scheduled_at,
                    red_1        = excluded.red_1,
                    red_2        = excluded.red_2,
                    blue_1       = excluded.blue_1,
                    blue_2       = excluded.blue_2,
                    imported_at  = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                """,
                (
                    match["match_label"],
                    match["match_no"],
                    match["scheduled_at"],
                    match["red_1"],
                    match["red_2"],
                    match["blue_1"],
                    match["blue_2"],
                ),
            )
    # 用户 2026-12-27：导入资格赛赛程后自动算本队友队/对手标记。
    # 标记失败不能让已经提交的赛程导入回滚/500；把原因作为 warning 返回，
    # 本地守护也会按同一规则继续修正。
    try:
        sync_qualification_marks(conn)
    except Exception as exc:  # noqa: BLE001 - 导入响应需要把失败原因带给管理员
        warnings.append(f"赛程已导入，但自动刷新资格赛队友/对手标记失败：{exc}")
    return {
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "warnings": warnings,
        "total_rows": imported + updated + len(skipped),
    }
