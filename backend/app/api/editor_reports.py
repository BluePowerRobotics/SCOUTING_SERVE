"""报告编辑器端点（docs/03 §14 / docs/30 / docs/decisions/08）。

全部端点只允许 ``editor`` / ``admin`` 身份（``require_editor``）；未登录仍由
``AuthMiddleware`` 拦成 401。业务逻辑在 ``app/core/reports_editor.py``，报告计算在
``app/core/report_engine.py``，本文件只做 HTTP 形状校验与依赖注入：

- ``POST /api/editor/reports/{report_type}/preview``   本地草稿只读预览
- ``POST /api/editor/reports/{report_type}/sync``      发布该报告草稿
- ``GET  /api/editor/reports/{report_type}/history``   发布历史（``limit`` 1–100，缺省 20）
- ``POST /api/editor/reports/{report_type}/restore``   恢复上一版（请求体可空）

错误码：``REPORT_TYPE_INVALID``（仅允许 overview / tactic）、``REPORT_CONFIG_INVALID``
（带顶层 ``errors: string[]``）、``VALIDATION_ERROR``（请求形状）、
``NO_PREVIOUS_VERSION``、``NOT_FOUND``（预览指定场次不存在）、``FORBIDDEN``（非 editor/admin）。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Body, Depends, Query

from ..core import reports_editor
from ..core.errors import ApiError
from ..state import AppState
from . import reports as reports_api
from .deps import get_ctx, get_db, require_editor

router = APIRouter(
    prefix="/api/editor",
    tags=["editor-reports"],
    dependencies=[Depends(require_editor)],
)


def _saved_by(member: dict[str, str]) -> str:
    """发布历史里的操作人：登录身份显示名（如「表单编辑」「管理员」）。"""
    return member.get("name") or member.get("key") or "unknown"


@router.post("/reports/{report_type}/preview")
def preview(
    report_type: str,
    body: Any = Body(default=None),
    ctx: AppState = Depends(get_ctx),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    reports_editor.ensure_report_type(report_type)
    normalized, _raw = reports_editor.validate_draft_report(report_type, body)
    warnings = reports_editor.report_warnings(report_type, normalized, ctx.config)
    data = body if isinstance(body, dict) else {}
    if report_type == "overview":
        # 总览：忽略 match_label（可接受不报错）；category 可选，缺省 all。
        category = data.get("category")
        if category not in ("ally", "rival", "all"):
            category = "all"
        return reports_api.build_overview_payload(
            conn,
            category=category,
            match_label=None,
            store=ctx.config,
            report=normalized,
            report_ver=None,
            preview=True,
            warnings=warnings,
        )
    match_label = data.get("match_label")
    if match_label is not None and not isinstance(match_label, str):
        raise ApiError(400, "VALIDATION_ERROR", "match_label 必须是字符串", "match_label")
    return reports_api.build_tactic_payload(
        conn,
        match_label=match_label or None,
        store=ctx.config,
        report=normalized,
        report_ver=None,
        preview=True,
        warnings=warnings,
    )


@router.post("/reports/{report_type}/sync")
def sync(
    report_type: str,
    body: Any = Body(default=None),
    ctx: AppState = Depends(get_ctx),
    member: dict[str, str] = Depends(require_editor),
) -> dict[str, Any]:
    reports_editor.ensure_report_type(report_type)
    return reports_editor.sync_report(
        ctx.reports, ctx.config, report_type, body, _saved_by(member)
    )


@router.get("/reports/{report_type}/history")
def history(
    report_type: str,
    limit: int = Query(
        default=reports_editor.DEFAULT_HISTORY_LIMIT,
        ge=1,
        le=reports_editor.MAX_HISTORY_LIMIT,
    ),
    ctx: AppState = Depends(get_ctx),
) -> dict[str, Any]:
    reports_editor.ensure_report_type(report_type)
    return reports_editor.history_payload(ctx.reports, report_type, limit)


@router.post("/reports/{report_type}/restore")
def restore(
    report_type: str,
    _body: Any = Body(default=None),
    ctx: AppState = Depends(get_ctx),
    member: dict[str, str] = Depends(require_editor),
) -> dict[str, Any]:
    reports_editor.ensure_report_type(report_type)
    # 契约 §14.9：请求体可空 {}，不接受指定历史 id（即使带了 id 也不参与选择）
    if _body is not None and not isinstance(_body, dict):
        raise ApiError(400, "VALIDATION_ERROR", "请求体必须是 JSON 对象（可空 {}）")
    return reports_editor.restore_previous_report(
        ctx.reports, ctx.config, report_type, _saved_by(member)
    )
