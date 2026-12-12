"""契约 §2：队伍列表、CSV 导入、友军/对手标记。"""

from __future__ import annotations

from conftest import db_rows, count


def test_import_teams_insert_update_and_skip(api, client):
    first = api.import_teams([("19725", "A队"), ("20001", "B队")])
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["imported"] == 2 and body["updated"] == 0
    assert body["skipped"] == []

    second = api.import_teams([("19725", "A队改名"), ("abc", "坏行"), ("20002", "")])
    body = second.json()
    # 队名为空的行同样跳过（D-002：没队名的队伍情报没有意义）
    assert body["imported"] == 0
    assert body["updated"] == 1
    assert len(body["skipped"]) == 2
    reasons = " ".join(item["reason"] for item in body["skipped"])
    assert "队号" in reasons

    teams = client.get("/api/teams").json()
    assert teams["total"] == 2
    by_key = {item["team_key"]: item for item in teams["items"]}
    assert by_key["19725"]["team_name"] == "A队改名"
    assert by_key["19725"]["is_ally"] is False
    assert by_key["19725"]["is_rival"] is False


def test_import_accepts_chinese_headers_and_flags(api, client):
    resp = api.teams_csv(
        "队号,队名,城市,所属学校,友军,对手,备注\n"
        "19725,我方队,深圳,深圳中学,1,0,主场\n"
        "20001,对手甲,广州,广雅中学,0,1,防守强\n"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["imported"] == 2

    ally = client.get("/api/teams", params={"ally": 1}).json()
    assert [item["team_key"] for item in ally["items"]] == ["19725"]
    rival = client.get("/api/teams", params={"rival": 1}).json()
    assert [item["team_key"] for item in rival["items"]] == ["20001"]

    query = client.get("/api/teams", params={"q": "198"}).json()
    assert query["total"] == 0
    by_name = client.get("/api/teams", params={"q": "对手甲"}).json()
    assert [item["team_key"] for item in by_name["items"]] == ["20001"]


def test_patch_team_marks_ally_and_note(api, client):
    api.import_teams([("19725", "我方队")])
    resp = client.patch("/api/teams/19725", json={"is_ally": True, "note": " 主场队伍 "})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["updated"] == ["is_ally", "note"]
    assert body["team"]["is_ally"] is True
    assert body["team"]["note"] == "主场队伍"
    # 显式 false 是取消标记（D-062），不是"未设置"
    unset = client.patch("/api/teams/19725", json={"is_ally": False})
    assert unset.json()["team"]["is_ally"] is False


def test_patch_team_error_paths(api, client):
    api.import_teams([("19725", "我方队")])

    missing = client.patch("/api/teams/29999", json={"note": "x"})
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "TEAM_NOT_FOUND"

    blank = client.patch("/api/teams/19725", json={"team_name": "   "})
    assert blank.status_code == 400
    assert blank.json()["error"]["code"] == "VALIDATION_ERROR"

    empty = client.patch("/api/teams/19725", json={})
    assert empty.status_code == 400

    bad_key = client.patch("/api/teams/abc", json={"note": "x"})
    assert bad_key.status_code == 400
    assert bad_key.json()["error"]["code"] == "TEAM_KEY_INVALID"

    unknown_field = client.patch("/api/teams/19725", json={"nickname": "x"})
    assert unknown_field.status_code == 400


def test_import_teams_empty_file(api):
    resp = api.teams_csv("")
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "CSV_INVALID"


def test_team_row_survives_in_db(api, client):
    api.import_teams([("20001", "B队")])
    db = db_rows(client)
    try:
        assert count(db, "team") == 1
        row = db.execute("SELECT * FROM team").fetchone()
        assert row["team_name"] == "B队"
        columns = {info[1] for info in db.execute("PRAGMA table_info(team)")}
        # docs/22 §2.1：v3 起 team 不再有城市/组织两列
        assert "city" not in columns
        assert "organization" not in columns
    finally:
        db.close()


def test_old_team_csv_with_city_columns_is_still_accepted(api, client):
    """老 CSV 带 city/organization 列时按未识别列忽略，不再报错也不落库。"""
    resp = api.import_teams(
        [("20002", "C队", "广州", "广雅中学")],
        headers=("team_key", "team_name", "city", "organization"),
    )
    assert resp.status_code == 200
    assert resp.json()["imported"] == 1
    db = db_rows(client)
    try:
        row = db.execute("SELECT * FROM team WHERE team_key = '20002'").fetchone()
        assert row["team_name"] == "C队"
        assert "city" not in row.keys()
    finally:
        db.close()
