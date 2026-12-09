"""队伍接口（契约 §2）：列表、CSV 导入、PATCH 改标记。"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile

from ..core.csvio import parse_teams_csv
from ..core.errors import ApiError
from ..db.connection import transaction
from ..db.rows import team_dict
from .deps import get_db, page_bounds, require_team
from .schemas import TeamPatch

router = APIRouter(prefix="/api", tags=["teams"])

_ESCAPE = str.maketrans({"\\": "\\\\", "%": "\\%", "_": "\\_"})


def _escape_like(text: str) -> str:
    return text.translate(_ESCAPE)


@router.get("/teams")
def list_teams(
    q: str | None = Query(default=None, max_length=60),
    ally: int = Query(default=0, ge=0, le=1),
    rival: int = Query(default=0, ge=0, le=1),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    limit, offset = page_bounds(limit, offset)
    clauses: list[str] = []
    params: list[Any] = []
    text = (q or "").strip()
    if text:
        pattern = _escape_like(text)
        clauses.append("(team_key LIKE ? ESCAPE '\\' OR team_name LIKE ? ESCAPE '\\')")
        params.extend([f"{pattern}%", f"%{pattern}%"])
    if ally:
        clauses.append("is_ally = 1")
    if rival:
        clauses.append("is_rival = 1")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total = int(conn.execute(f"SELECT count(*) FROM team{where}", params).fetchone()[0])
    rows = conn.execute(
        f"SELECT * FROM team{where} ORDER BY team_key LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return {"total": total, "items": [team_dict(row) for row in rows]}


@router.post("/teams/import")
async def import_teams(
    file: UploadFile = File(..., description="队伍 CSV：team_number,team_name,city,organization"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    data = await file.read()
    if not data.strip():
        raise ApiError(400, "CSV_INVALID", "上传的 CSV 是空文件", "file")
    teams, skipped = parse_teams_csv(data)
    existing = {row["team_key"] for row in conn.execute("SELECT team_key FROM team")}
    imported = updated = 0
    with transaction(conn):
        for team in teams:
            if team["team_key"] in existing:
                updated += 1
            else:
                imported += 1
            conn.execute(
                """
                INSERT INTO team (team_key, team_name, city, organization, is_ally, is_rival, note)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(team_key) DO UPDATE SET
                    team_name    = excluded.team_name,
                    city         = COALESCE(excluded.city, team.city),
                    organization = COALESCE(excluded.organization, team.organization),
                    -- 用 MAX 合并：CSV 里没有友军/对手列时不会把人工标记清掉
                    is_ally      = MAX(team.is_ally, excluded.is_ally),
                    is_rival     = MAX(team.is_rival, excluded.is_rival),
                    note         = COALESCE(excluded.note, team.note),
                    updated_at   = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                """,
                (
                    team["team_key"],
                    team["team_name"],
                    team["city"],
                    team["organization"],
                    int(team["is_ally"]),
                    int(team["is_rival"]),
                    team["note"],
                ),
            )
    return {
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "total_rows": imported + updated + len(skipped),
    }


@router.patch("/teams/{team_key}")
def patch_team(
    team_key: str,
    body: TeamPatch,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """D-062：友军/对手是**标记**，显式传 false = 取消标记（不是四选一）。"""
    require_team(conn, team_key)
    provided = body.model_fields_set
    if not provided:
        raise ApiError(400, "VALIDATION_ERROR", "请求体里没有任何要修改的字段")

    updates: dict[str, Any] = {}
    if "team_name" in provided:
        name = (body.team_name or "").strip()
        if not name:
            raise ApiError(400, "VALIDATION_ERROR", "队名不能改成空字符串", "team_name")
        updates["team_name"] = name
    for key in ("city", "organization", "note"):
        if key in provided:
            value = getattr(body, key)
            updates[key] = (value or "").strip() or None
    for key in ("is_ally", "is_rival"):
        if key in provided:
            updates[key] = int(bool(getattr(body, key)))
    if not updates:
        raise ApiError(400, "VALIDATION_ERROR", "没有实际变化（只收到 null）")

    assignments = ", ".join(f"{key} = ?" for key in updates)
    params = [*updates.values(), team_key]
    conn.execute(
        f"UPDATE team SET {assignments}, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE team_key = ?",
        params,
    )
    row = conn.execute("SELECT * FROM team WHERE team_key = ?", (team_key,)).fetchone()
    return {"team": team_dict(row), "updated": sorted(updates)}
