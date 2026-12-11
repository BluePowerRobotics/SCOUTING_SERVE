"""队员登录码（D-154）：码登录 → 首页身份固定、提交人由服务端写死。"""

from __future__ import annotations

import json

from app.core import identities as identities_mod

TEST_PASSWORD = "test-pass-19725"

MEMBER_KEY = "member_01"
MEMBER_NAME = "队员01"
MEMBER_CODE = "ABCD2345"


def setup_codes(runtime_root) -> None:
    path = runtime_root / "data" / "identities.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "members": {MEMBER_KEY: {"name": MEMBER_NAME, "code": MEMBER_CODE}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def member_headers(unauth_client) -> dict[str, str]:
    login = unauth_client.post("/api/auth/login", json={"password": MEMBER_CODE})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['token']}"}


def test_code_login_returns_member(unauth_client, auth_setup):
    setup_codes(auth_setup)
    resp = unauth_client.post("/api/auth/login", json={"password": MEMBER_CODE})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["member"] == {"key": MEMBER_KEY, "name": MEMBER_NAME}
    assert body["expires_in"] > 0

    session = unauth_client.get(
        "/api/auth/session", headers={"Authorization": f"Bearer {body['token']}"}
    )
    assert session.status_code == 200, session.text
    assert session.json()["member"] == {"key": MEMBER_KEY, "name": MEMBER_NAME}


def test_shared_password_still_has_no_member(unauth_client):
    resp = unauth_client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text
    assert resp.json()["member"] is None


def test_unknown_code_rejected(unauth_client, auth_setup):
    setup_codes(auth_setup)
    resp = unauth_client.post("/api/auth/login", json={"password": "ZZZZ9999"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "AUTH_INVALID_PASSWORD"


def test_code_works_without_shared_password(unauth_client, auth_setup):
    """没设公共口令时，队员码仍能登录（身份是独立的一层）。"""
    (auth_setup / "data" / "auth.json").unlink()
    setup_codes(auth_setup)
    resp = unauth_client.post("/api/auth/login", json={"password": MEMBER_CODE})
    assert resp.status_code == 200, resp.text
    assert resp.json()["member"]["name"] == MEMBER_NAME


def test_code_login_ignored_when_not_configured(unauth_client, auth_setup):
    (auth_setup / "data" / "auth.json").unlink()
    resp = unauth_client.post("/api/auth/login", json={"password": "ABCD2345"})
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "AUTH_NOT_CONFIGURED"


def test_submitter_is_forced_to_member(api, unauth_client, auth_setup, client):
    """前端传「冒名」也不算数：服务端按令牌身份写 submitter。"""
    setup_codes(auth_setup)
    api.import_teams([("21001", "测试队A", "城市", "学校")])
    headers = member_headers(unauth_client)

    resp = unauth_client.post(
        "/api/responses",
        json={
            "form_type": "on_field",
            "team_key": "21001",
            "match_label": "Q-1",
            "submitter": "冒名顶替",
            "payload": {"teleop_score": 100},
        },
        headers=headers,
    )
    assert resp.status_code in (200, 201), resp.text
    response_id = resp.json()["id"]

    listed = unauth_client.get(
        "/api/responses",
        params={"mode": "all_records", "form_type": "on_field", "team_key": "21001", "match_label": "Q-1"},
        headers=headers,
    )
    assert listed.status_code == 200, listed.text
    item = next(it for it in listed.json()["items"] if it["id"] == response_id)
    assert item["submitter"] == MEMBER_NAME


def test_refill_submitter_is_forced_to_member(api, unauth_client, auth_setup, client):
    setup_codes(auth_setup)
    api.import_teams([("21002", "测试队B", "城市", "学校")])
    headers = member_headers(unauth_client)
    created = unauth_client.post(
        "/api/responses",
        json={
            "form_type": "on_field",
            "team_key": "21002",
            "match_label": "Q-1",
            "submitter": "随便写",
            "payload": {"teleop_score": 100},
        },
        headers=headers,
    )
    assert created.status_code in (200, 201), created.text

    refill = unauth_client.post(
        f"/api/responses/{created.json()['id']}/refill",
        json={"submitter": "另一个人", "payload": {"teleop_score": 120}},
        headers=headers,
    )
    assert refill.status_code in (200, 201), refill.text
    assert refill.json()["mode"] == "new"

    listed = unauth_client.get(
        "/api/responses",
        params={"mode": "all_records", "form_type": "on_field", "team_key": "21002"},
        headers=headers,
    )
    assert listed.status_code == 200, listed.text
    newest = next(it for it in listed.json()["items"] if it["id"] == refill.json()["id"])
    assert newest["submitter"] == MEMBER_NAME


def test_memo_created_by_is_forced(unauth_client, auth_setup):
    setup_codes(auth_setup)
    headers = member_headers(unauth_client)
    resp = unauth_client.post(
        "/api/memos",
        json={"team_key": None, "body": "带码登录也照样记名", "created_by": "冒名"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["created_by"] == MEMBER_NAME


def test_submitter_still_required_with_shared_password(api, client):
    api.import_teams([("21003", "测试队C", "城市", "学校")])
    resp = client.post(
        "/api/responses",
        json={
            "form_type": "on_field",
            "team_key": "21003",
            "match_label": "Q-1",
            "submitter": "  ",
            "payload": {"teleop_score": 100},
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["field"] == "submitter"


def test_codes_are_generated_and_kept(tmp_path):
    path = tmp_path / "identities.json"
    members = [{"key": "member_01", "name": "队员01"}, {"key": "member_02", "name": "队员02"}]
    records, created = identities_mod.ensure_codes(members, path)
    assert sorted(created) == ["member_01", "member_02"]
    for item in records.values():
        assert len(item["code"]) == identities_mod.CODE_LENGTH
        assert set(item["code"]) <= set(identities_mod.CODE_ALPHABET)

    # 再跑一次：码保持不变（已发出去的不能悄悄失效）
    again, created_again = identities_mod.ensure_codes(members, path)
    assert again == records
    assert created_again == []

    rotated = identities_mod.rotate_codes(members, path)
    assert {k: v["code"] for k, v in rotated.items()} != {k: v["code"] for k, v in records.items()}
