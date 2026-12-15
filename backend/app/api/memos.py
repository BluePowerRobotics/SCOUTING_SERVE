"""备忘录接口（D-005 MVP 闭环；表结构见 docs/04 §3 ``memo``）。

四个端点：

* ``GET    /api/memos?team_key=`` → 列表（不传 = 全部；传 = 该队 + 全局）——登录即可
* ``POST   /api/memos``           → 新建——登录即可（队员码登录时 created_by 写死为登录人）
* ``PATCH  /api/memos/{id}``      → 改正文——**仅管理员**（2026-12-15 用户裁决）
* ``DELETE /api/memos/{id}``      → 删除——**仅管理员**（2026-12-15 用户裁决）

语义要点：

- ``team_key`` 为空 / 全空白 = **全局备忘**（不绑定队伍）；有值先 ``require_team``
  校验存在性（404 ``TEAM_NOT_FOUND``），避免出现指向不存在队伍的孤儿备忘。
- ``body`` 去首尾空白后必须非空、最长 2000 字；``created_by`` 与 ``submitter``
  同规则（去空白非空）。
- ``created_at`` 由 DB 默认值 ``strftime('%Y-%m-%dT%H:%M:%SZ','now')`` 生成，
  请求体里带了也**忽略**（``MemoCreate`` 的 extra="ignore"）。
- 改/删仅管理员（``require_admin``，403 ``FORBIDDEN``）；普通队员与公共口令只能
  看和新增。PATCH 只改 ``body``，``created_by`` / ``created_at`` 保持不变。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from ..core.errors import ApiError
from ..core.logging_setup import log_event
from ..db.connection import transaction
from .deps import current_member, get_db, require_admin, require_team
from .schemas import MemoCreate, MemoUpdate

router = APIRouter(prefix="/api", tags=["memos"])

BODY_MAX = 2000


def memo_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "team_key": row["team_key"],
        "body": row["body"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
    }


def _clean_body(raw: str | None) -> str:
    text = (raw or "").strip()
    if not text:
        raise ApiError(400, "VALIDATION_ERROR", "body（备忘内容）不能为空", "body")
    if len(text) > BODY_MAX:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"body 最多 {BODY_MAX} 字（收到 {len(text)} 字），请精简后再存",
            "body",
        )
    return text


def _clean_created_by(raw: str | None) -> str:
    created_by = (raw or "").strip()
    if not created_by:
        raise ApiError(400, "VALIDATION_ERROR", "created_by（填表人）不能为空", "created_by")
    return created_by


def _optional_team_key(raw: str | None, conn: sqlite3.Connection) -> str | None:
    key = (raw or "").strip()
    if not key:  # 空 / 全空白 = 全局备忘
        return None
    require_team(conn, key)
    return key


@router.get("/memos")
def list_memos(
    team_key: str | None = Query(default=None, max_length=10, description="留空 = 全部；有值 = 该队 + 全局"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """按 created_at 倒序返回；同一秒创建的用 id 倒序兜底，保证列表稳定。"""
    order = "ORDER BY created_at DESC, id DESC"
    key = (team_key or "").strip()
    if key:
        rows = conn.execute(
            f"SELECT * FROM memo WHERE team_key IS NULL OR team_key = ? {order}", (key,)
        ).fetchall()
    else:
        rows = conn.execute(f"SELECT * FROM memo {order}").fetchall()
    items = [memo_dict(row) for row in rows]
    return {"items": items, "count": len(items)}


@router.post("/memos", status_code=201)
def create_memo(
    body: MemoCreate,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    text = _clean_body(body.body)
    # D-154：队员码登录后"谁记的"由服务端写死
    member = current_member(request)
    created_by = member["name"] if member else _clean_created_by(body.created_by)
    team_key = _optional_team_key(body.team_key, conn)

    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO memo (team_key, body, created_by) VALUES (?, ?, ?)",
            (team_key, text, created_by),
        )
        memo_id = int(cursor.lastrowid)
        row = conn.execute("SELECT * FROM memo WHERE id = ?", (memo_id,)).fetchone()

    log_event("memo_created", memo_id=memo_id, team_key=team_key, created_by=created_by)
    return memo_dict(row)


@router.patch("/memos/{memo_id}", dependencies=[Depends(require_admin)])
def update_memo(
    memo_id: int,
    body: MemoUpdate,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """仅管理员：只改正文；created_by / created_at / team_key 都不动。"""
    text = _clean_body(body.body)
    with transaction(conn):
        row = conn.execute("SELECT * FROM memo WHERE id = ?", (memo_id,)).fetchone()
        if row is None:
            raise ApiError(404, "NOT_FOUND", f"备忘录 {memo_id} 不存在（可能已被别人删除）", "id")
        conn.execute("UPDATE memo SET body = ? WHERE id = ?", (text, memo_id))
        updated = conn.execute("SELECT * FROM memo WHERE id = ?", (memo_id,)).fetchone()

    log_event(
        "memo_updated",
        memo_id=memo_id,
        team_key=row["team_key"],
        created_by=row["created_by"],
    )
    return memo_dict(updated)


@router.delete("/memos/{memo_id}", dependencies=[Depends(require_admin)])
def delete_memo(
    memo_id: int,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    with transaction(conn):
        row = conn.execute("SELECT * FROM memo WHERE id = ?", (memo_id,)).fetchone()
        if row is None:
            raise ApiError(404, "NOT_FOUND", f"备忘录 {memo_id} 不存在（可能已被别人删除）", "id")
        conn.execute("DELETE FROM memo WHERE id = ?", (memo_id,))

    log_event("memo_deleted", memo_id=memo_id, team_key=row["team_key"])
    return {"ok": True, "id": memo_id}
