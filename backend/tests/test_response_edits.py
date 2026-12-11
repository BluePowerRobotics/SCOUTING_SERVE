"""t18：edit_log 只读端点 ``GET /api/responses/{id}/edits`` 与 ``edit_count``。

盯住五件事：
1. 多条记录按 ``edited_at DESC, id DESC``（新的在前）；
2. ``old_value`` / ``new_value`` 的 null 与数组原样解出（不是字符串化的 ``"null"``）；
3. 记录不存在 → 404 ``RESPONSE_NOT_FOUND``；
4. ``limit`` 越界不报错：> 1000 按 1000 截断、< 1 当 1；
5. ``GET /api/responses`` 每条 item 的 ``edit_count`` 用批量聚合算对（无 edit_log 的行 = 0）。

字段名以 v0.2 的 ``forms.json`` 为准（off_field 只剩 pit_photos / drivetrain / oral_note，
数组字段改由 on_field 的 ``collision_effect`` 承担）。
"""

from __future__ import annotations

from conftest import db_rows


def _edits(client, response_id, **params):
    resp = client.get(f"/api/responses/{response_id}/edits", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _patch(client, response_id, payload, edited_by="队长"):
    resp = client.patch(
        f"/api/responses/{response_id}", json={"payload": payload, "edited_by": edited_by}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _list(client, mode="all_records", **params):
    params["mode"] = mode
    resp = client.get("/api/responses", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_edits_returns_rows_newest_first(api, client):
    api.seed_two_teams()
    created = api.off_field("20001", {"drivetrain": "mecanum", "oral_note": "初版"}).json()
    _patch(client, created["id"], {"oral_note": "改一"}, edited_by="甲")
    _patch(client, created["id"], {"drivetrain": "tank"}, edited_by="乙")

    body = _edits(client, created["id"])
    assert body["response_id"] == created["id"]
    assert body["count"] == len(body["items"]) == 2
    # 两次 PATCH 可能落在同一秒，靠 id DESC 兜底：后写的 drivetrain 在前
    assert [item["field_key"] for item in body["items"]] == ["drivetrain", "oral_note"]
    assert [item["edited_by"] for item in body["items"]] == ["乙", "甲"]
    assert all("T" in item["edited_at"] for item in body["items"])


def test_edits_decodes_json_null_and_array(api, client):
    api.seed_two_teams()
    created = api.on_field(
        "20001", "Q-1", {"collision_effect": ["yaw", "drop"], "teleop_park": True}
    ).json()
    # 删除数组字段：old_value = ["yaw","drop"]，new_value = null
    _patch(client, created["id"], {"collision_effect": None})
    # 新增文本字段：old_value = null，new_value = "第一次沟通"
    _patch(client, created["id"], {"summary": "第一次沟通"})

    items = {item["field_key"]: item for item in _edits(client, created["id"])["items"]}
    assert items["collision_effect"]["old_value"] == ["yaw", "drop"]
    assert items["collision_effect"]["new_value"] is None
    assert items["summary"]["old_value"] is None
    assert items["summary"]["new_value"] == "第一次沟通"

    # 库里仍是 JSON 文本（D-085），端点负责解
    db = db_rows(client)
    try:
        row = db.execute(
            "SELECT old_value, new_value FROM edit_log WHERE response_id = ? AND field_key = 'collision_effect'",
            (created["id"],),
        ).fetchone()
    finally:
        db.close()
    assert row["old_value"] == '["yaw", "drop"]'
    assert row["new_value"] is None


def test_edits_unknown_response_returns_404(client):
    resp = client.get("/api/responses/999999/edits")
    assert resp.status_code == 404, resp.text
    err = resp.json()["error"]
    assert err["code"] == "RESPONSE_NOT_FOUND"
    assert err["field"] == "id"


def test_edits_limit_truncates_and_caps(api, client):
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"teleop_score": 100}).json()
    _patch(client, created["id"], {"summary": "一"})
    _patch(client, created["id"], {"defense_rating": 3})
    _patch(client, created["id"], {"teleop_park": True})  # 共 3 条

    assert _edits(client, created["id"], limit=2)["count"] == 2
    assert _edits(client, created["id"], limit=1001)["count"] == 3  # > 上限不报错
    assert _edits(client, created["id"], limit=0)["count"] == 1  # < 1 当 1


def test_edits_empty_for_untouched_response(api, client):
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"teleop_score": 100}).json()
    body = _edits(client, created["id"])
    assert body["response_id"] == created["id"]
    assert body["items"] == []
    assert body["count"] == 0


def test_list_responses_edit_count_aggregates(api, client):
    api.seed_two_teams()
    changed = api.off_field("20001", {"drivetrain": "mecanum"}).json()
    _patch(client, changed["id"], {"oral_note": "改一"})
    _patch(client, changed["id"], {"drivetrain": "tank"})
    untouched = api.off_field("20002", {"drivetrain": "swerve"}).json()

    rows = _list(client)
    counts = {item["id"]: item["edit_count"] for item in rows["items"]}
    assert counts[changed["id"]] == 2
    assert counts[untouched["id"]] == 0

    # current_profile / latest_per_submitter 也要带同一个字段
    profile = _list(client, mode="current_profile")
    assert {item["id"]: item["edit_count"] for item in profile["items"]}[changed["id"]] == 2
    latest = _list(client, mode="latest_per_submitter")
    assert {item["id"]: item["edit_count"] for item in latest["items"]}[untouched["id"]] == 0
