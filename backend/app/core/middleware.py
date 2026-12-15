"""HTTP 中间件（A2 / A4 / A6 + 登录鉴权 D-122）。

从外到内：CORS → 安全响应头 → 请求体上限 → 鉴权 → 限流 → 应用。

- **体积上限在鉴权前**：GB 级匿名请求连 body 都不用读，直接 413；
- **鉴权在限流前**：未登录请求不消耗限流额度，不会把正常用户挤出配额；
- **安全头在最外**：401 / 413 / 429 也带 ``no-store`` 与 ``nosniff``。

（Starlette 里后加的中间件在外层；main.py 的添加顺序与之相反，见那里的注释。）
"""

from __future__ import annotations

import json
import re

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import auth as auth_mod
from .ratelimit import LIMITER, client_ip

BODY_LIMIT_DEFAULT = 12 * 1024 * 1024
BODY_LIMIT_UPLOAD = 64 * 1024 * 1024
UPLOAD_PATH_RE = re.compile(r"^/api/responses/\d+/images$")

PUBLIC_API_PATHS = {"/api/health", "/api/auth/login"}
DOC_PATHS = {"/docs", "/redoc", "/openapi.json"}


async def _send_json(
    send: Send,
    status: int,
    body: dict[str, object],
    extra_headers: dict[str, str] | None = None,
) -> None:
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(payload)).encode("ascii")),
    ]
    for key, value in (extra_headers or {}).items():
        headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def _bearer_token(scope: Scope) -> str | None:
    raw = _header(scope, b"authorization")
    if not raw:
        return None
    scheme, _, token = raw.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token.strip()


class SecurityHeadersMiddleware:
    """安全响应头 + 接口禁缓存（A6）。HSTS 只在真的走 HTTPS 时加。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        proto = scope.get("scheme", "http")
        forwarded = _header(scope, b"x-forwarded-proto")
        if forwarded:
            proto = forwarded.split(",")[0].strip()

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {key.lower() for key, _ in headers}

                def add(name: str, value: str) -> None:
                    raw = name.encode("ascii")
                    if raw not in present:
                        headers.append((raw, value.encode("ascii")))
                        present.add(raw)

                add("x-content-type-options", "nosniff")
                add("x-frame-options", "DENY")
                add("referrer-policy", "no-referrer")
                add("permissions-policy", "camera=(), microphone=(), geolocation=()")
                add("content-security-policy", "frame-ancestors 'none'")
                add("x-xss-protection", "0")
                if proto == "https":
                    add("strict-transport-security", "max-age=15552000")
                if str(scope.get("path", "")).startswith("/api/"):
                    add("cache-control", "no-store")
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


class BodyLimitMiddleware:
    """请求体上限（A2）：默认 12MB，图片上传 64MB（5 张 ×10MB + multipart 开销）。

    只认 ``Content-Length``；浏览器 fetch / curl 都会带。没有长度的 chunked
    请求交给 uvicorn 自己限制，WSGI 层不再猜测。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        limit = BODY_LIMIT_UPLOAD if UPLOAD_PATH_RE.match(path) else BODY_LIMIT_DEFAULT
        raw = _header(scope, b"content-length")
        if raw:
            try:
                length = int(raw)
            except ValueError:
                length = 0
            if length > limit:
                await _send_json(
                    send,
                    413,
                    {
                        "error": {
                            "code": "PAYLOAD_TOO_LARGE",
                            "message": f"请求体超过上限（{limit // (1024 * 1024)}MB），请压缩或拆开再传",
                        }
                    },
                )
                return
        await self.app(scope, receive, send)


class AuthMiddleware:
    """登录鉴权（D-122）：``/api/*`` 除健康检查与登录外，必须带有效 Bearer 令牌。

    ``/uploads/*``、``/``（前端静态文件）、``/robots.txt`` 保持公开：
    静态产物本来就在公开仓库里，图片靠 32 位 uuid 不可猜（用户裁决：不保护图片、
    保证流畅看图）。文档站点只在 dev 存在，prod 直接 404。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        if path in PUBLIC_API_PATHS or path in DOC_PATHS or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        valid = auth_mod.TOKENS.is_valid(_bearer_token(scope))
        if valid is None:
            await _send_json(
                send,
                401,
                {
                    "error": {
                        "code": "UNAUTHORIZED",
                        "message": "请先登录：口令可能已更换，或会话已超过 1 小时",
                    }
                },
                {"www-authenticate": "Bearer"},
            )
            return

        expires, member = valid
        state = scope.setdefault("state", {})
        state["auth_expires_at"] = expires
        state["auth_member"] = member
        await self.app(scope, receive, send)


def _bucket_for(method: str, path: str) -> tuple[str, int, float] | None:
    """按接口危险程度分桶（A4 阈值表）；登录在 handler 里按“失败次数”限，这里跳过。"""
    if path == "/api/auth/login":
        return None
    if path.startswith("/api/admin/"):
        # 管理员后台（2026-12-15）一次操作会连发多个请求（名单/填写日志/裁决/备份），
        # 旧的 5 次/分钟会把正常后台操作直接锁死；60 次/60 秒够翻页与连点，
        # 且后台本身另有 admin 身份守卫，不靠限流当权限。
        return "admin", 60, 60.0
    if path.startswith("/api/export/"):
        return "export", 3, 60.0
    if path in ("/api/teams/import", "/api/matches/import"):
        return "import", 5, 60.0
    if method == "POST" and path.endswith("/images"):
        return "upload", 20, 60.0
    if method in ("POST", "PATCH", "PUT", "DELETE"):
        return "write", 120, 60.0
    return "read", 240, 60.0


class RateLimitMiddleware:
    """进程内限流（A4）：场馆 Wi-Fi 下全场可能同一个出口 IP，写接口阈值给足。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        if not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return
        bucket = _bucket_for(str(scope.get("method", "GET")), path)
        if bucket is None:
            await self.app(scope, receive, send)
            return

        name, limit, window = bucket
        ip = client_ip(Request(scope))
        allowed, retry = LIMITER.hit(f"{name}:{ip}", limit, window)
        if not allowed:
            await _send_json(
                send,
                429,
                {
                    "error": {
                        "code": "RATE_LIMITED",
                        "message": f"操作太频繁，请 {retry} 秒后再试",
                    }
                },
                {"retry-after": str(retry)},
            )
            return
        await self.app(scope, receive, send)
