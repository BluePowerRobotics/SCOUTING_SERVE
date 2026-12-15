"""官方场均 RP 导入（D-164，契约 §7 / §10.4，docs/04 §14）。

守门点：
1. CSV 宽容（FTCScout 排行榜导出：Rank / Team / RS / Played，队号列可带队名）；
2. 覆盖式快照（同队重复导入只留最新），队伍库没有的队号跳过并警告（外键防线）；
3. 报告接口读它填 ``rp_estimate``，没导入过的队仍是 null（不是 0）；
4. 老库升级到 v4 自动建 team_rp（见 test_v02_contract.py）。
"""

from __future__ import annotations

from conftest import count, db_rows

RP_CSV_HEADER = "Rank,Team,RS,Played"


def _csv(*rows: str) -> str:
    return "\n".join([RP_CSV_HEADER, *rows]) + "\n"


def _post(client, text: str, *, headers=None, **data):
    return client.post(
        "/api/admin/import-rp",
        files={"file": ("rp.csv", text.encode("utf-8-sig"), "text/csv")},
        data=data or None,
        headers=headers,
    )


def _overview_row(client, team_key: str) -> dict:
    rows = client.get("/api/report/overview").json()["rows"]
    return next(row for row in rows if row["team_key"] == team_key)


def test_import_rp_upserts_and_feeds_reports(api, client, admin_headers):
    api.seed_two_teams()
    resp = _post(
        client,
        _csv(
            "1,22406 上海某队,5.50,6",  # 不在队伍库 → 跳过 + 警告
            "7,20001 对手甲,4.17,6",
            "9,19725,3.5,6",
            "10,20001 对手甲,1.0,6",  # 文件内重复 → 跳过
        ),
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["imported"] == 2 and body["updated"] == 0
    assert body["total_rows"] == 3
    assert body["event_code"] == ""
    assert [item["line"] for item in body["skipped"]] == [5]
    assert "20001" in body["skipped"][0]["reason"]
    assert any("22406" in text for text in body["warnings"])

    db = db_rows(client)
    try:
        assert count(db, "team_rp") == 2
        row = db.execute("SELECT * FROM team_rp WHERE team_key = ?", ("20001",)).fetchone()
        assert row["rp"] == 4.17 and row["rank"] == 7 and row["matches_played"] == 6
        assert row["source"] == "ftcscout" and row["event_code"] == ""
    finally:
        db.close()

    assert _overview_row(client, "20001")["rp_estimate"] == 4.17
    assert _overview_row(client, "20002")["rp_estimate"] is None  # 没导入不是 0
    aggregate = client.get("/api/report/team/20001").json()["aggregate"]
    assert aggregate["rp_estimate"] == 4.17

    # 再导一次（官方更新后）：覆盖，不新增行
    resp = _post(
        client, _csv("7,20001 对手甲,4.50,6", "9,19725,3.5,6"), headers=admin_headers
    )
    body = resp.json()
    assert body["imported"] == 0 and body["updated"] == 2
    db = db_rows(client)
    try:
        assert count(db, "team_rp") == 2
        assert db.execute("SELECT rp FROM team_rp WHERE team_key = ?", ("20001",)).fetchone()[0] == 4.5
    finally:
        db.close()
    assert _overview_row(client, "20001")["rp_estimate"] == 4.5


def test_import_rp_event_code_and_optional_columns(api, client, admin_headers):
    api.seed_two_teams()
    resp = _post(
        client,
        "rank,team,rp,played\n?,20002,2.5,x\n",
        event_code="CNSHQ4",
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["imported"] == 1 and body["updated"] == 0
    assert body["event_code"] == "CNSHQ4"
    # rank / played 是可选统计，坏值降级为 None + 警告，不连累 RP
    assert len(body["warnings"]) == 2
    db = db_rows(client)
    try:
        row = db.execute("SELECT * FROM team_rp WHERE team_key = ?", ("20002",)).fetchone()
        assert row["rank"] is None and row["matches_played"] is None
        assert row["rp"] == 2.5 and row["event_code"] == "CNSHQ4"
    finally:
        db.close()


def test_import_rp_rejects_bad_rows_and_files(api, client, admin_headers):
    api.seed_two_teams()
    resp = _post(
        client,
        _csv(
            "1,abc,5,6",  # 队号列不以数字开头
            "2,20002,,6",  # 缺 RP
            "3,20002,99,6",  # RP 超出 0~10
            "4,20003,2.5,6",  # 解析成功但队伍库没有
        ),
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["imported"] == 0 and body["updated"] == 0 and body["total_rows"] == 1
    assert len(body["skipped"]) == 3
    assert any("20003" in text for text in body["warnings"])
    assert count(db_rows(client), "team_rp") == 0

    empty = _post(client, "", headers=admin_headers)
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "CSV_INVALID"


def test_import_rp_requires_login(auth_setup):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as unauth:
        resp = unauth.post(
            "/api/admin/import-rp",
            files={"file": ("rp.csv", _csv("1,20001,5,6").encode("utf-8"), "text/csv")},
        )
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "UNAUTHORIZED"
