"""契约 §3：赛程导入、列表、我方下一场。"""

from __future__ import annotations


def _seed(api):
    api.seed_two_teams()


def test_import_matches_and_list(api, client):
    _seed(api)
    resp = api.import_matches(
        [
            ("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", ""),
            ("Q-2", "2", "2099-12-10 09:40", "20001", "", "19725", ""),
        ]
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["imported"] == 2 and body["updated"] == 0
    assert body["warnings"] == []

    listed = client.get("/api/matches").json()
    assert listed["total"] == 2
    first = listed["items"][0]
    assert first["match_label"] == "Q-1"
    assert first["match_no"] == 1
    assert first["red_1"] == "19725"
    assert first["blue_1"] == "20001"
    # 出接口时间必须是带时区的本地 ISO8601（不是库里的 UTC Z 原样）
    assert "T" in first["scheduled_at"]
    assert not first["scheduled_at"].endswith("Z")


def test_import_matches_upserts_and_keeps_status(api, client):
    _seed(api)
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")])
    again = api.import_matches([("Q-1", "1", "2099-12-10 11:30", "19725", "", "20001", "")])
    body = again.json()
    assert body["imported"] == 0 and body["updated"] == 1

    item = client.get("/api/matches").json()["items"][0]
    assert item["scheduled_at"].startswith("2099-12-10T11:30")


def test_upcoming_points_at_my_next_match(api, client):
    _seed(api)
    api.import_matches(
        [
            ("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", ""),
            ("Q-2", "2", "2099-12-10 09:40", "20001", "", "19725", ""),
        ]
    )
    payload = client.get("/api/matches", params={"upcoming": 1}).json()
    upcoming = payload["upcoming"]
    assert upcoming is not None
    assert upcoming["match_label"] == "Q-1"
    assert [item["team_key"] for item in upcoming["opponents"]] == ["20001"]
    assert upcoming["opponents"][0]["team_name"] == "对手甲"

    # 改时间后"下一场"跟着变
    api.import_matches(
        [
            ("Q-1", "1", "2099-12-10 12:00", "19725", "", "20001", ""),
            ("Q-2", "2", "2099-12-10 10:40", "20001", "", "19725", ""),
        ]
    )
    payload = client.get("/api/matches", params={"upcoming": 1}).json()
    assert payload["upcoming"]["match_label"] == "Q-2"


def test_upcoming_null_when_no_schedule(api, client):
    _seed(api)
    payload = client.get("/api/matches", params={"upcoming": 1}).json()
    assert payload["upcoming"] is None
    assert "待打比赛" in payload["upcoming_note"]


def test_import_matches_warnings_for_unknown_teams(api, client):
    _seed(api)
    body = api.import_matches([("Q-9", "9", "2099-12-10 15:00", "29999", "", "", "")]).json()
    assert body["imported"] == 1
    assert body["warnings"], body
    assert "不在队伍库" in body["warnings"][0]
    item = client.get("/api/matches").json()["items"][0]
    assert item["red_1"] is None


def test_import_matches_skips_bad_time(api):
    _seed(api)
    body = api.import_matches([("Q-7", "7", "下周三", "19725", "", "", "")]).json()
    assert body["imported"] == 0
    assert len(body["skipped"]) == 1
    assert "开始时间无法解析" in body["skipped"][0]["reason"]


def test_list_matches_status_filter(api, client):
    _seed(api)
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")])
    assert client.get("/api/matches", params={"status": "done"}).json()["total"] == 0
    assert client.get("/api/matches", params={"status": "scheduled"}).json()["total"] == 1

    bad = client.get("/api/matches", params={"status": "playing"})
    assert bad.status_code == 400
    assert bad.json()["error"]["field"] == "status"


def test_import_matches_empty_file(api, admin_headers):
    resp = api.client.post(
        "/api/matches/import",
        files={"file": ("matches.csv", b"", "text/csv")},
        headers=admin_headers,
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "CSV_INVALID"
