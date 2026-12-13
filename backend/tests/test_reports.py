"""契约 §5 / §10.4–§10.7：总览、单队情报、战术板、建议选盟。

口径按 D-097 / D-098（无样本给 null，不给 0）与 v0.2 的 D-127 / D-130 / D-136 / D-137。
"""

from __future__ import annotations

# 一条合法路径：D-004 / D-011，v0.2 上限是一张图最多 5 个点，按点序连线段
PATH = [[0.1, 0.1], [0.3, 0.4], [0.6, 0.3], [0.8, 0.7]]

# 契约 §10.4 逐字冻结的 16 列（顺序也是契约的一部分）
COLUMNS = [
    "队号",
    "照片",
    "底盘类型",
    "自动稳定",
    "循环数",
    "末60s花区",
    "小球命中率",
    "大球命中率",
    "总命中率",
    "耐撞(1-5)",
    "防守强度(1-5)",
    "速度印象(1-5)",
    "RP贡献",
    "建议选盟",
    "近端命中",
    "远端命中",
]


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
    assert body["columns"] == COLUMNS
    rows = {row["team_key"]: row for row in body["rows"]}
    assert set(rows) == {"19725", "20001", "20002"}

    target = rows["20001"]
    assert target["team_name"] == "对手甲"
    # 契约 §10.4 规则 3：category 由 team.is_ally / team.is_rival 推出，都为 false → unknown
    assert target["category"] == "unknown"
    assert target["avg_score"] == 150.0
    assert target["can_shoot_large"] == 0.5
    assert target["record_count"] == 2
    # 契约 §10.4：旧聚合名不再返回
    assert "avg_auto_balls" not in target
    assert "avg_defense" not in target
    assert "can_shoot_large_sample_n" not in target
    # 契约 §10.4：RP 未导入官方数据（team_rp 空）时 null；近端 / 远端口径未定，恒 null + n=0
    assert target["rp_estimate"] is None
    assert target["avg_near_accuracy"] is None and target["avg_near_accuracy_n"] == 0
    assert target["avg_far_accuracy"] is None and target["avg_far_accuracy_n"] == 0
    # 没有任何人工标记时 pick 为 null
    assert target["pick"] is None

    # 没样本的队：null + 0 条记录（不是 0 分）
    empty = rows["20002"]
    assert empty["avg_score"] is None
    assert empty["can_shoot_large"] is None
    assert empty["record_count"] == 0
    assert empty["auto_stability"] is None and empty["auto_stability_n"] == 0
    assert empty["avg_teleop_cycles"] is None and empty["avg_teleop_cycles_n"] == 0
    assert empty["photo"] is None and empty["drivetrain"] is None


def test_overview_mean_denominator_uses_filled_fields_only(api, client):
    _seed(api)
    api.on_field("20001", "Q-1", {"teleop_score": 88}, submitter="小明")
    api.on_field("20001", "Q-2", {"speed_rating": 4}, submitter="小红")

    row = next(item for item in client.get("/api/report/overview").json()["rows"] if item["team_key"] == "20001")
    assert row["avg_score"] == 88.0
    assert row["record_count"] == 2
    # 只在第二场填了速度印象 → 速度有样本，循环数没样本
    assert row["speed_score"] == 4.0 and row["speed_score_n"] == 1
    assert row["avg_teleop_cycles"] is None and row["avg_teleop_cycles_n"] == 0


def test_overview_derived_calibers(api, client):
    """D-127 自动稳定、D-130 末 60s 花区、D-136 耐撞、D-137 干扰强度。"""
    _seed(api)
    # park 2/2 = 100%；自动命中 1/2 = 50% → 5×(0.5×1.0 + 0.5×0.5) = 3.75 → 4
    api.on_field(
        "20001",
        "Q-1",
        {
            "auto_park": True,
            "auto_shot_attempts": 2,
            "auto_balls": 1,
            "score_focus": "flower",
            "collision_effect": ["fine"],
            "interference_score": 5,
            "teleop_cycles": 6,
        },
        submitter="小明",
    )
    api.on_field(
        "20001",
        "Q-2",
        {
            "auto_park": True,
            "score_focus": "garden",
            "collision_effect": ["tip_over"],
            "interference_score": 1,
            "teleop_cycles": 4,
        },
        submitter="小红",
    )

    row = next(item for item in client.get("/api/report/overview").json()["rows"] if item["team_key"] == "20001")
    assert row["auto_stability"] == 4.0
    assert row["auto_stability_n"] == 2
    assert row["last60_flower"] is True
    assert row["last60_flower_rate"] == 0.5
    assert row["last60_flower_n"] == 2
    # 耐撞：(4 + 1) / 2 = 2.5，保留 1 位小数
    assert row["collision_score"] == 2.5
    assert row["collision_score_n"] == 2
    assert row["defense_score"] is None and row["defense_score_n"] == 0
    assert row["interference_score"] == 3.0 and row["interference_score_n"] == 2
    assert row["avg_teleop_cycles"] == 5.0 and row["avg_teleop_cycles_n"] == 2


def test_overview_auto_stability_falls_back_to_park_only(api, client):
    """D-127：没填 auto_balls / auto_shot_attempts 时自动命中率缺省，退化到 park 率。"""
    _seed(api)
    api.on_field("20001", "Q-1", {"auto_park": True}, submitter="小明")

    row = next(item for item in client.get("/api/report/overview").json()["rows"] if item["team_key"] == "20001")
    assert row["auto_stability"] == 5.0
    assert row["auto_stability_n"] == 1


def test_overview_legacy_values_are_mapped_not_rewritten(api, client):
    """契约 §10.11：旧 0–10 评分读时 ×0.5，旧 interference_effect 按 6 档映射；库内原值不动。

    v0.2 的 ``forms.json`` 已经删掉 ``interference_effect``（老前端也提交不进来），
    所以这里直接改库里的 payload 来模拟 v1 旧行——这正是升级后真实库里会有的形态。
    """
    import json as _json

    from conftest import db_rows

    _seed(api)
    created = api.on_field("20001", "Q-1", {"teleop_score": 50}, submitter="小明").json()
    legacy = {
        "teleop_score": 50,
        "defense_rating": 7,
        "speed_rating": 9,
        "interference_effect": "heavy",
    }
    db = db_rows(client)
    try:
        db.execute(
            "UPDATE raw_response SET payload = ? WHERE id = ?",
            (_json.dumps(legacy, ensure_ascii=False), created["id"]),
        )
        db.commit()
    finally:
        db.close()

    row = next(item for item in client.get("/api/report/overview").json()["rows"] if item["team_key"] == "20001")
    # 旧 0–10 刻度只有 >5 才认得出（新刻度上限就是 5）：7 → 3.5，9 → 4.5
    assert row["defense_score"] == 3.5
    assert row["speed_score"] == 4.5
    assert row["interference_score"] == 4.0

    # 只读映射：库里仍是旧值，不回写
    from conftest import json_of

    db = db_rows(client)
    try:
        payload = json_of(db.execute("SELECT * FROM raw_response").fetchone())
    finally:
        db.close()
    assert payload["defense_rating"] == 7
    assert payload["interference_effect"] == "heavy"


def test_overview_filters_by_category(api, client):
    _seed(api)
    api.import_teams([("20009", "友军", "", "")])
    # category 只认 team.is_ally / team.is_rival（契约 §10.4 规则 3），未标记 = unknown
    client.patch("/api/teams/20001", json={"is_rival": True})
    client.patch("/api/teams/20009", json={"is_ally": True})

    allies = client.get("/api/report/overview", params={"category": "ally"}).json()["rows"]
    assert {item["team_key"] for item in allies} == {"20009"}
    rivals = client.get("/api/report/overview", params={"category": "rival"}).json()["rows"]
    assert {item["team_key"] for item in rivals} == {"20001"}
    # 未标记的两队（我方 19725 / 对手乙 20002）只出现在「全部」里
    everyone = client.get("/api/report/overview").json()["rows"]
    assert {item["team_key"] for item in everyone} == {"19725", "20001", "20002", "20009"}
    unknown = {item["team_key"] for item in everyone if item["category"] == "unknown"}
    assert unknown == {"19725", "20002"}
    assert client.get("/api/report/overview", params={"category": "x"}).status_code == 400


def test_team_report_shape(api, client):
    _seed(api)
    created = api.on_field(
        "20001",
        "Q-1",
        {
            "teleop_score": 120,
            "can_shoot_large": True,
            "defense_rating": 4,
            "auto_paths": [PATH],
        },
        field_notes={"teleop_score": "打满全场"},
    ).json()
    assert created["flagged"] is False
    assert created["flag_reason"] is None
    api.off_field("20001", {"drivetrain": "mecanum", "oral_note": "轮射"})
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
    assert body["profile"]["drivetrain"] == "mecanum"
    assert body["profile_field_notes"] == {}
    assert body["profile_edited_by"] == "小明"
    assert len(body["images"]) == 1 and body["images"][0].startswith("uploads/")
    assert body["image_items"][0]["thumb_url"].endswith("_thumb.jpg")

    assert len(body["matches"]) == 1
    match = body["matches"][0]
    assert match["match_label"] == "Q-1"
    assert match["record_count"] == 1  # 旧的被作废，只剩最新那条
    assert match["avg_score"] == 150.0
    assert isinstance(match["paths"], list)
    # 契约 §10.5：每场带 field_notes，没有就是 {}
    assert match["field_notes"] == {}

    aggregate = body["aggregate"]
    assert aggregate["matches_seen"] == 1
    assert aggregate["avg_score"] == 150.0
    assert aggregate["avg_score_n"] == 1
    assert aggregate["can_shoot_large_rate"] == 1.0
    assert aggregate["can_shoot_large_sample_n"] == 1
    assert aggregate["superseded_count"] == 1
    assert aggregate["rp_estimate"] is None
    assert aggregate["pick"] is None


def test_team_report_carries_field_notes(api, client):
    """契约 §10.5：matches[].field_notes 取同场各份答卷的并集（后填的覆盖先填的）。"""
    _seed(api)
    api.on_field(
        "20001", "Q-1", {"teleop_score": 100}, submitter="小明", field_notes={"teleop_score": "前半场"}
    )
    api.on_field(
        "20001", "Q-1", {"teleop_score": 120}, submitter="小红", field_notes={"summary": "后半场没油了"}
    )

    body = client.get("/api/report/team/20001").json()
    notes = body["matches"][0]["field_notes"]
    assert notes["teleop_score"] == "前半场"
    assert notes["summary"] == "后半场没油了"


def test_team_report_empty_team(api, client):
    _seed(api)
    body = client.get("/api/report/team/20002").json()
    assert body["profile"] == {}
    assert body["profile_field_notes"] == {}
    assert body["images"] == []
    assert body["matches"] == []
    assert body["aggregate"]["matches_seen"] == 0
    assert body["aggregate"]["avg_score"] is None
    assert body["aggregate"]["auto_stability"] is None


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
            "defense_rating": 4,
            "auto_paths": [PATH],
            "flower_owned": True,
            "collision_effect": ["drop"],
            "defense_points": {"points": [[0.2, 0.3]]},
            "pollen_zone_dots": {"points": [[0.5, 0.5]]},
            "teleop_cycles": 7,
        },
        field_notes={"teleop_score": "靠人多"},
    )
    api.off_field("20001", {"drivetrain": "catapult"})

    body = client.get("/api/report/tactic").json()
    assert body["next_match"]["match_label"] == "Q-1"
    assert body["next_match"]["opponents"] == ["20001"]
    assert len(body["opponents"]) == 1
    opponent = body["opponents"][0]
    assert opponent["team_key"] == "20001"
    assert opponent["profile"]["drivetrain"] == "catapult"
    # 旧键保留（标 deprecated），前端迁移期还要读
    assert opponent["capabilities"]["avg_score"] == 210.0
    assert opponent["capabilities"]["can_shoot_large_rate"] == 1.0
    assert opponent["capabilities"]["can_shoot_large_sample_n"] == 1
    assert len(opponent["paths"]["on_field"]) == 1
    assert opponent["paths"]["on_field"][0]["points"] == PATH

    # ---- v0.2 新增（契约 §10.6）----
    assert opponent["is_ally"] is False
    assert len(opponent["picks"]) == 1
    pick = opponent["picks"][0]
    assert pick["match_label"] == "Q-1"
    assert pick["auto_paths"] == [{"points": PATH}]
    # 契约 §10.6 示例：tap_dots 是数组 [{"points":[...]}]（库里历史对象形状由读取侧归一化）
    assert pick["defense_points"] == [{"points": [[0.2, 0.3]]}]
    assert pick["pollen_zone_dots"] == [{"points": [[0.5, 0.5]]}]
    assert pick["collision_effect"] == ["drop"]
    assert pick["teleop_cycles"] == 7
    assert opponent["flower_rate"] == 1.0 and opponent["flower_n"] == 1
    assert opponent["collision_score"] == 2.0
    assert opponent["collision_symptoms"] == {"yaw": 0, "drop": 1, "tip_over": 0}
    assert opponent["defense_points"] == [{"points": [[0.2, 0.3]]}]
    assert opponent["hot_zones"] == {"pollen": [{"points": [[0.5, 0.5]]}], "nectar": []}
    # D-141 / D-142：发射点未标注恒空；对手自动路径不返回
    assert opponent["auto_launch_zones"] == []
    assert opponent["auto_paths"] == []
    assert opponent["notes"]["summary"] is None
    assert opponent["notes"]["field_notes"] == {"teleop_score": "靠人多"}
    assert opponent["photo"] is None
    assert opponent["drivetrain"] == "catapult"


def test_tactic_ally_gets_auto_paths(api, client):
    """D-142：只有队友的自动路径才返回（对手的自动路线不外泄）。"""
    _seed(api)
    api.import_teams([("20009", "友军队", "", "")])
    client.patch("/api/teams/20009", json={"is_ally": True})
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "20009", "20001", "")])
    api.on_field("20009", "Q-1", {"auto_paths": [PATH]})

    body = client.get("/api/report/tactic").json()
    allies = {item["team_key"]: item for item in body["allies"]}
    assert allies["20009"]["auto_paths"] == [{"points": PATH}]
    assert allies["20009"]["is_ally"] is True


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


def test_pick_roundtrip(api, client):
    """契约 §10.7：PUT /api/report/pick/{team_key} 幂等 upsert，三键全空 = 清除。"""
    _seed(api)

    saved = client.put(
        "/api/report/pick/20001",
        json={"status": "picked", "stars": 4, "note": "控球稳", "updated_by": "队长"},
    )
    assert saved.status_code == 200, saved.text
    pick = saved.json()["pick"]
    assert pick["status"] == "picked"
    assert pick["stars"] == 4
    assert pick["note"] == "控球稳"
    assert pick["updated_by"] == "队长"
    assert pick["updated_at"]

    row = next(item for item in client.get("/api/report/overview").json()["rows"] if item["team_key"] == "20001")
    assert row["pick"]["status"] == "picked"

    # 幂等：再写一次只有一行
    client.put("/api/report/pick/20001", json={"status": "candidate", "stars": 2})
    from conftest import count, db_rows

    db = db_rows(client)
    try:
        assert count(db, "team_pick") == 1
    finally:
        db.close()

    cleared = client.put("/api/report/pick/20001", json={})
    assert cleared.status_code == 200
    assert cleared.json() == {"team_key": "20001", "pick": None}
    db = db_rows(client)
    try:
        assert count(db, "team_pick") == 0
    finally:
        db.close()

    # 错误路径（契约 §10.7 用小写机器码）
    assert client.put("/api/report/pick/30000", json={"stars": 3}).status_code == 404
    assert client.put("/api/report/pick/30000", json={"stars": 3}).json()["error"]["code"] == "team_not_found"
    assert client.put("/api/report/pick/20001", json={"stars": 9}).json()["error"]["code"] == "invalid_stars"
    assert client.put("/api/report/pick/20001", json={"status": "x"}).json()["error"]["code"] == "invalid_status"
    assert client.put("/api/report/pick/20001", json={"note": "长" * 501}).status_code == 400
