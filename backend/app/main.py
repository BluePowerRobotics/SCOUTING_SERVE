"""FastAPI 入口（契约 §0~§8）。

启动顺序（每一步失败都要拒绝启动并说清原因，现场不能带病上场）：

1. 解析路径 → 创建 data/ uploads/ backups/ logs/，把**绝对路径**打在第一行日志里；
2. 载入并校验 forms.json / members.json（失败即停，旧服务还能用）；
3. 打开 SQLite：建表、种子配置、能力自检（json1 / WAL / VACUUM INTO）；
4. 组装 ``app.state.ctx``（其中 ``config`` 可被 /api/admin/reload-config 原地替换）。

托管：``/uploads/*`` → 运行时图片目录；``/`` → frontend/dist（存在才挂）。
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import API_VERSION
from .api import admin as admin_api
from .api import auth as auth_api
from .api import ( 
    config_api,
    editor as editor_api,
    editor_reports,
    export_api,
    health,
    images,
    matches,
    memos,
    reports,
    responses,
    teams,
)
from .api import settings as settings_api
from .core.config_store import ConfigError, ConfigStore
from .core.errors import error_body, install_error_handlers
from .core.logging_setup import configure_logging, log_event
from .core.report_store import ReportStore
from .core.middleware import (
    AuthMiddleware,
    BodyLimitMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)
from .core.timeutil import local_iso_now
from .db.connection import connection
from .db.schema import SCHEMA_VER, init_db, read_app_config
from .paths import db_path, ensure_runtime_dirs, frontend_dist, uploads_dir
from .state import AppState

# A1（D-123）：生产语义是默认值，dev 必须显式 APP_ENV=dev——手敲命令不能把
# CORS 通配和 /docs 带回公网。
DEFAULT_ENV = "prod"


class _BenignDisconnectFilter(logging.Filter):
    """客户端超时断连不是服务端故障：WinError 10054（连接被重置）不进日志。

    压力测试里 2 秒超时的客户端会留下一行 ConnectionResetError 回调栈，
    信息量低还容易被误判成「服务端崩了」，这里按 D-112 统一滤掉。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        if not isinstance(exc, ConnectionResetError):
            return True
        return 10054 not in (getattr(exc, "winerror", None), getattr(exc, "errno", None))


def install_log_filters() -> None:
    """把良性断连从 asyncio / uvicorn 日志里滤掉（幂等：重复调用不会叠加过滤器）。"""
    for name in ("asyncio", "uvicorn.error"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, _BenignDisconnectFilter) for item in logger.filters):
            logger.addFilter(_BenignDisconnectFilter())


install_log_filters()


def _resolve_env() -> str:
    raw = (os.environ.get("APP_ENV") or DEFAULT_ENV).strip().lower()
    return raw if raw in ("prod", "dev") else DEFAULT_ENV


def _capability_problems(capability: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if not capability.get("json1"):
        problems.append("SQLite 缺少 json1 扩展（payload 无法校验/查询）")
    if not capability.get("wal"):
        problems.append(f"SQLite 未启用 WAL（journal_mode={capability.get('journal_mode')!r}）")
    if not capability.get("vacuum_into"):
        problems.append("SQLite 不支持 VACUUM INTO（备份会失败）")
    return problems


def _banner(ctx: AppState) -> list[str]:
    lines = [
        f"[startup] SCOUTING_SERVE API v{API_VERSION} env={ctx.env} started_at={ctx.started_at}",
        f"[startup] db       = {ctx.db_file}",
        f"[startup] media    = {ctx.uploads}",
        f"[startup] backup   = {ctx.backups}",
        f"[startup] logs     = {ctx.log_file}",
        f"[startup] config   = {ctx.config.directory}（config_ver={ctx.config.config_ver}，"
        f"forms={len(ctx.config.forms)}，fields="
        f"{sum(len(f.get('fields', [])) for f in ctx.config.forms.values())}）",
        f"[startup] sqlite   = {ctx.capability.get('sqlite_version')} "
        f"json1={ctx.capability.get('json1')} wal={ctx.capability.get('wal')} "
        f"vacuum_into={ctx.capability.get('vacuum_into')}",
    ]
    return lines


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    env = _resolve_env()
    try:
        dirs = ensure_runtime_dirs()
    except RuntimeError as exc:  # 目录建不出来，直接拒绝启动
        raise RuntimeError(str(exc)) from exc

    log_file = configure_logging(dirs["logs"])
    logger = logging.getLogger("scouting")
    log_event("boot", env=env, pid=os.getpid())

    store = ConfigStore()
    try:
        store.load()
    except ConfigError as exc:
        logger.error("配置校验失败，拒绝启动：%s", "；".join(exc.errors))
        raise RuntimeError("配置校验失败，拒绝启动：" + "；".join(exc.errors)) from exc

    report_store = ReportStore()
    try:
        report_store.load()
    except ConfigError as exc:
        logger.error("报告配置校验失败，拒绝启动：%s", "；".join(exc.errors))
        raise RuntimeError("报告配置校验失败，拒绝启动：" + "；".join(exc.errors)) from exc

    db_file = db_path()
    with connection(db_file) as conn:
        capability = init_db(conn, store.config_ver)
        cfg = read_app_config(conn)

    problems = _capability_problems(capability)
    if problems:
        message = "SQLite 能力自检不合格，拒绝启动：" + "；".join(problems)
        logger.error(message)
        raise RuntimeError(message)

    app.state.ctx = AppState(
        config=store,
        reports=report_store,
        capability=capability,
        env=env,
        db_file=db_file,
        uploads=dirs["media"],
        backups=dirs["backup"],
        log_file=log_file,
        started_at=local_iso_now(),
    )

    for line in _banner(app.state.ctx):
        print(line, flush=True)
        logger.info(line)
    log_event(
        "startup",
        env=env,
        db=str(db_file),
        media=str(dirs["media"]),
        backup=str(dirs["backup"]),
        logs=str(dirs["logs"]),
        schema_ver=int(cfg.get("schema_ver") or SCHEMA_VER),
        config_ver=store.config_ver,
    )

    try:
        yield
    finally:
        log_event("shutdown", env=env)


class SPAStaticFiles(StaticFiles):
    """托管 frontend/dist；找不到的 GET（非 /api/）回落到 index.html，前端路由才不会 404。

    ``hidden`` 里的路径（生产模式下的 /docs、/redoc、/openapi.json）必须真的 404，
    不能再被 SPA 回落成 index.html——否则扫描器虽然拿不到 schema，仍会看到 "200 有东西"，
    而用户按文档验证时会被误导（A1/D-146）。
    """

    def __init__(self, *args, hidden: Iterable[str] = (), **kwargs):  # type: ignore[no-untyped-def]
        super().__init__(*args, **kwargs)
        self._hidden = {item.replace("\\", "/").strip("/") for item in hidden}

    async def get_response(self, path: str, scope):  # type: ignore[no-untyped-def]
        # Windows 下 StaticFiles.get_path() 会把分隔符换成反斜杠，先统一再比对。
        if path.replace("\\", "/").strip("/") in self._hidden:
            raise StarletteHTTPException(status_code=404, detail="接口文档在生产模式已关闭")
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
            return self._fallback(path)
        if response.status_code == 404:
            return self._fallback(path)
        return response

    def _fallback(self, path: str):
        normalized = path.replace("\\", "/").strip("/")
        if normalized.startswith(("api/", "uploads/")) or normalized in ("api", "uploads"):
            raise StarletteHTTPException(status_code=404, detail="接口不存在")
        index = Path(self.directory) / "index.html"
        if index.exists():
            return FileResponse(index, headers={"Cache-Control": "no-store"})
        raise StarletteHTTPException(status_code=404, detail="前端尚未构建（frontend/dist 不存在）")


class _UploadsStaticFiles(StaticFiles):
    """现场照片直出（A9/A10）：文件名是 uuid，不可枚举；显式长缓存 + 禁收录。

    用户批准图片不做鉴权（"保证流畅看图即可"），所以这里只加两件事：
    让浏览器缓存一年（比赛现场加载快），以及告诉搜索引擎别收录。
    """

    async def get_response(self, path: str, scope):  # type: ignore[no-untyped-def]
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def create_app() -> FastAPI:
    env = _resolve_env()
    production = env != "dev"
    app = FastAPI(
        title="SCOUTING_SERVE API",
        version=API_VERSION,
        description=(
            "FTC 赛场情报系统后端。字段真相源是 backend/config/forms.json，"
            "本服务只做校验、落库、聚合与导出。"
        ),
        lifespan=lifespan,
        # A1：生产不暴露可交互文档与 OpenAPI 描述（那是扫描器的字段地图）。
        # dev 保留，本机自查接口仍可用。
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
    )
    install_error_handlers(app)

    # 中间件按「从内到外」添加（Starlette 后加的在外层）：
    # 应用 ← 限流 ← 鉴权 ← 体积上限 ← 安全头 ← CORS(dev) ← gzip
    # gzip 放在最外层：JSON/静态资源在出网前就压掉，慢上行（手机热点）能省 70%+ 流量。
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(AuthMiddleware)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=500)

    if env == "dev":
        # 生产由后端托管前端（同源），不需要 CORS；本地 Vite 5173 才放开
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["ETag", "X-Row-Count"],
            max_age=600,
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:  # noqa: ANN001
        log_event(
            "unhandled_exception",
            path=str(request.url.path),
            method=request.method,
            error=f"{exc.__class__.__name__}: {exc}",
        )
        return JSONResponse(
            status_code=500,
            content=error_body(
                "INTERNAL_ERROR",
                "服务器内部错误。请把 logs/app-YYYYMMDD.log 最后几行发给技术同学；"
                "重新提交不会丢数据（payload 未经确认不会入库）。",
            ),
        )

    # 契约 §0~§7 的路由（顺序只影响 /api 前缀内的匹配，互不遮蔽）
    app.include_router(auth_api.router)
    app.include_router(health.router)
    app.include_router(config_api.router)
    app.include_router(settings_api.router)
    app.include_router(teams.router)
    app.include_router(matches.router)
    app.include_router(memos.router)
    app.include_router(responses.router)
    app.include_router(images.router)
    app.include_router(reports.router)
    app.include_router(export_api.router)
    app.include_router(admin_api.router)
    app.include_router(editor_api.router)
    app.include_router(editor_reports.router)

    @app.get("/robots.txt", include_in_schema=False)
    def robots() -> PlainTextResponse:
        return PlainTextResponse("User-agent: *\nDisallow: /\n")

    # 未知的 /api/* 必须在 SPA 回落到 index.html 之前拦下，否则前端会拿到 200 的 HTML
    @app.api_route(
        "/api/{rest:path}",
        methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS", "HEAD"],
        include_in_schema=False,
    )
    def api_not_found(rest: str) -> JSONResponse:
        return JSONResponse(status_code=404, content=error_body("NOT_FOUND", f"接口不存在：/api/{rest}"))

    # 图片：运行时目录，按 /uploads/<YYYYMM>/<uuid>.jpg 直出
    media_dir = uploads_dir()
    media_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/uploads", _UploadsStaticFiles(directory=str(media_dir), check_dir=False), name="uploads")

    dist = frontend_dist()
    if dist.exists() and (dist / "index.html").exists():
        hidden_docs = {"docs", "docs/oauth2-redirect", "redoc", "openapi.json"} if production else ()
        app.mount(
            "/",
            SPAStaticFiles(directory=str(dist), html=True, hidden=hidden_docs),
            name="frontend",
        )
        print(f"[startup] frontend = {dist}（已托管静态文件）", flush=True)
    else:
        print(f"[startup] frontend = {dist}（不存在，只提供 API；前端构建后重启即可）", flush=True)

        @app.get("/{full_path:path}", include_in_schema=False)
        def frontend_missing(full_path: str) -> JSONResponse:  # noqa: ARG001
            return JSONResponse(
                status_code=404,
                content={
                    "error": {
                        "code": "NOT_FOUND",
                        "message": "前端尚未构建：在 frontend/ 执行 npm run build 后重启后端。API 在 /api/* 均可用。",
                    }
                },
            )

    return app


app = create_app()
