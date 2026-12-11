"""契约 §4：提交、读取、PATCH 浅合并、refill 分流。

这一组测试专门盯住最容易被写错的四条：
D-009（空值不落 0/""/false）、D-074（off_field 编辑 / on_field 新行）、
D-084（PATCH 显式 null 删除）、D-083（PATCH 不改 is_superseded）。
"""

from __future__ import annotations

from conftest import db_rows


def _teams(api):
    api.seed_two_teams()


def _all_records(client, **params):
    params.setdefault("mode", "all_records")
    resp = client.get("/api/responses", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_on_field_creates_new_record(api, client):
    _teams(api)
    resp = api.on_field("20001", "Q-1", {"teleop_score": "150", "can_shoot_large": True})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["mode"] == "new"
    assert body["saved"] is True
    assert body["superseded_ids"] == []
    assert body["updated_fields"] == ["can_shoot_large", "teleop_score"]
    assert "T" in body["created_at"]

    item = _all_records(client)["items"][0]
    assert item["payload"] == {"teleop_score": 150, "can_shoot_large": True}


def test_empty_values_never_stored_as_zero_or_blank(api, client):
    _teams(api)
    api.on_field(
        "20001",
        "Q-1",
        {"can_shoot_large": False, "teleop_score": None, "speed_rating": "", "summary": "   "},
    )
    item = _all_records(client)["items"][0]
    # 用户显式点"否" → 存 false；没观察/空串 → key 根本不存在
    assert item["payload"] == {"can_shoot_large": False}


def test_on_field_same_submitter_supersedes_previous(api, client):
    _teams(api)
    first = api.on_field("20001", "Q-1", {"teleop_score": 100}).json()
    second = api.on_field("20001", "Q-1", {"teleop_score": 200}).json()
    assert second["superseded_ids"] == [first["id"]]

    rows = _all_records(client)["items"]
    assert len(rows) == 2
    status = {row["id"]: row["is_superseded"] for row in rows}
    assert status[first["id"]] is True
    assert status[second["id"]] is False


def test_different_submitter_keeps_both_live(api, client):
    _teams(api)
    api.on_field("20001", "Q-1", {"teleop_score": 100}, submitter="小明")
    api.on_field("20001", "Q-1", {"teleop_score": 120}, submitter="小红")

    latest = client.get("/api/responses", params={"mode": "latest_per_submitter"}).json()
    assert latest["total"] == 2
    assert {item["submitter"] for item in latest["items"]} == {"小明", "小红"}


def test_off_field_edits_same_profile(api, client):
    _teams(api)
    first = api.off_field("20001", {"drivetrain": "mecanum", "oral_note": "轮射很快"}).json()
    assert first["mode"] == "new"

    # v0.2 的 off_field 只剩 3 个 payload 字段，第二次提交只改底盘 → 就地编辑同一份档案
    second = api.off_field("20001", {"drivetrain": "swerve"}).json()
    assert second["mode"] == "edit"
    assert second["id"] == first["id"]
    assert second["updated_fields"] == ["drivetrain"]

    profile = client.get("/api/responses", params={"mode": "current_profile"}).json()
    assert profile["total"] == 1
    assert profile["items"][0]["payload"] == {
        "drivetrain": "swerve",
        "oral_note": "轮射很快",
    }
    # 编辑留痕：第二次提交改了 1 个字段 → 1 行 edit_log
    db = db_rows(client)
    try:
        assert db.execute("SELECT count(*) FROM edit_log").fetchone()[0] == 1
    finally:
        db.close()


def test_patch_is_shallow_merge_and_null_deletes(api, client):
    _teams(api)
    created = api.off_field(
        "20001", {"drivetrain": "mecanum", "oral_note": "待补"}
    ).json()
    resp = client.patch(
        f"/api/responses/{created['id']}",
        json={"payload": {"oral_note": None, "drivetrain": "tank"}, "edited_by": "队长"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert sorted(body["updated"]) == ["drivetrain", "oral_note"]
    assert body["edited_at"]

    rows = _all_records(client)["items"]
    item = rows[0]
    assert "oral_note" not in item["payload"]
    assert item["payload"]["drivetrain"] == "tank"
    assert item["is_superseded"] is False  # D-083：PATCH 不动作废标记
    assert item["edited_by"] == "队长"


def test_patch_error_paths(api, client):
    _teams(api)
    created = api.on_field("20001", "Q-1", {"teleop_score": 10}).json()

    missing = client.patch("/api/responses/999999", json={"payload": {"teleop_score": 1}, "edited_by": "队长"})
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "RESPONSE_NOT_FOUND"

    empty = client.patch(f"/api/responses/{created['id']}", json={"payload": {}, "edited_by": "队长"})
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "VALIDATION_ERROR"

    unknown = client.patch(
        f"/api/responses/{created['id']}", json={"payload": {"nope": 1}, "edited_by": "队长"}
    )
    assert unknown.status_code == 400
    assert unknown.json()["error"]["code"] == "PAYLOAD_UNKNOWN_FIELD"


def test_out_of_range_value_is_flagged_not_rejected(api, client):
    _teams(api)
    api.on_field("20001", "Q-1", {"teleop_score": 9999})
    item = _all_records(client)["items"][0]
    assert item["flagged"] is True
    assert "超出范围" in item["flag_reason"]


def test_create_response_error_paths(api, client):
    _teams(api)

    bad_form = client.post(
        "/api/responses",
        json={"form_type": "guess", "team_key": "20001", "submitter": "小明", "payload": {"t_boolean": True}},
    )
    assert bad_form.status_code == 400
    # v0.2（D-124）：未知表单类型一律 400 unknown_form_type（direct 下线也走这条）
    assert bad_form.json()["error"]["code"] == "unknown_form_type"

    direct = client.post(
        "/api/responses",
        json={"form_type": "direct", "team_key": "20001", "submitter": "小明", "payload": {"t_boolean": True}},
    )
    assert direct.status_code == 400
    assert direct.json()["error"]["code"] == "unknown_form_type"

    unknown_team = api.on_field("29999", "Q-1", {"teleop_score": 1}, check=False)
    assert unknown_team.status_code == 404
    assert unknown_team.json()["error"]["code"] == "TEAM_NOT_FOUND"

    no_match = api.submit("on_field", "20001", {"teleop_score": 1}, check=False)
    assert no_match.status_code == 400
    assert no_match.json()["error"]["field"] == "match_label"

    empty_payload = api.on_field("20001", "Q-1", {}, check=False)
    assert empty_payload.status_code == 400

    no_submitter = client.post(
        "/api/responses",
        json={"form_type": "on_field", "team_key": "20001", "match_label": "Q-1", "submitter": "  ", "payload": {"teleop_score": 1}},
    )
    assert no_submitter.status_code == 400
    assert no_submitter.json()["error"]["field"] == "submitter"

    unknown_field = api.on_field("20001", "Q-1", {"wat": 1}, check=False)
    assert unknown_field.status_code == 400
    assert unknown_field.json()["error"]["code"] == "PAYLOAD_UNKNOWN_FIELD"


def test_read_mode_is_required(api, client):
    _teams(api)
    missing = client.get("/api/responses")
    assert missing.status_code == 400
    bad = client.get("/api/responses", params={"mode": "whatever"})
    assert bad.status_code == 400
    assert bad.json()["error"]["field"] == "mode"


def test_refill_off_field_edits_profile(api, client):
    _teams(api)
    created = api.off_field("20001", {"drivetrain": "mecanum"}).json()
    resp = client.post(f"/api/responses/{created['id']}/refill", json={})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["mode"] == "edit"
    assert body["id"] == created["id"]
    assert body["payload"] == {"drivetrain": "mecanum"}


def test_refill_on_field_creates_new_and_supersedes(api, client):
    _teams(api)
    created = api.on_field("20001", "Q-1", {"teleop_score": 88}).json()
    resp = client.post(
        f"/api/responses/{created['id']}/refill",
        json={"submitter": "小明", "payload": {"teleop_score": 99}},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["mode"] == "new"
    assert body["from_id"] == created["id"]
    assert body["superseded_ids"] == [created["id"]]

    rows = _all_records(client)["items"]
    status = {row["id"]: row["is_superseded"] for row in rows}
    assert status[created["id"]] is True
    new_id = body["id"]
    assert status[new_id] is False
    assert _all_records(client)["total"] == 2


def test_refill_missing_response(api, client):
    _teams(api)
    resp = client.post("/api/responses/424242/refill", json={})
    assert resp.status_code == 404


def test_on_field_match_label_must_exist_in_schedule(api, client):
    """D-112：赛程导入后，场次名必须对得上赛程；队内演练用「战术组」例外。"""
    _teams(api)
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")])

    ok = api.on_field("20001", "Q-1", {"teleop_score": 100})
    assert ok.status_code == 201, ok.text

    drills = api.on_field("20001", "战术组", {"teleop_score": 100})
    assert drills.status_code == 201, drills.text

    typo = api.on_field("20001", "Q-404", {"teleop_score": 100}, check=False)
    assert typo.status_code == 400, typo.text
    error = typo.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["field"] == "match_label"
    assert "Q-404" in error["message"]


def test_on_field_match_label_free_form_before_schedule_import(api, client):
    """赛程还没导入时保留手输场次名的降级路径（D-112）。"""
    _teams(api)
    resp = api.on_field("20001", "Q-6", {"teleop_score": 100})
    assert resp.status_code == 201, resp.text
