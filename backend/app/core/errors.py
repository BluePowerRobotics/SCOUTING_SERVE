"""统一错误响应（docs/03-接口契约.md §0）。

响应体恒为::

    {"error": {"code": "<机器码>", "message": "<中文可读>", "field": "<可选>"}}

契约列出的 7 个机器码：TEAM_NOT_FOUND / TEAM_KEY_INVALID / OUT_OF_RANGE /
TOO_MANY_IMAGES / PAYLOAD_UNKNOWN_FIELD / MEDIA_TOO_LARGE / UNSUPPORTED_MIME。
契约没覆盖到的场景另加机器码（不改变既有语义）：VALIDATION_ERROR、
FORM_TYPE_INVALID、RESPONSE_NOT_FOUND、MATCH_NOT_FOUND、CONFIG_INVALID、
CSV_INVALID、IMAGE_INVALID、BACKUP_FAILED、NOT_FOUND。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    """业务错误。由异常处理器统一转成契约错误体。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        field: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.field = field
        self.extra = extra or {}


def error_body(code: str, message: str, field: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    if field is not None:
        body["error"]["field"] = field
    return body


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:  # noqa: ANN001
        body = error_body(exc.code, exc.message, exc.field)
        for key, value in exc.extra.items():
            # 附加信息（如校验失败明细）放在顶层，不污染 error 对象
            body.setdefault(key, value)
        return JSONResponse(status_code=exc.status_code, content=body)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = [str(x) for x in first.get("loc", []) if x not in ("body", "query", "path")]
        field = ".".join(loc) or None
        return JSONResponse(
            status_code=400,
            content=error_body(
                "VALIDATION_ERROR",
                f"请求参数不合法：{first.get('msg', '无法解析')}",
                field,
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(
            exc.status_code, "HTTP_ERROR"
        )
        message = exc.detail if isinstance(exc.detail, str) else "请求失败"
        return JSONResponse(status_code=exc.status_code, content=error_body(code, message))
