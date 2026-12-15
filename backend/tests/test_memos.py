"""备忘录端点测试（t15）：GET/POST/DELETE /api/memos。

覆盖：正常增删查、全局 vs 队伍备忘、过滤规则、排序、边界（空/超长 body）、
created_by 必填、created_at 客户端传入被忽略、count 与 items 一致、404 路径。
"""

from __future__ import annotations

import re

import pytest

from conftest import count, db_rows

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _post(client, body, *, check: bool = False):
    return client.post("/api/memos", json=body)


def _memo(client, body: str = "先打红方 2 号位", *, created_by: str = "小明", team_key=None):
    payload = {"body": body, "created_by": created_by}
    if team_key is not None:
        payload["team_key"] = team_key
    resp = _post(client, payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_create_global_memo_returns_contract_shape(client):
    resp = _post(client, {"body": "  先打红方 2 号位  ", "created_by": "  小明  "})
    assert resp.status_code == 201
    memo = resp.json()
    assert set(memo) == {"id", "team_key", "body", "created_by", "created_at"}
    assert memo["team_key"] is None
    assert memo["body"] == "先打红方 2 号位"  # 去首尾空白
    assert memo["created_by"] == "小明"
    assert isinstance(memo["id"], int) and memo["id"] > 0
    assert TS_RE.match(memo["created_at"]), memo["created_at"]


def test_created_at_from_client_is_ignored(client):
    resp = _post(
        client,
        {
            "body": "客户端伪造时间",
            "created_by": "小明",
            "created_at": "1999-01-01T00:00:00Z",
            "id": 999,
        },
    )
    assert resp.status_code == 201
    memo = resp.json()
    assert memo["id"] != 999
    assert memo["created_at"] != "1999-01-01T00:00:00Z"
    assert TS_RE.match(memo["created_at"])
    assert memo["created_at"][:4] != "1999"


def test_created_at_matches_db_default_value(client):
    memo = _memo(client, "对比 DB 时间")
    db = db_rows(client)
    try:
        row = db.execute("SELECT * FROM memo WHERE id = ?", (memo["id"],)).fetchone()
    finally:
        db.close()
    assert row is not None
    assert row["created_at"] == memo["created_at"]
    assert row["body"] == memo["body"]
    assert row["created_by"] == memo["created_by"]


@pytest.mark.parametrize("body", ["", "   ", "\n\t  \n"])
def test_empty_body_rejected(client, body):
    resp = _post(client, {"body": body, "created_by": "小明"})
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["field"] == "body"
    assert "不能为空" in err["message"]
    assert count(db_rows(client), "memo") == 0


def test_body_over_2000_chars_rejected(client):
    resp = _post(client, {"body": "字" * 2001, "created_by": "小明"})
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["field"] == "body"
    assert "2000" in err["message"]
    assert count(db_rows(client), "memo") == 0


def test_body_exactly_2000_chars_accepted(client):
    memo = _memo(client, "字" * 2000)
    assert len(memo["body"]) == 2000


@pytest.mark.parametrize("created_by", ["", "   ", "\t"])
def test_created_by_required(client, created_by):
    resp = _post(client, {"body": "内容", "created_by": created_by})
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["field"] == "created_by"


def test_unknown_team_key_returns_404_team_not_found(client):
    resp = _post(client, {"body": "内容", "created_by": "小明", "team_key": "29999"})
    assert resp.status_code == 404
    err = resp.json()["error"]
    assert err["code"] == "TEAM_NOT_FOUND"
    assert err["field"] == "team_key"
    assert count(db_rows(client), "memo") == 0


def test_invalid_team_key_format_returns_400(client):
    resp = _post(client, {"body": "内容", "created_by": "小明", "team_key": "abc"})
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "TEAM_KEY_INVALID"


def test_team_memo_created_after_team_import(client, api):
    api.seed_two_teams()
    memo = _memo(client, "20001 的驱动是 4 电机", team_key="20001")
    assert memo["team_key"] == "20001"


def test_blank_team_key_treated_as_global(client):
    memo = _memo(client, "全局内容", team_key="   ")
    assert memo["team_key"] is None


def test_get_without_team_key_returns_all_and_count_matches(client, api):
    api.seed_two_teams()
    _memo(client, "全局")
    _memo(client, "20001 的", team_key="20001")
    _memo(client, "20002 的", team_key="20002")

    resp = client.get("/api/memos")
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 3
    assert len(data["items"]) == data["count"]
    assert {item["body"] for item in data["items"]} == {"全局", "20001 的", "20002 的"}
    for item in data["items"]:
        assert set(item) == {"id", "team_key", "body", "created_by", "created_at"}


def test_get_with_team_key_returns_team_and_global_only(client, api):
    api.seed_two_teams()
    _memo(client, "全局")
    _memo(client, "20001 的", team_key="20001")
    _memo(client, "20002 的", team_key="20002")

    data = client.get("/api/memos", params={"team_key": "20001"}).json()
    assert data["count"] == len(data["items"]) == 2
    assert {item["body"] for item in data["items"]} == {"全局", "20001 的"}
    assert all(item["team_key"] in (None, "20001") for item in data["items"])


def test_get_filter_unknown_team_returns_only_global(client):
    _memo(client, "全局")
    data = client.get("/api/memos", params={"team_key": "29999"}).json()
    assert data["count"] == len(data["items"]) == 1
    assert data["items"][0]["team_key"] is None


def test_get_empty_list(client):
    resp = client.get("/api/memos")
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "count": 0}


def test_list_ordered_newest_first(client):
    ids = [_memo(client, f"第 {i} 条")["id"] for i in range(3)]
    items = client.get("/api/memos").json()["items"]
    assert [item["id"] for item in items] == list(reversed(ids))


def test_delete_removes_memo_and_list_shrinks(client, admin_headers):
    memo = _memo(client)
    resp = client.delete(f"/api/memos/{memo['id']}", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "id": memo["id"]}

    data = client.get("/api/memos").json()
    assert data == {"items": [], "count": 0}
    db = db_rows(client)
    try:
        assert db.execute("SELECT count(*) FROM memo").fetchone()[0] == 0
    finally:
        db.close()


def test_delete_missing_memo_returns_404(client, admin_headers):
    resp = client.delete("/api/memos/12345", headers=admin_headers)
    assert resp.status_code == 404
    err = resp.json()["error"]
    assert err["code"] == "NOT_FOUND"
    assert err["field"] == "id"


def test_delete_twice_second_returns_404(client, admin_headers):
    memo = _memo(client)
    assert client.delete(f"/api/memos/{memo['id']}", headers=admin_headers).status_code == 200
    resp = client.delete(f"/api/memos/{memo['id']}", headers=admin_headers)
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


# ---------------------------------------------------------------- 管理员改/删（2026-12-15）
def test_delete_requires_admin(client):
    """普通队员（含公共口令）不能删备忘录：403，数据还在。"""
    memo = _memo(client)
    resp = client.delete(f"/api/memos/{memo['id']}")
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"
    assert count(db_rows(client), "memo") == 1


def test_patch_requires_admin(client):
    memo = _memo(client)
    resp = client.patch(f"/api/memos/{memo['id']}", json={"body": "普通队员想偷改"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"
    db = db_rows(client)
    try:
        assert db.execute("SELECT body FROM memo WHERE id = ?", (memo["id"],)).fetchone()[0] == memo["body"]
    finally:
        db.close()


def test_patch_memo_by_admin_keeps_author_and_time(client, admin_headers):
    memo = _memo(client, "旧内容", team_key=None)
    resp = client.patch(
        f"/api/memos/{memo['id']}",
        json={"body": "  新内容（管理员改）  ", "created_by": "伪造", "created_at": "1999-01-01T00:00:00Z"},
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    updated = resp.json()
    assert set(updated) == {"id", "team_key", "body", "created_by", "created_at"}
    assert updated["id"] == memo["id"]
    assert updated["body"] == "新内容（管理员改）"
    assert updated["created_by"] == memo["created_by"] == "小明"
    assert updated["created_at"] == memo["created_at"]
    assert updated["team_key"] is None

    db = db_rows(client)
    try:
        row = db.execute("SELECT * FROM memo WHERE id = ?", (memo["id"],)).fetchone()
        assert row["body"] == "新内容（管理员改）"
        assert row["created_by"] == "小明"
        assert row["created_at"] == memo["created_at"]
    finally:
        db.close()
    listed = client.get("/api/memos").json()["items"]
    assert listed[0]["body"] == "新内容（管理员改）"


def test_patch_memo_not_found_returns_404(client, admin_headers):
    resp = client.patch("/api/memos/12345", json={"body": "内容"}, headers=admin_headers)
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"
    assert resp.json()["error"]["field"] == "id"


@pytest.mark.parametrize("body", ["", "   ", "字" * 2001])
def test_patch_memo_validates_body(client, admin_headers, body):
    memo = _memo(client)
    resp = client.patch(f"/api/memos/{memo['id']}", json={"body": body}, headers=admin_headers)
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["field"] == "body"
    db = db_rows(client)
    try:
        assert db.execute("SELECT body FROM memo WHERE id = ?", (memo["id"],)).fetchone()[0] == memo["body"]
    finally:
        db.close()


def test_missing_required_fields_returns_400(client):
    resp = _post(client, {"body": "只有内容"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert count(db_rows(client), "memo") == 0
