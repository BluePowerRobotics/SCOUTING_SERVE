"""登录口令与会话令牌（D-122 / A1 / A4）的契约测试。"""

from __future__ import annotations

from app.core import auth as auth_mod
from app.core.ratelimit import SlidingWindowLimiter

# 与 tests/conftest.py 的 TEST_PASSWORD 保持一致（tests/ 不是包，避免跨模块 import）
TEST_PASSWORD = "test-pass-19725"


def test_health_is_public(unauth_client):
    resp = unauth_client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_api_requires_token(unauth_client):
    resp = unauth_client.get("/api/teams")
    assert resp.status_code == 401
    body = resp.json()
    assert body["error"]["code"] == "UNAUTHORIZED"
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_login_success_and_session(unauth_client):
    resp = unauth_client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["token"]) >= 32
    assert body["expires_in"] == auth_mod.SESSION_TTL_SECONDS
    assert body["expires_at"].endswith("Z")

    session = unauth_client.get(
        "/api/auth/session", headers={"Authorization": f"Bearer {body['token']}"}
    )
    assert session.status_code == 200
    assert 0 < session.json()["expires_in"] <= auth_mod.SESSION_TTL_SECONDS


def test_login_wrong_password(unauth_client):
    resp = unauth_client.post("/api/auth/login", json={"password": "wrong-pass"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "AUTH_INVALID_PASSWORD"


def test_login_rate_limited(unauth_client):
    for _ in range(10):
        unauth_client.post("/api/auth/login", json={"password": "wrong-pass"})
    blocked = unauth_client.post("/api/auth/login", json={"password": "wrong-pass"})
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "AUTH_RATE_LIMITED"
    # 被锁之后即使口令正确也不放行（否则限频只挡错口令，挡不住猜）
    still_blocked = unauth_client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert still_blocked.status_code == 429


def test_auth_not_configured(unauth_client, auth_setup):
    (auth_setup / "data" / "auth.json").unlink()
    resp = unauth_client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "AUTH_NOT_CONFIGURED"


def test_logout_invalidates_token(unauth_client):
    token = unauth_client.post("/api/auth/login", json={"password": TEST_PASSWORD}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert unauth_client.get("/api/teams", headers=headers).status_code == 200
    assert unauth_client.post("/api/auth/logout", headers=headers).status_code == 200
    assert unauth_client.get("/api/teams", headers=headers).status_code == 401


def test_token_expires():
    store = auth_mod.TokenStore(ttl_seconds=60)
    token, expires = store.issue(now=1000.0)
    assert expires == 1060.0
    assert store.is_valid(token, now=1059.0) == (1060.0, None)
    assert store.is_valid(token, now=1061.0) is None


def test_bad_token_rejected(unauth_client):
    resp = unauth_client.get("/api/teams", headers={"Authorization": "Bearer deadbeef"})
    assert resp.status_code == 401


def test_password_hash_is_not_plaintext(tmp_path):
    path = tmp_path / "auth.json"
    auth_mod.write_password_hash("secret-1234", path)
    text = path.read_text(encoding="utf-8")
    assert "secret-1234" not in text
    assert '"algo": "scrypt"' in text
    record = auth_mod.load_record(path)
    assert record is not None
    assert auth_mod.verify_password("secret-1234", record)
    assert not auth_mod.verify_password("secret-12345", record)


def test_limiter_blocks_after_limit():
    limiter = SlidingWindowLimiter()
    for _ in range(3):
        allowed, _retry = limiter.hit("k", limit=3, window=60.0, now=100.0)
        assert allowed
    allowed, retry = limiter.hit("k", limit=3, window=60.0, now=101.0)
    assert not allowed
    assert retry >= 59
