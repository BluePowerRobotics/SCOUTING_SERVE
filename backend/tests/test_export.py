"""契约 §6：CSV 导出（UTF-8 BOM，Excel 打开中文不乱码）。"""

from __future__ import annotations

BOM = b"\xef\xbb\xbf"


def _seed(api):
    api.seed_two_teams()


def test_export_neutralizes_formula_cells(api, client):
    """A8：以 = 开头的文本不能原样落进 CSV（Excel/WPS 会当公式执行）。"""
    _seed(api)
    api.off_field(
        "20001",
        {"drivetrain": "mecanum", "oral_note": '=HYPERLINK("http://evil.example","click")'},
    )
    text = client.get("/api/export/responses.csv").content.decode("utf-8-sig")
    assert "'=HYPERLINK" in text
    assert ",=HYPERLINK" not in text


def test_export_has_bom_and_meta_columns(api, client):
    _seed(api)
    api.on_field("20001", "Q-1", {"teleop_score": 150, "can_shoot_large": True})
    api.off_field("20001", {"drivetrain": "mecanum", "oral_note": "轮射, 很快"})

    resp = client.get("/api/export/responses.csv")
    assert resp.status_code == 200
    assert resp.content.startswith(BOM), "缺 UTF-8 BOM，Excel 会显示乱码"
    assert resp.headers["content-type"].startswith("text/csv")
    assert ".csv" in resp.headers["content-disposition"]

    text = resp.content.decode("utf-8-sig")
    lines = text.strip().splitlines()
    header = lines[0].split(",")
    assert header[:8] == ["记录ID", "表单类型", "队号", "队名", "场次", "提交者", "提交时间", "是否作废"]
    assert "teleop_score" in header and "drivetrain" in header
    assert len(lines) == 3  # 表头 + 两条记录

    assert "对手甲" in text
    assert "否" in text
    assert "150" in text


def test_export_filters_and_invalid_form_type(api, client):
    _seed(api)
    api.on_field("20001", "Q-1", {"teleop_score": 150})
    api.off_field("20001", {"drivetrain": "mecanum"})

    only_profile = client.get("/api/export/responses.csv", params={"form_type": "off_field"})
    assert only_profile.status_code == 200
    text = only_profile.content.decode("utf-8-sig")
    assert "drivetrain" in text
    assert "teleop_score" not in text
    assert len(text.strip().splitlines()) == 2

    bad = client.get("/api/export/responses.csv", params={"form_type": "guess"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "VALIDATION_ERROR"


def test_export_only_current_skips_superseded(api, client):
    _seed(api)
    api.on_field("20001", "Q-1", {"teleop_score": 100}, submitter="小明")
    api.on_field("20001", "Q-1", {"teleop_score": 200}, submitter="小明")

    all_rows = client.get("/api/export/responses.csv").content.decode("utf-8-sig")
    assert len(all_rows.strip().splitlines()) == 3  # 作废流水也在

    current = client.get("/api/export/responses.csv", params={"only_current": 1}).content.decode("utf-8-sig")
    assert len(current.strip().splitlines()) == 2


def test_export_by_team(api, client):
    _seed(api)
    api.on_field("20001", "Q-1", {"teleop_score": 150})
    api.on_field("20002", "Q-1", {"teleop_score": 90})

    text = client.get("/api/export/responses.csv", params={"team_key": "20002"}).content.decode("utf-8-sig")
    assert "对手乙" in text
    assert "对手甲" not in text
    assert len(text.strip().splitlines()) == 2
