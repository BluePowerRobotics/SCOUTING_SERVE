"""管理员身份与队员管理（2026-12-15 用户裁决）。

- 管理员沿用 admin 账号登录码 ``ADMIN19725``；公共口令令牌与普通队员码令牌都算普通队员：
  调 ``/api/admin/*``、导入接口、改/删备忘录一律 403 ``FORBIDDEN``；
- 队员只加不删、改码由管理员手输；码归一化后非空且唯一（含 admin）；
- 名单落 ``data/members.json``、码落 ``data/identities.json``（不写数据库）；
- 改码后旧码登录立即失败、该成员已签发令牌立即失效。
"""

from __future__ import annotations

import json

import pytest

from conftest import ADMIN_CODE, TEST_PASSWORD, count, db_rows

# 所有管理端点：非管理员（公共口令 / 普通队员码）都必须 403，未登录 401
ADMIN_ENDPOINTS = [
    ("get", "/api/admin/members", {}),
    ("post", "/api/admin/members", {"json": {"name": "越权队员", "code": "HACK1234"}}),
    ("patch", "/api/admin/members/member_01", {"json": {"code": "HACK5678"}}),
    ("get", "/api/admin/submissions", {}),
    ("post", "/api/admin/reload-config", {}),
    ("post", "/api/admin/backup", {}),
    ("post", "/api/admin/import-rp", {}),
    ("get", "/api/admin/time-offset", {}),
    ("put", "/api/admin/time-offset", {"json": {"offset_seconds": 60}}),
    ("get", "/api/admin/conflicts", {}),
    (
        "put",
        "/api/admin/verdicts",
        {
            "json": {
                "team_key": "20001",
                "form_type": "on_field",
                "match_label": "Q-1",
                "field": "ball_types",
                "value": "small",
            }
        },
    ),
    (
        "delete",
        "/api/admin/verdicts",
        {
            "params": {
                "team_key": "20001",
                "form_type": "on_field",
                "match_label": "Q-1",
                "field": "ball_types",
            }
        },
    ),
]


def _login(client, password: str):
    return client.post("/api/auth/login", json={"password": password})


def _create_member(client, admin_headers, name: str, code: str) -> dict:
    resp = client.post(
        "/api/admin/members", json={"name": name, "code": code}, headers=admin_headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["member"]


def _member_login_headers(client, code: str) -> tuple[dict, dict[str, str]]:
    login = _login(client, code)
    assert login.status_code == 200, login.text
    return login.json(), {"Authorization": f"Bearer {login.json()['token']}"}


# ---------------------------------------------------------------------- 管理员身份
def test_admin_login_with_admin_code_has_admin_identity(client, admin_headers):
    login = _login(client, ADMIN_CODE)
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["member"] == {"key": "admin", "name": "管理员"}
    headers = {"Authorization": f"Bearer {body['token']}"}
    assert client.get("/api/admin/members", headers=headers).status_code == 200
    assert client.get("/api/auth/session", headers=headers).json()["member"] == {
        "key": "admin",
        "name": "管理员",
    }


def test_public_password_login_is_not_admin(client):
    """公共口令登录仍是普通队员：token 有效，但进不了后台。"""
    login = _login(client, TEST_PASSWORD)
    assert login.status_code == 200
    assert login.json()["member"] is None
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.get("/api/auth/session", headers=headers).status_code == 200
    resp = client.get("/api/admin/members", headers=headers)
    assert resp.status_code == 403
    assert resp.json()["error"] == {
        "code": "FORBIDDEN",
        "message": "需要管理员权限",
    }


def test_non_admin_tokens_are_forbidden_on_all_admin_endpoints(client, admin_headers):
    member = _create_member(client, admin_headers, "普通队员甲", "MEMBER01")
    _, member_headers = _member_login_headers(client, "MEMBER01")

    for label, headers in (("公共口令", None), ("队员码", member_headers)):
        for method, path, kwargs in ADMIN_ENDPOINTS:
            if headers is None:
                resp = client.request(method, path, **kwargs)  # 默认头 = 公共口令令牌
            else:
                resp = client.request(method, path, headers=headers, **kwargs)
            assert resp.status_code == 403, f"{label} {method} {path}: {resp.status_code} {resp.text}"
            assert resp.json()["error"]["code"] == "FORBIDDEN"
            assert resp.json()["error"]["message"] == "需要管理员权限"

    # 越权请求必须没有任何副作用
    items = client.get("/api/admin/members", headers=admin_headers).json()["items"]
    assert [item["key"] for item in items if item["is_admin"]] == ["admin"]
    assert all(item["name"] != "越权队员" for item in items)
    member_01 = next(item for item in items if item["key"] == "member_01")
    assert member_01["code"] == ""  # PATCH 越权没把码改掉
    assert member["key"] != "member_01"
    assert list((client.runtime_root / "backups").glob("*")) == []  # 备份没被触发
    offset = client.get("/api/admin/time-offset", headers=admin_headers).json()
    assert offset["offset_seconds"] == 0  # 时间偏移没被改
    # 名单文件只含 admin 登录时创建的那位队员，越权 POST 没把「越权队员」写进去
    members_file = json.loads(
        (client.runtime_root / "data" / "members.json").read_text(encoding="utf-8")
    )
    assert "越权队员" not in [item["name"] for item in members_file]
    # 越权 PUT/DELETE 裁决没写出 verdicts.json
    assert not (client.runtime_root / "data" / "verdicts.json").exists()


def test_admin_endpoints_require_login(unauth_client):
    for method, path, kwargs in ADMIN_ENDPOINTS:
        resp = unauth_client.request(method, path, **kwargs)
        assert resp.status_code == 401, f"{method} {path}: {resp.status_code} {resp.text}"
        assert resp.json()["error"]["code"] == "UNAUTHORIZED"


def test_import_endpoints_are_admin_only(client, admin_headers):
    teams_csv = "team_key,team_name\n20001,对手甲\n".encode("utf-8-sig")
    matches_csv = (
        "match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2\nQ-1,1,,20001,,,\n"
    ).encode("utf-8-sig")
    files = {
        "teams": ("teams.csv", teams_csv, "text/csv"),
        "matches": ("matches.csv", matches_csv, "text/csv"),
    }

    _create_member(client, admin_headers, "普通队员乙", "MEMBER02")
    _, member_headers = _member_login_headers(client, "MEMBER02")

    for label, headers in (("公共口令", None), ("队员码", member_headers)):
        for path, file_key in (("/api/teams/import", "teams"), ("/api/matches/import", "matches")):
            resp = client.post(
                path, files={"file": files[file_key]}, **({"headers": headers} if headers else {})
            )
            assert resp.status_code == 403, f"{label} {path}: {resp.status_code} {resp.text}"
            assert resp.json()["error"]["code"] == "FORBIDDEN"

    db = db_rows(client)
    try:
        assert count(db, "team") == 0
        assert count(db, "event_match") == 0
    finally:
        db.close()


def test_patch_team_still_allowed_for_regular_members(client, admin_headers):
    """D-122：队员就地标友军/对手/备注仍可用，管理员守卫只加在导入接口上。"""
    assert client.post(
        "/api/teams/import",
        files={"file": ("teams.csv", "team_key,team_name\n20001,对手甲\n".encode("utf-8-sig"), "text/csv")},
        headers=admin_headers,
    ).status_code == 200
    resp = client.patch("/api/teams/20001", json={"is_rival": True, "note": "队员标的"})
    assert resp.status_code == 200, resp.text
    team = resp.json()["team"]
    assert team["team_key"] == "20001"
    assert team["is_rival"] == 1
    assert team["note"] == "队员标的"


def test_memos_edit_and_delete_are_admin_only(client, admin_headers):
    created = client.post("/api/memos", json={"body": "队员写的备忘录", "created_by": "小明"}).json()
    memo_id = created["id"]

    for method, body in (("delete", None), ("patch", {"body": "越权改"})):
        kwargs = {"json": body} if body is not None else {}
        resp = client.request(method, f"/api/memos/{memo_id}", **kwargs)
        assert resp.status_code == 403, f"{method}: {resp.status_code} {resp.text}"
        assert resp.json()["error"]["code"] == "FORBIDDEN"
        assert resp.json()["error"]["message"] == "需要管理员权限"

    # 普通队员改/删失败后数据没变；普通队员仍能读、能写新备忘
    listed = client.get("/api/memos").json()
    assert listed["count"] == 1
    assert listed["items"][0]["body"] == "队员写的备忘录"
    assert client.patch(f"/api/memos/{memo_id}", json={"body": "管理员改的"}, headers=admin_headers).status_code == 200
    assert client.delete(f"/api/memos/{memo_id}", headers=admin_headers).status_code == 200
    assert client.get("/api/memos").json()["count"] == 0


def test_admin_bucket_allows_60_requests_per_minute(client, admin_headers):
    """后台一次打开会连发多个请求：admin 桶至少 60 次/60 秒，不能把管理员自己限流。"""
    for index in range(60):
        resp = client.get("/api/admin/members", headers=admin_headers)
        assert resp.status_code == 200, f"第 {index + 1} 次请求失败：{resp.status_code} {resp.text}"


# ---------------------------------------------------------------------- 队员列表
def test_member_list_contains_admin_and_plaintext_codes(client, admin_headers):
    resp = client.get("/api/admin/members", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 21  # 占位名单 20 人 + admin
    assert all(set(item) == {"key", "name", "code", "is_admin"} for item in items)
    assert [item["key"] for item in items[:20]] == [f"member_{i:02d}" for i in range(1, 21)]
    assert items[-1] == {
        "key": "admin",
        "name": "管理员",
        "code": ADMIN_CODE,
        "is_admin": True,
    }
    assert sum(1 for item in items if item["is_admin"]) == 1
    # identities 里还没发码的队员：code 空串，不省略字段
    assert items[0] == {
        "key": "member_01",
        "name": "队员01",
        "code": "",
        "is_admin": False,
    }


# ---------------------------------------------------------------------- 新增队员
def test_admin_can_create_member_and_it_takes_effect_immediately(client, admin_headers):
    resp = client.post(
        "/api/admin/members",
        json={"name": " 新队员甲 ", "code": "abcd-1234"},
        headers=admin_headers,
    )
    assert resp.status_code == 201, resp.text
    member = resp.json()["member"]
    assert set(member) == {"key", "name", "code", "is_admin"}
    assert member["name"] == "新队员甲"
    assert member["code"] == "ABCD1234"  # 归一化：去空格/连字符、转大写
    assert member["is_admin"] is False
    assert member["key"].startswith("member_") and len(member["key"]) == len("member_") + 8
    assert all(ch in "0123456789abcdef" for ch in member["key"][len("member_"):])

    # 名单立刻生效（ctx.config.reload）：列表末两位 = 新队员, admin
    items = client.get("/api/admin/members", headers=admin_headers).json()["items"]
    assert len(items) == 22
    assert items[-2] == member
    assert items[-1]["key"] == "admin"

    # 落盘：data/members.json 以当前生效名单为基底追加；data/identities.json 只有新码被写入
    root = client.runtime_root
    members_file = json.loads((root / "data" / "members.json").read_text(encoding="utf-8"))
    assert len(members_file) == 21
    assert members_file[:20] == [
        {"key": f"member_{i:02d}", "name": f"队员{i:02d}"} for i in range(1, 21)
    ]
    assert members_file[-1] == {"key": member["key"], "name": "新队员甲"}
    ids_file = json.loads((root / "data" / "identities.json").read_text(encoding="utf-8"))
    assert ids_file["members"][member["key"]] == {"name": "新队员甲", "code": "ABCD1234"}
    assert ids_file["members"]["admin"] == {"name": "管理员", "code": ADMIN_CODE}

    # 新队员用新码登录：令牌带身份；普通队员仍进不了后台
    login, headers = _member_login_headers(client, "abcd-1234")
    assert login["member"] == {"key": member["key"], "name": "新队员甲"}
    assert client.get("/api/admin/members", headers=headers).status_code == 403

    # 再加一人：基底来自上一次写入的本地名单（不丢前一个）
    second = _create_member(client, admin_headers, "新队员乙", "abcd-5678")
    members_file = json.loads((root / "data" / "members.json").read_text(encoding="utf-8"))
    assert [item["key"] for item in members_file][-2:] == [member["key"], second["key"]]
    items = client.get("/api/admin/members", headers=admin_headers).json()["items"]
    assert [item["key"] for item in items[-3:]] == [member["key"], second["key"], "admin"]


@pytest.mark.parametrize(
    "body, field",
    [
        ({"name": "   ", "code": "GOOD1234"}, "name"),
        ({"name": "管理员", "code": "GOOD1234"}, "name"),  # 与 admin 重名
        ({"name": "队员01", "code": "GOOD1234"}, "name"),  # 与占位名单重名
        ({"name": "重复码甲", "code": "   "}, "code"),
        ({"name": "重复码乙", "code": "---"}, "code"),
        ({"name": "重复码丙", "code": "admin-19725"}, "code"),  # 归一化后撞 admin 码
        ({"name": "重复码丁", "code": "Admin19725"}, "code"),
    ],
)
def test_create_member_validation(client, admin_headers, body, field):
    resp = client.post("/api/admin/members", json=body, headers=admin_headers)
    assert resp.status_code == 400, resp.text
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["field"] == field
    # 校验失败不能落盘、不能进名单
    assert not (client.runtime_root / "data" / "members.json").exists()
    assert len(client.get("/api/admin/members", headers=admin_headers).json()["items"]) == 21


def test_create_member_missing_field_is_validation_error(client, admin_headers):
    resp = client.post("/api/admin/members", json={"name": "只有名字"}, headers=admin_headers)
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["field"] == "code"


def test_create_member_rejects_duplicate_name_and_code(client, admin_headers):
    first = _create_member(client, admin_headers, "重名测试", "FIRST123")

    dup_name = client.post(
        "/api/admin/members", json={"name": " 重名测试 ", "code": "OTHER123"}, headers=admin_headers
    )
    assert dup_name.status_code == 400
    assert dup_name.json()["error"]["code"] == "VALIDATION_ERROR"
    assert dup_name.json()["error"]["field"] == "name"

    dup_code = client.post(
        "/api/admin/members", json={"name": "另一个人", "code": "first-123"}, headers=admin_headers
    )
    assert dup_code.status_code == 400
    assert dup_code.json()["error"]["code"] == "VALIDATION_ERROR"
    assert dup_code.json()["error"]["field"] == "code"

    items = client.get("/api/admin/members", headers=admin_headers).json()["items"]
    assert len(items) == 22
    assert sum(1 for item in items if item["name"] == "重名测试") == 1
    assert [item["key"] for item in items if item["code"] == "FIRST123"] == [first["key"]]


# ---------------------------------------------------------------------- 改码
def test_admin_can_change_code_and_old_code_and_old_token_stop_working(client, admin_headers):
    member = _create_member(client, admin_headers, "李四", "OLDCODE1")
    key = member["key"]
    old_login, old_headers = _member_login_headers(client, "OLDCODE1")
    assert old_login["member"] == {"key": key, "name": "李四"}
    assert client.get("/api/auth/session", headers=old_headers).status_code == 200

    resp = client.patch(
        f"/api/admin/members/{key}", json={"code": "new-code-2"}, headers=admin_headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "member": {"key": key, "name": "李四", "code": "NEWCODE2", "is_admin": False}
    }

    # 旧令牌立即失效（不用等 1 小时过期）
    stale = client.get("/api/auth/session", headers=old_headers)
    assert stale.status_code == 401, stale.text
    assert stale.json()["error"]["code"] == "UNAUTHORIZED"
    # 旧码登录立即失败（identities 每次登录现读，不缓存）
    bad = _login(client, "OLDCODE1")
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "AUTH_INVALID_PASSWORD"
    # 新码登录成功，新令牌可用
    new_login, new_headers = _member_login_headers(client, "new-code-2")
    assert new_login["member"] == {"key": key, "name": "李四"}
    assert client.get("/api/auth/session", headers=new_headers).status_code == 200
    # 列表里是新码
    item = next(
        i for i in client.get("/api/admin/members", headers=admin_headers).json()["items"] if i["key"] == key
    )
    assert item["code"] == "NEWCODE2"

    # 本地文件也更新了，admin 码没动
    ids_file = json.loads((client.runtime_root / "data" / "identities.json").read_text(encoding="utf-8"))
    assert ids_file["members"][key] == {"name": "李四", "code": "NEWCODE2"}
    assert ids_file["members"]["admin"] == {"name": "管理员", "code": ADMIN_CODE}


def test_changing_one_members_code_does_not_revoke_others(client, admin_headers):
    alice = _create_member(client, admin_headers, "甲", "ALICE001")
    bob = _create_member(client, admin_headers, "乙", "BOB00001")
    _, alice_headers = _member_login_headers(client, "ALICE001")
    _, bob_headers = _member_login_headers(client, "BOB00001")

    resp = client.patch(
        f"/api/admin/members/{alice['key']}", json={"code": "ALICE002"}, headers=admin_headers
    )
    assert resp.status_code == 200
    assert client.get("/api/auth/session", headers=alice_headers).status_code == 401
    assert client.get("/api/auth/session", headers=bob_headers).status_code == 200
    assert client.get("/api/admin/members", headers=admin_headers).status_code == 200
    assert bob["key"] != alice["key"]


def test_admin_code_cannot_be_changed(client, admin_headers):
    resp = client.patch(
        "/api/admin/members/admin", json={"code": "HACKED11"}, headers=admin_headers
    )
    assert resp.status_code == 400, resp.text
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["field"] == "key"
    # admin 码仍是原码，仍能登录
    login = _login(client, ADMIN_CODE)
    assert login.status_code == 200
    assert login.json()["member"] == {"key": "admin", "name": "管理员"}
    assert client.get("/api/admin/members", headers=admin_headers).status_code == 200


def test_patch_member_without_existing_identity_sets_code(client, admin_headers):
    """名单里有、identities 里还没码的队员（占位名单）也能由管理员手输设码。"""
    resp = client.patch(
        "/api/admin/members/member_01", json={"code": "PLACE001"}, headers=admin_headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "member": {"key": "member_01", "name": "队员01", "code": "PLACE001", "is_admin": False}
    }
    login, _ = _member_login_headers(client, "PLACE001")
    assert login["member"] == {"key": "member_01", "name": "队员01"}


def test_patch_member_validation(client, admin_headers):
    member = _create_member(client, admin_headers, "改码校验", "VALID001")
    key = member["key"]
    _create_member(client, admin_headers, "占码的人", "TAKEN001")

    cases = [
        ({"code": "---"}, "code"),  # 归一化后为空
        ({"code": ""}, "code"),
        ({"code": "taken-001"}, "code"),  # 撞别人码
        ({"code": "admin19725"}, "code"),  # 撞 admin 码
        ({"code": "x" * 200}, "code"),  # 超长
        ({}, "code"),  # 缺字段
    ]
    for body, field in cases:
        resp = client.patch(f"/api/admin/members/{key}", json=body, headers=admin_headers)
        assert resp.status_code == 400, f"{body}: {resp.status_code} {resp.text}"
        err = resp.json()["error"]
        assert err["code"] == "VALIDATION_ERROR"
        assert err["field"] == field

    # 校验失败后原码仍可用、原令牌仍有效
    login, headers = _member_login_headers(client, "VALID001")
    assert login["member"] == {"key": key, "name": "改码校验"}
    assert client.get("/api/auth/session", headers=headers).status_code == 200


def test_patch_unknown_member_returns_404(client, admin_headers):
    resp = client.patch(
        "/api/admin/members/member_nope", json={"code": "NOBODY01"}, headers=admin_headers
    )
    assert resp.status_code == 404
    err = resp.json()["error"]
    assert err["code"] == "NOT_FOUND"
    assert err["field"] == "key"


def test_members_have_no_delete_endpoint(client, admin_headers):
    """用户裁决：不删队员，只加队员。DELETE 不提供。"""
    member = _create_member(client, admin_headers, "不能删", "NODEL001")
    resp = client.delete(f"/api/admin/members/{member['key']}", headers=admin_headers)
    assert resp.status_code in (404, 405), resp.text
    assert resp.json()["error"]["code"] in ("NOT_FOUND", "METHOD_NOT_ALLOWED")
    # 另一个队员也不能删
    assert client.delete("/api/admin/members/member_01", headers=admin_headers).status_code in (404, 405)
    items = client.get("/api/admin/members", headers=admin_headers).json()["items"]
    assert any(item["key"] == member["key"] for item in items)
    assert len(items) == 22
