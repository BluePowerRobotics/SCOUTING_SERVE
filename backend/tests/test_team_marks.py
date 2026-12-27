"""资格赛队友/对手自动标记（2026-12-27 用户要求）。"""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import db_rows

from app.core.team_marks import sync_qualification_marks


def _teams(client) -> dict[str, dict]:
    return {
        item["team_key"]: item
        for item in client.get("/api/teams", params={"limit": 500}).json()["items"]
    }


def _flags(client, key: str) -> tuple[bool, bool]:
    team = _teams(client)[key]
    return team["is_ally"], team["is_rival"]


def test_qualification_import_marks_allies_and_opponents(api, client):
    api.import_teams([
        ("19725", "本队"), ("20001", "友1"), ("20002", "敌1"), ("20003", "敌2"),
        ("20004", "友2"), ("20005", "敌3"), ("20006", "敌4"),
        ("20007", "练习赛敌"), ("20010", "无关队"),
    ])
    # 无关队的人工标记必须保留（自动标记只管理本队资格赛涉及队伍）。
    client.patch("/api/teams/20010", json={"is_rival": True}, headers=api.admin_headers())

    resp = api.import_matches([
        ("资格赛 1", "1", "2099-12-10T01:00:00Z", "19725", "20001", "20002", "20003"),
        ("资格赛 2", "2", "2099-12-10T02:00:00Z", "19725", "20004", "20005", "20006"),
        ("练习赛 1", "1", "2099-12-10T00:00:00Z", "19725", "20007", "", ""),
    ])
    assert resp.status_code == 200, resp.text
    assert resp.json()["warnings"] == []

    assert _flags(client, "19725") == (True, False)
    assert _flags(client, "20001") == (True, False)
    assert _flags(client, "20004") == (True, False)
    for key in ("20002", "20003", "20005", "20006"):
        assert _flags(client, key) == (False, True), key
    # 练习赛队伍和无关队伍不受资格赛自动标记影响。
    assert _flags(client, "20007") == (False, False)
    assert _flags(client, "20010") == (False, True)


def test_finished_match_clears_its_teams(api, client):
    api.import_teams([
        ("19725", "本队"), ("20001", "友1"), ("20002", "敌1"), ("20003", "敌2"),
        ("20004", "友2"), ("20005", "敌3"), ("20006", "敌4"),
    ])
    api.import_matches([
        ("资格赛 1", "1", "2099-12-10T01:00:00Z", "19725", "20001", "20002", "20003"),
        ("资格赛 2", "2", "2099-12-10T02:00:00Z", "19725", "20004", "20005", "20006"),
    ])
    assert _flags(client, "20001") == (True, False)
    assert _flags(client, "20004") == (True, False)

    db = db_rows(client)
    try:
        # 第二场开始后第一场（下一场开始前 10 秒）已结束。
        result = sync_qualification_marks(
            db, now=datetime(2099, 12, 10, 2, 5, tzinfo=timezone.utc)
        )
        assert result["changed_count"] > 0
        assert result["active_matches"] == ["资格赛 2"]
        # 第一场的三支队伍被清空。
        for key in ("20001", "20002", "20003"):
            row = db.execute("SELECT is_ally, is_rival FROM team WHERE team_key=?", (key,)).fetchone()
            assert (row["is_ally"], row["is_rival"]) == (0, 0), key
        # 第二场队伍保持标记；本队恒为友队。
        row = db.execute("SELECT is_ally, is_rival FROM team WHERE team_key='19725'").fetchone()
        assert (row["is_ally"], row["is_rival"]) == (1, 0)
        row = db.execute("SELECT is_ally, is_rival FROM team WHERE team_key='20004'").fetchone()
        assert (row["is_ally"], row["is_rival"]) == (1, 0)
        row = db.execute("SELECT is_ally, is_rival FROM team WHERE team_key='20005'").fetchone()
        assert (row["is_ally"], row["is_rival"]) == (0, 1)
    finally:
        db.close()


def test_same_team_ally_and_rival_both_flags(api, client):
    api.import_teams([
        ("19725", "本队"), ("20001", "友且敌"), ("20002", "敌1"), ("20003", "敌2"),
        ("20004", "敌3"),
    ])
    api.import_matches([
        ("资格赛 1", "1", "2099-12-10T01:00:00Z", "19725", "20001", "20002", "20003"),
        ("资格赛 2", "2", "2099-12-10T02:00:00Z", "19725", "20004", "20001", "20002"),
    ])
    # 20001 在尚未结束的两场里既是友队又是对手，两个标记并存。
    assert _flags(client, "20001") == (True, True)
