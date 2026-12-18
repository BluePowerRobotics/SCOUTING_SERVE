"""路由共用依赖与小工具（不写业务逻辑）。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any, Iterator

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from ..core.errors import ApiError
from ..db.connection import connection
from ..state import AppState

TEAM_KEY_RE = re.compile(r"^\d{4,5}$")
MAX_PAGE_LIMIT = 500


def get_ctx(request: Request) -> AppState:
    return request.app.state.ctx  # type: ignore[attr-defined]


def current_member(request: Request) -> dict[str, str] | None:
    """登录身份（D-154）：队员码登录后有 ``{"key","name"}``；公共口令登录为 None。

    由 ``AuthMiddleware`` 校验令牌时放进 ``request.state``，业务层只读不改。
    """
    member = getattr(request.state, "auth_member", None)
    return member if isinstance(member, dict) else None


def require_admin(request: Request) -> dict[str, str]:
    """管理员守卫（2026-12-15 用户裁决）：只有 ``member.key == "admin"`` 的登录身份能进后台。

    公共口令（``member=None``）与普通队员码都算普通队员：403 ``FORBIDDEN``。
    管理员沿用 ``data/identities.json`` 里 ``key="admin"`` 的登录码，不另设口令。
    """
    member = current_member(request)
    if member is None or member.get("key") != "admin":
        raise ApiError(403, "FORBIDDEN", "需要管理员权限")
    return member


# 在线表单编辑器（docs/03 §13.1）：editor 与 admin 都可用；普通队员/公共口令 403。
EDITOR_KEYS = frozenset({"editor", "admin"})


def require_editor(request: Request) -> dict[str, str]:
    """表单编辑器守卫：``member.key ∈ {"editor","admin"}`` 才放行。

    未登录/令牌失效由 AuthMiddleware 先拦成 401；已登录但不是 editor/admin
    （含公共口令登录的 ``member=None``、普通队员码）一律 403 ``FORBIDDEN``。
    ``editor`` 身份仍不能进 ``/api/admin/*``（``require_admin`` 只认 admin）。
    """
    member = current_member(request)
    if member is None or member.get("key") not in EDITOR_KEYS:
        raise ApiError(403, "FORBIDDEN", "需要表单编辑权限")
    return member


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖：每个请求一条短连接，请求结束即关。"""
    ctx = get_ctx(request)
    with connection(ctx.db_file) as conn:
        yield conn


def check_team_key_format(team_key: str) -> str:
    key = (team_key or "").strip()
    if not TEAM_KEY_RE.match(key):
        raise ApiError(
            400,
            "TEAM_KEY_INVALID",
            f"队号必须是 4~5 位数字（收到 {team_key!r}），例如 19725",
            "team_key",
        )
    return key


def require_team(conn: sqlite3.Connection, team_key: str) -> sqlite3.Row:
    key = check_team_key_format(team_key)
    row = conn.execute("SELECT * FROM team WHERE team_key = ?", (key,)).fetchone()
    if row is None:
        raise ApiError(
            404,
            "TEAM_NOT_FOUND",
            f"队号 {key} 不在队伍库里。请先在 /admin 导入队伍 CSV，或检查是否输错",
            "team_key",
        )
    return row


def page_bounds(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(int(limit or 50), MAX_PAGE_LIMIT)), max(0, int(offset or 0))


def _etag_for(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return '"' + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32] + '"'


def json_with_etag(request: Request, payload: Any, *, extra_headers: dict[str, str] | None = None) -> Response:
    """带 ETag 的 JSON 响应；命中 If-None-Match 返回 304（D-100：轮询省流量）。"""
    etag = _etag_for(payload)
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if extra_headers:
        headers.update(extra_headers)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return JSONResponse(content=payload, headers=headers)


def now_local() -> str:
    from ..core.timeutil import local_iso_now

    return local_iso_now()
