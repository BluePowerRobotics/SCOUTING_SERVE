"""GET /api/config/forms、GET /api/members（契约 §1）。

forms.json 是字段唯一真相源，后端只做校验与下发；前端不得硬编码字段。
两个接口都带 ETag：手机轮询时命中 304 就不重传（D-100）。
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response

from .deps import get_ctx, json_with_etag

router = APIRouter(prefix="/api", tags=["config"])


@router.get("/config/forms")
def get_forms(request: Request) -> Response:
    ctx = get_ctx(request)
    # _comment 等编辑注释不下发（不是契约字段）
    return json_with_etag(request, ctx.config.public_forms_doc())


@router.get("/config/reports")
def get_reports(request: Request) -> Response:
    """报告配置（docs/03 §14.5）：登录可读；不含顶层 _comment；ETag/304 同 forms。"""
    ctx = get_ctx(request)
    return json_with_etag(request, ctx.reports.public_doc())


@router.get("/members")
def get_members(request: Request) -> Response:
    ctx = get_ctx(request)
    return json_with_etag(request, {"members": ctx.config.members})
