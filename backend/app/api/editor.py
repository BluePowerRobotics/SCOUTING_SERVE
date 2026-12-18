"""在线表单编辑器端点（docs/03 §13 / docs/29 / docs/decisions/07）。

全部端点只允许 ``editor`` / ``admin`` 身份（``require_editor``）；未登录仍由
``AuthMiddleware`` 拦成 401。业务逻辑在 ``app/core/forms_editor.py``，本文件只做
HTTP 形状校验与依赖注入：

- ``GET  /api/editor/forms/{form_type}/field-keys``   当前 key + 历史 key
- ``POST /api/editor/forms/{form_type}/sync``         发布该表草稿 fields
- ``GET  /api/editor/forms/{form_type}/history``      发布历史（``limit`` 1–100，缺省 20）
- ``POST /api/editor/forms/{form_type}/restore``      恢复上一版（请求体可空）
- ``POST /api/editor/forms/{form_type}/dry-run``      预览测试提交（不写库）

错误码：``FORM_TYPE_INVALID``（仅允许 on_field / off_field）、``CONFIG_INVALID``
（带顶层 ``errors: string[]``）、``VALIDATION_ERROR``（请求形状）、
``NO_PREVIOUS_VERSION``、``DB_UNAVAILABLE``（dry-run 只读探测失败）、
``FORBIDDEN``（非 editor/admin）。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Body, Depends, Query

from ..core import forms_editor
from ..core.errors import ApiError
from ..state import AppState
from .deps import get_ctx, get_db, require_editor

router = APIRouter(
    prefix="/api/editor",
    tags=["editor"],
    dependencies=[Depends(require_editor)],
)


def _saved_by(member: dict[str, str]) -> str:
    """发布历史里的操作人：登录身份显示名（如「表单编辑」「管理员」）。"""
    return member.get("name") or member.get("key") or "unknown"


def _require_object_body(body: Any, what: str = "请求体") -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ApiError(400, "VALIDATION_ERROR", f"{what}必须是 JSON 对象")
    return body


@router.get("/forms/{form_type}/field-keys")
def field_keys(
    form_type: str,
    ctx: AppState = Depends(get_ctx),
) -> dict[str, Any]:
    forms_editor.ensure_editor_form_type(form_type)
    return forms_editor.field_keys_payload(ctx.config, form_type, ctx.db_file)


@router.post("/forms/{form_type}/sync")
def sync_fields(
    form_type: str,
    body: Any = Body(...),
    ctx: AppState = Depends(get_ctx),
    conn: sqlite3.Connection = Depends(get_db),
    member: dict[str, str] = Depends(require_editor),
) -> dict[str, Any]:
    forms_editor.ensure_editor_form_type(form_type)
    data = _require_object_body(body)
    fields = data.get("fields")
    forms_editor.require_fields_array(fields)
    return forms_editor.sync_form_fields(
        ctx.config,
        conn,
        ctx.db_file,
        form_type,
        fields,
        _saved_by(member),
    )


@router.get("/forms/{form_type}/history")
def history(
    form_type: str,
    limit: int = Query(
        default=forms_editor.DEFAULT_HISTORY_LIMIT,
        ge=1,
        le=forms_editor.MAX_HISTORY_LIMIT,
    ),
    ctx: AppState = Depends(get_ctx),
) -> dict[str, Any]:
    forms_editor.ensure_editor_form_type(form_type)
    return forms_editor.history_payload(ctx.config, form_type, limit)


@router.post("/forms/{form_type}/restore")
def restore(
    form_type: str,
    _body: Any = Body(default=None),
    ctx: AppState = Depends(get_ctx),
    conn: sqlite3.Connection = Depends(get_db),
    member: dict[str, str] = Depends(require_editor),
) -> dict[str, Any]:
    forms_editor.ensure_editor_form_type(form_type)
    # 契约 §13.6：请求体可空 {}，不接受指定历史 id（即使带了 id 也不参与选择）
    if _body is not None and not isinstance(_body, dict):
        raise ApiError(400, "VALIDATION_ERROR", "请求体必须是 JSON 对象（可空 {}）")
    return forms_editor.restore_previous_fields(
        ctx.config,
        conn,
        ctx.db_file,
        form_type,
        _saved_by(member),
    )


@router.post("/forms/{form_type}/dry-run")
def dry_run(
    form_type: str,
    body: Any = Body(...),
    ctx: AppState = Depends(get_ctx),
) -> dict[str, Any]:
    forms_editor.ensure_editor_form_type(form_type)
    data = _require_object_body(body)
    fields = data.get("fields")
    if not isinstance(fields, list):
        raise ApiError(400, "VALIDATION_ERROR", "fields 必填且必须是字段定义数组", "fields")
    if "payload" not in data or not isinstance(data.get("payload"), dict):
        raise ApiError(400, "VALIDATION_ERROR", "payload 必填且必须是 JSON 对象", "payload")
    field_notes = data.get("field_notes")
    if field_notes is not None and not isinstance(field_notes, dict):
        raise ApiError(400, "VALIDATION_ERROR", "field_notes 必须是 JSON 对象", "field_notes")
    return forms_editor.dry_run_fields(
        ctx.config,
        form_type,
        fields,
        data["payload"],
        field_notes,
        ctx.db_file,
    )
