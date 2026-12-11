"""登录接口（D-122 / D-154）。

一个输入框，两种身份：

1. **公共口令** → 令牌不带身份，前端继续「自己选名字」（管理员、临时用户）；
2. **队员码** → 令牌绑定该队员，首页「我是」固定，提交人由服务端写死。

流程：前端在 HTTPS 上把口令/码 POST 到这里（本身不落任何存储）→ 服务端校验后返回
随机令牌 + 到期时间 → 之后所有 ``/api/*`` 请求带 ``Authorization: Bearer <token>``；
到期或服务端重启后令牌失效，前端收到 401 自动弹回口令框。

失败限频：同一 IP 每分钟最多错 10 次，防在线猜口令/猜码；成功即清零。
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..core import auth as auth_mod
from ..core import identities as identities_mod
from ..core.errors import ApiError
from ..core.logging_setup import log_event
from ..core.ratelimit import LIMITER, client_ip

router = APIRouter(prefix="/api/auth", tags=["auth"])

LOGIN_FAIL_LIMIT = 10
LOGIN_FAIL_WINDOW = 60.0


class LoginBody(BaseModel):
    # 口令/队员码不进日志、不进错误信息；长度上限防止拿超长串消耗 scrypt
    password: str = Field(min_length=1, max_length=auth_mod.MAX_PASSWORD_LEN)


def bearer_token(request: Request) -> str | None:
    raw = request.headers.get("authorization") or ""
    scheme, _, token = raw.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


@router.post("/login")
def login(body: LoginBody, request: Request) -> dict[str, object]:
    ip = client_ip(request)
    fail_key = f"login-fail:{ip}"

    blocked, retry = LIMITER.blocked(fail_key, LOGIN_FAIL_LIMIT, LOGIN_FAIL_WINDOW)
    if blocked:
        raise ApiError(
            429,
            "AUTH_RATE_LIMITED",
            f"口令错误次数太多，请 {retry} 秒后再试",
            extra={"retry_after": retry},
        )

    record = auth_mod.load_record()
    # 先按公共口令校验（scrypt 较慢，命中即结束）；不中再按队员码精确匹配。
    # 顺序固定，避免"队员码恰好等于公共口令"时身份摇摆。
    member: dict[str, str] | None = None
    ok = auth_mod.verify_password(body.password, record)
    if not ok:
        member = identities_mod.match_code(body.password)
        ok = member is not None

    if not ok:
        if record is None:
            raise ApiError(
                503,
                "AUTH_NOT_CONFIGURED",
                "服务器还没有设置登录口令。请服务器主人运行 scripts\\set-password.bat"
                "（或 python scripts/set-password.py）设置后重试。",
            )
        LIMITER.hit(fail_key, LOGIN_FAIL_LIMIT, LOGIN_FAIL_WINDOW)
        log_event("login_failed", ip=ip)
        blocked, retry = LIMITER.blocked(fail_key, LOGIN_FAIL_LIMIT, LOGIN_FAIL_WINDOW)
        if blocked:
            raise ApiError(
                429,
                "AUTH_RATE_LIMITED",
                f"口令错误次数太多，请 {retry} 秒后再试",
                extra={"retry_after": retry},
            )
        raise ApiError(401, "AUTH_INVALID_PASSWORD", "口令或队员码不正确，请重试")

    LIMITER.clear(fail_key)
    token, expires_at = auth_mod.TOKENS.issue(member)
    log_event(
        "login_ok",
        ip=ip,
        ttl=auth_mod.SESSION_TTL_SECONDS,
        member=(member or {}).get("key"),
    )
    return {
        "token": token,
        "expires_at": auth_mod.utc_iso(expires_at),
        "expires_in": auth_mod.SESSION_TTL_SECONDS,
        "member": member,
    }


@router.post("/logout")
def logout(request: Request) -> dict[str, bool]:
    auth_mod.TOKENS.revoke(bearer_token(request))
    return {"ok": True}


@router.get("/session")
def session(request: Request) -> dict[str, object]:
    expires_at = getattr(request.state, "auth_expires_at", None)
    member = getattr(request.state, "auth_member", None)
    if expires_at is None:
        valid = auth_mod.TOKENS.is_valid(bearer_token(request))
        if valid is None:
            raise ApiError(401, "UNAUTHORIZED", "会话已过期，请重新输入口令")
        expires_at, member = valid
    return {
        "expires_at": auth_mod.utc_iso(expires_at),
        "expires_in": auth_mod.expires_in_seconds(expires_at),
        "member": member,
    }
