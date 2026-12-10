"""契约 §5：总览、单队情报、战术板。口径按 D-097 / D-098（无样本给 null，不给 0）。"""

from __future__ import annotations

# 一条合法路径：D-004 / D-011，一张图最多 4 个点，按点序连线段
PATH = [[0.1, 0.1], [0.3, 0.4], [0.6, 0.3], [0.8, 0.7]]


def _seed(api):
    api.seed_two_teams()


def _jpeg():
    import io

    from PIL import Image

    image = Image.new("RGB", (120, 90), (30, 120, 200))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def test_overview_columns_and_means(api, client):
    _seed(api)
    api.on_field("20001", "Q-1", {"teleop_score": 100, "can_shoot_large": True}, submitter="小明")
    api.on_field("20001", "Q-1", {"teleop_score": 200, "can_shoot_large": False}, submitter="小红")

    body = client.get("/api/report/overview").json()
    assert body["columns"] == ["队号", "队名", "得分均值", "自动球数均值", "能否投大球", "防守评分", "记录数"]
    rows = {row["team_key"]: row for row in body["rows"]}
    assert set(rows) == {"19725", "20001", "20002"}

    target = rows["20001"]
    assert target["team_name"] == "对手甲"
    assert target["avg_score"] == 150.0
    assert target["avg_score_n"] == 2
    assert target["can_shoot_large"] == 0.5
    assert target["can_shoot_large_sample_n"] == 2
    assert target["record_count"] == 2

    # 没样本的队：null + 0 条记录（不是 0 分）
    empty = rows["20002"]
    assert empty["avg_score"] is None
    assert empty["can_shoot_large"] is None
    assert empty["avg_score_n"] == 0
    assert empty["record_count"] == 0


def test_overview_mean_denominator_uses_filled_fields_only(api, client):
    _seed(api)
    api.on_field("20001", "Q-1", {"teleop_score": 88}, submitter="小明")
    api.on_field("20001", "Q-2", {"speed_rating": 7}, submitter="小红")

    row = next(item for item in client.get("/api/report/overview").json()["rows"] if item["team_key"] == "20001")
    assert row["avg_score"] == 88.0 and row["avg_score_n"] == 1
    assert row["avg_auto_balls"] is None and row["avg_auto_balls_n"] == 0
    assert row["record_count"] == 2


def test_team_report_shape(api, client):
    _seed(api)
    created = api.on_field(
        "20001",
        "Q-1",
        {
            "teleop_score": 120,
            "can_shoot_large": True,
            "defense_rating": 6,
            "auto_paths": [PATH],
        },
    ).json()
    api.off_field("20001", {"launcher_type": "flywheel", "oral_note": "轮射"})
    # 图片挂在**不会**被作废的档案行上（作废行不进情报页）
    profile_id = client.get("/api/responses", params={"mode": "current_profile"}).json()["items"][0]["id"]
    client.post(
        f"/api/responses/{profile_id}/images",
        files=[("files", ("pit.jpg", _jpeg(), "image/jpeg"))],
    )
    # 同提交者再补一条现场记录 → 旧行作废，用来验证 superseded_count
    api.on_field("20001", "Q-1", {"teleop_score": 150, "can_shoot_large": True})

    body = client.get("/api/report/team/20001").json()
    assert body["team"]["team_key"] == "20001"
    assert body["team"]["team_name"] == "对手甲"
    assert body["profile"]["launcher_type"] == "flywheel"
    assert body["profile_edited_by"] == "小明"
    assert len(body["images"]) == 1 and body["images"][0].startswith("uploads/")
    assert body["image_items"][0]["thumb_url"].endswith("_thumb.jpg")

    assert len(body["matches"]) == 1
    match = body["matches"][0]
    assert match["match_label"] == "Q-1"
    assert match["record_count"] == 1  # 旧的被作废，只剩最新那条
    assert match["avg_score"] == 150.0
    assert isinstance(match["paths"], list)

    aggregate = body["aggregate"]
    assert aggregate["matches_seen"] == 1
    assert aggregate["avg_score"] == 150.0
    assert aggregate["avg_score_n"] == 1
    assert aggregate["can_shoot_large_rate"] == 1.0
    assert aggregate["can_shoot_large_sample_n"] == 1
    assert aggregate["superseded_count"] == 1


def test_team_report_empty_team(api, client):
    _seed(api)
    body = client.get("/api/report/team/20002").json()
    assert body["profile"] == {}
    assert body["images"] == []
    assert body["matches"] == []
    assert body["aggregate"]["matches_seen"] == 0
    assert body["aggregate"]["avg_score"] is None


def test_team_report_error_paths(api, client):
    _seed(api)
    missing = client.get("/api/report/team/30000")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "TEAM_NOT_FOUND"
    bad = client.get("/api/report/team/ab")
    assert bad.status_code == 400


def test_tactic_board(api, client):
    _seed(api)
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")])
    api.on_field(
        "20001",
        "Q-1",
        {
            "teleop_score": 210,
            "can_shoot_large": True,
            "defense_rating": 7,
            "auto_paths": [PATH],
        },
    )
    api.off_field("20001", {"launcher_type": "catapult"})

    body = client.get("/api/report/tactic").json()
    assert body["next_match"]["match_label"] == "Q-1"
    assert body["next_match"]["opponents"] == ["20001"]
    assert len(body["opponents"]) == 1
    opponent = body["opponents"][0]
    assert opponent["team_key"] == "20001"
    assert opponent["profile"]["launcher_type"] == "catapult"
    assert opponent["capabilities"]["avg_score"] == 210.0
    assert opponent["capabilities"]["can_shoot_large_rate"] == 1.0
    assert opponent["capabilities"]["can_shoot_large_sample_n"] == 1
    assert len(opponent["paths"]["on_field"]) == 1
    assert opponent["paths"]["on_field"][0]["points"] == PATH


def test_tactic_without_schedule(api, client):
    _seed(api)
    body = client.get("/api/report/tactic").json()
    assert body["next_match"] is None
    assert body["opponents"] == []
    assert "下一场" in body["note"] or "待打" in body["note"]


def test_tactic_by_match_label(api, client):
    """赛程表点某场看简报：?match_label= 精确取场，不再只认时间上的下一场。"""
    _seed(api)
    api.import_teams([("20003", "对手丙")])
    api.import_matches(
        [
            ("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", ""),
            ("Q-2", "2", "2099-12-10 09:10", "20002", "", "20003", ""),
        ]
    )
    body = client.get("/api/report/tactic?match_label=Q-2").json()
    assert body["next_match"]["match_label"] == "Q-2"
    assert {item["team_key"] for item in body["opponents"]} == {"20002", "20003"}

    missing = client.get("/api/report/tactic?match_label=Q-404")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"
    assert "Q-404" in missing.json()["error"]["message"]


def test_tactic_summaries_capped_but_total_reported(api, client):
    """D-112：总结最多列 10 条，但 summaries_total 给出真实条数，前端写「另有 N 条」。"""
    _seed(api)
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")])
    for index in range(12):
        api.on_field(
            "20001",
            "Q-1",
            {"summary": f"观察 {index}"},
            submitter=f"队员{index:02d}",
        )

    opponent = client.get("/api/report/tactic").json()["opponents"][0]
    assert len(opponent["summaries"]) == 10
    assert opponent["summaries_total"] == 12
    assert opponent["paths_total"] == 0
    assert opponent["tap_points_total"] == 0
    assert opponent["conflicts_total"] == 0


