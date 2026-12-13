"""后端 v0.2 契约回归（docs/03 §10、docs/04 §13、docs/14 §5–§8、decisions/02）。

这个文件按任务清单逐条守门，旧测试里已有的细节不重复：

1. ``forms.json`` 升 ``0.2.0``、``direct`` 下线、on_field 分 part1/part2、新字段与删掉的旧字段；
2. 字段约束（热区 ≤10、路径 5×5、tips 0–20、1–5 打分、命中率 step=5）；
3. ``SCHEMA_VER = 4`` / ``team_pick``+``team_rp`` 表 / ``002``+``003``+``004`` 迁移脚本 /
   v1→v4、v2→v4 旧库原地升级；
4. ``field_notes`` 往返、未知 key、超长、空串删、PATCH 与 refill 浅合并、``edit_log``；
5. tips 合计 >20 的软标记（仍然保存）；
6. 报告三端点新形状（16 列顺序与 null 语义、单队聚合键、简报 picks 与队友门控）；
7. ``PUT /api/report/pick/{team_key}`` 与 ``direct`` 提交下线（历史仍可读）。
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from PIL import Image

from conftest import count, db_rows

REPO_ROOT = Path(__file__).resolve().parents[2]

# docs/03 §10.4：顺序也是契约，前端按这个顺序生成表头
OVERVIEW_COLUMNS = [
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

# docs/14 §5.3：自动阶段 6 题（auto_path_id 文字四选一已删）
PART1_CORE = [
    "auto_paths",
    "auto_park",
    "auto_shot_attempts",
    "auto_tips",
    "teleop_tips",
    "teleop_park",
]

# docs/14 §5.4：手动阶段 / 做球 18 题（顺序 = 填写顺序）
PART2_CORE = [
    "can_shoot_large",
    "ball_types",
    "pollen_zone_dots",
    "nectar_zone_dots",
    "pollen_accuracy",
    "nectar_accuracy",
    "total_accuracy",
    "score_focus",
    "collision_effect",
    "interference_score",
    "defense_points",
    "teleop_score",
    "defense_rating",
    "speed_rating",
    "ball_jam",
    "fault_observed",
    "flower_owned",
    "can_push_garden",
]


def _jpeg_bytes(size: tuple[int, int] = (480, 320), color: tuple[int, int, int] = (60, 120, 200)) -> bytes:
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def _forms(client) -> dict[str, Any]:
    return client.get("/api/config/forms").json()["forms"]


def _fields(form: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {field["key"]: field for field in form["fields"]}


# ---------------------------------------------------------------------- 1. forms.json
def test_forms_config_is_v020_without_direct(client):
    body = client.get("/api/config/forms").json()
    assert body["config_ver"] == "0.2.0"

    forms = body["forms"]
    assert list(forms) == ["on_field", "off_field"], "docs/03 §10.1：v0.2 只留 on_field / off_field"
    assert "direct" not in forms

    # D-124：首页入口叫「赛中观察 / 赛前观察」
    assert forms["on_field"]["label"] == "赛中观察"
    assert forms["off_field"]["label"] == "赛前观察"

    on = forms["on_field"]
    # D-161：撤掉 part1「赛中填」/ part2「赛后补」分区，全部题目一次展示（配置不再写 sections）
    assert "sections" not in on
    assert on["more_group_label"]

    fields = _fields(on)
    # docs/14 §5.3：自动路线只留点图，文字四选一删掉（历史 payload 只读映射成简报标签）
    assert "auto_path_id" not in fields

    # 题目顺序仍按时间轴：自动阶段 6 题 → 手动/做球 18 题（原 part1/part2 合并成一条断言）
    assert [f["key"] for f in on["fields"] if f.get("core")] == PART1_CORE + PART2_CORE
    assert not any("section" in f for f in on["fields"]), "D-161：字段不再挂 section"

    # 新字段 + 恢复的手动路线
    for key in ("ball_types", "interference_score", "defense_points", "teleop_cycles", "teleop_route", "teleop_paths"):
        assert key in fields, key
    # 删掉的旧字段（D-133～D-135）
    for key in ("pollen_zone", "nectar_zone", "defense_positions", "interference_effect"):
        assert key not in fields, key
    # summary 放最后、且是可选（不计进度）
    assert on["fields"][-1]["key"] == "summary"
    assert on["fields"][-1].get("core") is False

    # 每题「+」补充文字默认开启（契约 §10.1 notes 默认 true）；summary 是整段说明，不挂「+」
    for field in on["fields"]:
        if field["key"] == "summary":
            assert field.get("notes") is False
            continue
        assert field.get("notes", True) is True, field["key"]


def test_off_field_has_exactly_three_payload_fields(client):
    off = _forms(client)["off_field"]
    fields = _fields(off)
    assert [field["key"] for field in off["fields"]] == ["pit_photos", "drivetrain", "oral_note"]

    photos = fields["pit_photos"]
    assert photos["type"] == "image" and photos["max_count"] == 5
    assert photos.get("required", True) is False

    drivetrain = fields["drivetrain"]
    assert drivetrain["type"] == "single_choice"
    primaries = {option["key"] for option in drivetrain["options"] if option.get("primary")}
    others = {option["key"] for option in drivetrain["options"] if option.get("group") == "other"}
    assert primaries == {"mecanum", "swerve"}
    assert others == {"x_drive", "tank", "unclear"}
    assert (
        drivetrain.get("other_group_label") == "其他"
        or off.get("other_group_label") == "其他"
        or off.get("more_group_label") == "其他"
    )

    oral = fields["oral_note"]
    assert oral["type"] == "text" and oral["max_length"] == 1000


# ---------------------------------------------------------------------- 2. 字段约束
def test_forms_field_constraints_match_contract(client):
    on = _fields(_forms(client)["on_field"])

    for key in ("pollen_zone_dots", "nectar_zone_dots", "defense_points"):
        assert on[key]["type"] == "tap_dots", key
        assert on[key]["max_points"] == 10, key
    # D-155：自动路径每张表只填 1 条、每条最多 20 点；D-138：手动路径仍是 5 条 × 5 点。
    # 两者的 max_paths 都留 5——那是存储/读取侧容量（历史多条记录照读），不写迁移。
    assert on["auto_paths"]["type"] == "path_list"
    assert on["auto_paths"]["max_paths"] == 5 and on["auto_paths"]["max_points_per_path"] == 20
    assert on["auto_paths"]["allow_multiple_paths"] is False
    assert on["teleop_paths"]["type"] == "path_list"
    assert on["teleop_paths"]["max_paths"] == 5 and on["teleop_paths"]["max_points_per_path"] == 5
    assert on["teleop_paths"]["allow_multiple_paths"] is True
    for key in ("auto_tips", "teleop_tips"):
        assert (on[key]["min"], on[key]["max"]) == (0, 20), key
    for key in ("defense_rating", "speed_rating", "interference_score"):
        assert (on[key]["min"], on[key]["max"]) == (1, 5), key
    for key in ("pollen_accuracy", "nectar_accuracy", "total_accuracy"):
        assert on[key]["step"] == 5, key
    assert (on["teleop_cycles"]["min"], on["teleop_cycles"]["max"], on["teleop_cycles"]["step"]) == (0, 20, 1)

    assert on["ball_types"]["type"] == "single_choice"
    assert {option["key"] for option in on["ball_types"]["options"]} == {"small", "large", "both"}
    # docs/14 §5.2.6：做球种类联动隐藏热区题
    assert on["pollen_zone_dots"]["hidden_when"]["field"] == "ball_types"
    assert on["nectar_zone_dots"]["hidden_when"]["field"] == "ball_types"


# ---------------------------------------------------------------------- 3. schema / 迁移
def test_schema_module_is_v4_and_migrations_exist():
    from app.db import schema as schema_module

    # v4（docs/04 §14，D-164）：team_rp 官方 RP 快照；v3 已删 team.city/organization
    assert schema_module.SCHEMA_VER == 4

    ddl = "\n".join(schema_module.DDL)
    assert "CREATE TABLE IF NOT EXISTS team_pick" in ddl
    for column in ("team_key", "status", "stars", "note", "updated_by", "updated_at"):
        assert column in ddl
    # docs/04 §14：一队一行的官方场均 RP 快照
    assert "CREATE TABLE IF NOT EXISTS team_rp" in ddl
    rp_columns = re.search(r"CREATE TABLE IF NOT EXISTS team_rp \((.*?)\n    \)", ddl, re.S)
    assert rp_columns is not None, "team_rp 建表语句必须存在"
    for column in ("team_key", "event_code", "rank", "rp", "matches_played", "source", "updated_at"):
        assert column in rp_columns.group(1)
    # docs/04 §13.1：新库一次建到位
    assert "field_notes" in ddl
    team_ddl = re.search(r"CREATE TABLE IF NOT EXISTS team \((.*?)\n    \)", ddl, re.S)
    assert team_ddl is not None, "team 建表语句必须存在"
    assert "city" not in team_ddl.group(1)
    assert "organization" not in team_ddl.group(1)

    migration = REPO_ROOT / "db" / "migrations" / "002_field_notes_and_team_pick.sql"
    assert migration.is_file(), "docs/04 §13 的迁移脚本必须存在"
    text = migration.read_text(encoding="utf-8")
    assert "ALTER TABLE raw_response ADD COLUMN field_notes TEXT" in text
    assert "CREATE TABLE IF NOT EXISTS team_pick" in text
    assert "user_version" in text

    v3_migration = REPO_ROOT / "db" / "migrations" / "003_drop_team_city_org.sql"
    assert v3_migration.is_file(), "docs/04 §13.7 的迁移脚本必须存在"
    v3_text = v3_migration.read_text(encoding="utf-8")
    assert "ALTER TABLE team DROP COLUMN city" in v3_text
    assert "ALTER TABLE team DROP COLUMN organization" in v3_text
    assert "user_version = 3" in v3_text

    v4_migration = REPO_ROOT / "db" / "migrations" / "004_team_rp.sql"
    assert v4_migration.is_file(), "docs/04 §14 的迁移脚本必须存在"
    v4_text = v4_migration.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS team_rp" in v4_text
    assert "PRAGMA user_version = 4" in v4_text


V1_RAW_RESPONSE = """
CREATE TABLE raw_response (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    form_type      TEXT NOT NULL CHECK (form_type IN ('on_field', 'off_field', 'direct')),
    team_key       TEXT NOT NULL,
    match_label    TEXT,
    submitter      TEXT NOT NULL,
    payload        TEXT NOT NULL,
    is_superseded  INTEGER NOT NULL DEFAULT 0,
    pending_media  INTEGER NOT NULL DEFAULT 0,
    flagged        INTEGER NOT NULL DEFAULT 0,
    flag_reason    TEXT,
    client_ip      TEXT,
    user_agent     TEXT,
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)
"""


def test_v1_database_upgrades_in_place(tmp_path):
    """docs/04 §13.5：老库原地加列/建表，不重建表、不丢行、写 user_version=4。"""
    from app.db import schema as schema_module

    db_file = tmp_path / "v1.db"
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    conn.execute(V1_RAW_RESPONSE)
    conn.execute(
        "INSERT INTO raw_response (form_type, team_key, submitter, payload) VALUES ('direct', '20001', '老队员', ?)",
        (json.dumps({"t_text": "历史直报"}, ensure_ascii=False),),
    )
    conn.execute("PRAGMA user_version = 1")
    conn.commit()

    schema_module.init_db(conn, "0.2.0")

    columns = {row[1] for row in conn.execute("PRAGMA table_info(raw_response)")}
    assert "field_notes" in columns, "v1 旧库必须补上 field_notes 列"
    assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 4
    assert conn.execute("SELECT count(*) FROM raw_response").fetchone()[0] == 1, "升级不许丢数据"
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "team_pick" in tables
    pick_columns = {row[1] for row in conn.execute("PRAGMA table_info(team_pick)")}
    assert {"team_key", "status", "stars", "note", "updated_by", "updated_at"} <= pick_columns
    # docs/04 §14（D-164）：v4 新表在建表时自动补齐，老库升级后为空、等后台导入
    assert "team_rp" in tables
    rp_columns = {row[1] for row in conn.execute("PRAGMA table_info(team_rp)")}
    assert {"team_key", "event_code", "rank", "rp", "matches_played", "source", "updated_at"} <= rp_columns

    # 幂等：重复初始化不重建、不丢行
    schema_module.init_db(conn, "0.2.0")
    assert conn.execute("SELECT count(*) FROM raw_response").fetchone()[0] == 1
    conn.close()


# ---------------------------------------------------------------------- 4. field_notes

V2_TEAM = """
CREATE TABLE team (
    team_key     TEXT PRIMARY KEY,
    team_name    TEXT NOT NULL,
    city         TEXT,
    organization TEXT,
    is_ally      INTEGER NOT NULL DEFAULT 0,
    is_rival     INTEGER NOT NULL DEFAULT 0,
    note         TEXT,
    created_at   TEXT,
    updated_at   TEXT
)
"""


def test_v2_database_drops_team_city_organization_in_place(tmp_path):
    """docs/04 §13.7：v2 库原地删两列，team 行不丢、其它表不受影响。"""
    from app.db import schema as schema_module

    db_file = tmp_path / "v2.db"
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    conn.execute(V2_TEAM)
    conn.execute(
        "INSERT INTO team (team_key, team_name, city, organization) VALUES ('20001', '老队伍', '广州', '广雅中学')"
    )
    conn.execute("PRAGMA user_version = 2")
    conn.commit()

    schema_module.init_db(conn, "0.2.0")

    columns = {row[1] for row in conn.execute("PRAGMA table_info(team)")}
    assert "city" not in columns
    assert "organization" not in columns
    assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 4
    row = conn.execute("SELECT * FROM team").fetchone()
    assert row["team_key"] == "20001" and row["team_name"] == "老队伍", "升级不许丢行"

    schema_module.init_db(conn, "0.2.0")  # 幂等
    assert conn.execute("SELECT count(*) FROM team").fetchone()[0] == 1
    conn.close()


def test_field_notes_roundtrip_validation_and_edit_log(api, client):
    api.seed_two_teams()
    created = api.off_field(
        "20001",
        {"drivetrain": "swerve"},
        field_notes={"drivetrain": "新换的底盘，比上一版快"},
    ).json()
    assert created["updated_field_notes"] == ["drivetrain"]

    items = client.get(
        "/api/responses",
        params={"mode": "current_profile", "team_key": "20001", "form_type": "off_field"},
    ).json()["items"]
    assert items[0]["field_notes"] == {"drivetrain": "新换的底盘，比上一版快"}

    # 未知 key → 400 unknown_field_key
    def submit(notes: dict[str, Any]):
        return client.post(
            "/api/responses",
            json={
                "form_type": "off_field",
                "team_key": "20001",
                "submitter": "小明",
                "payload": {},
                "field_notes": notes,
            },
        )

    unknown = submit({"no_such_field": "x"})
    assert unknown.status_code == 400
    assert unknown.json()["error"]["code"] == "unknown_field_key"

    # 单条 >2000 字 → 400 note_too_long；恰好 2000 字放行
    too_long = submit({"oral_note": "字" * 2001})
    assert too_long.status_code == 400
    assert too_long.json()["error"]["code"] == "note_too_long"
    longest = submit({"oral_note": "字" * 2000})
    assert longest.status_code == 201, longest.text

    # PATCH：浅合并；空串删 key；edit_log 记 field_notes.<key>
    patched = client.patch(
        f"/api/responses/{created['id']}",
        json={
            "edited_by": "小红",
            "payload": {"oral_note": "补一句"},
            "field_notes": {"drivetrain": "", "oral_note": "口述补充"},
        },
    )
    assert patched.status_code == 200, patched.text
    # 删 key 与改 key 都算「动过」，逐条写 edit_log
    assert set(patched.json()["updated_field_notes"]) == {"drivetrain", "oral_note"}
    db = db_rows(client)
    row = db.execute("SELECT field_notes FROM raw_response WHERE id = ?", (created["id"],)).fetchone()
    assert json.loads(row["field_notes"]) == {"oral_note": "口述补充"}, "空串必须删掉 key，其余保留"
    logged = {item["field_key"] for item in db.execute("SELECT field_key FROM edit_log WHERE response_id = ?", (created["id"],))}
    assert "field_notes.drivetrain" in logged
    assert "field_notes.oral_note" in logged

    # refill（off_field = 改同一份档案）：再浅合并一次
    refilled = client.post(
        f"/api/responses/{created['id']}/refill",
        json={"submitter": "小明", "field_notes": {"drivetrain": "又换回 mecanum"}},
    )
    assert refilled.status_code == 201, refilled.text
    body = refilled.json()
    assert body["mode"] == "edit"
    assert body["field_notes"] == {"oral_note": "口述补充", "drivetrain": "又换回 mecanum"}

    # 不传 field_notes 时保留原值（幂等）
    again = client.post(f"/api/responses/{created['id']}/refill", json={"submitter": "小明"})
    assert again.status_code == 201
    assert again.json()["field_notes"] == {"oral_note": "口述补充", "drivetrain": "又换回 mecanum"}


# ---------------------------------------------------------------------- 5. tips 软标记
def test_tips_sum_over_20_is_flagged_but_saved(api, client):
    api.seed_two_teams()

    resp = api.on_field("20001", "Q-1", {"auto_tips": 15, "teleop_tips": 10})
    assert resp.status_code == 201
    body = resp.json()
    assert body["flagged"] is True
    assert "tips_sum_over_20" in (body["flag_reason"] or "")

    db = db_rows(client)
    row = db.execute("SELECT flagged, flag_reason FROM raw_response WHERE id = ?", (body["id"],)).fetchone()
    assert row["flagged"] == 1
    assert "tips_sum_over_20" in row["flag_reason"]

    # 恰好 20 不算超：不标
    edge = api.on_field("20002", "Q-1", {"auto_tips": 10, "teleop_tips": 10}).json()
    assert edge["flagged"] is False

    # 软标记只是提示，记录仍然进报表
    rows = {item["team_key"]: item for item in client.get("/api/report/overview").json()["rows"]}
    assert rows["20001"]["record_count"] == 1


# ---------------------------------------------------------------------- 6. 总览
def test_overview_sixteen_columns_and_null_semantics(api, client):
    api.seed_two_teams()
    body = client.get("/api/report/overview").json()

    assert body["columns"] == OVERVIEW_COLUMNS, "列顺序是契约（docs/03 §10.4）"
    assert len(body["columns"]) == 16

    rows = {row["team_key"]: row for row in body["rows"]}
    assert set(rows) == {"19725", "20001", "20002"}

    bare = rows["20002"]  # 一条记录都没有
    assert bare["category"] == "unknown"
    assert bare["photo"] is None and bare["drivetrain"] is None
    assert bare["match_order"] is None
    assert bare["pick"] is None
    for key in (
        "auto_stability",
        "avg_teleop_cycles",
        "last60_flower_rate",
        "avg_pollen_accuracy",
        "avg_nectar_accuracy",
        "avg_total_accuracy",
        "collision_score",
        "defense_score",
        "speed_score",
        "interference_score",
        "rp_estimate",
        "avg_near_accuracy",
        "avg_far_accuracy",
    ):
        assert bare[key] is None, f"{key} 无数据必须 null，不能是 0"
    for key in (
        "auto_stability_n",
        "avg_teleop_cycles_n",
        "last60_flower_n",
        "avg_pollen_accuracy_n",
        "avg_nectar_accuracy_n",
        "avg_total_accuracy_n",
        "collision_score_n",
        "defense_score_n",
        "speed_score_n",
        "interference_score_n",
        "avg_near_accuracy_n",
        "avg_far_accuracy_n",
    ):
        assert bare[key] == 0, key
    assert bare["record_count"] == 0
    assert bare["last60_flower"] in (None, False)

    # rp_estimate / 近远命中：契约要求恒 null + TODO
    assert bare["rp_estimate"] is None
    assert bare["avg_near_accuracy"] is None and bare["avg_far_accuracy"] is None


def test_overview_row_values_photo_drivetrain_pick_category(api, client):
    api.seed_two_teams()
    client.patch("/api/teams/19725", json={"is_ally": True})
    client.patch("/api/teams/20001", json={"is_rival": True})
    api.import_matches([("Q-1", "1", "2099-12-12 09:00", "20001", "", "19725", "")])

    on_field = api.on_field(
        "20001",
        "Q-1",
        {
            "auto_park": True,
            "auto_tips": 1,
            "teleop_tips": 1,
            "teleop_cycles": 4,
            "score_focus": "flower",
            "pollen_accuracy": 60,
            "collision_effect": ["drop"],
        },
    ).json()
    profile = api.off_field("20001", {"drivetrain": "mecanum"}).json()

    # 最新 off_field 首图 → 报告「照片」列（320 缩略图）
    uploaded = client.post(
        f"/api/responses/{profile['id']}/images",
        files=[("files", ("pit.jpg", _jpeg_bytes(), "image/jpeg"))],
    )
    assert uploaded.status_code == 200, uploaded.text
    photo = uploaded.json()["uploaded"][0]

    pick = client.put(
        "/api/report/pick/20001",
        json={"status": "candidate", "stars": 4, "note": "先问一嘴", "updated_by": "队长"},
    )
    assert pick.status_code == 200, pick.text

    rows = {item["team_key"]: item for item in client.get("/api/report/overview").json()["rows"]}
    rival = rows["20001"]
    assert rival["category"] == "rival"
    assert rival["team_name"] == "对手甲"
    assert rival["match_order"].startswith("2099-12-12")
    # 底盘：最新 off_field 优先
    assert rival["drivetrain"] == "mecanum"
    assert rival["photo"]["rel_path"] == photo["rel_path"]
    assert rival["photo"]["thumb_rel_path"].endswith("_thumb.jpg")
    # 自动稳定：auto_park=True → 满分 5，样本 1
    assert rival["auto_stability"] == 5
    assert rival["auto_stability_n"] == 1
    assert rival["avg_teleop_cycles"] == 4.0 and rival["avg_teleop_cycles_n"] == 1
    assert rival["last60_flower"] is True
    assert rival["last60_flower_rate"] == 1.0 and rival["last60_flower_n"] == 1
    assert rival["avg_pollen_accuracy"] == 60.0 and rival["avg_pollen_accuracy_n"] == 1
    assert rival["collision_score"] == 2.0 and rival["collision_score_n"] == 1  # drop = 掉球
    assert rival["pick"]["status"] == "candidate" and rival["pick"]["stars"] == 4
    assert rival["rp_estimate"] is None

    ally = rows["19725"]
    assert ally["category"] == "ally"
    assert ally["record_count"] == 0


# ---------------------------------------------------------------------- 7. 单队报告
def test_team_report_field_notes_and_aggregate_keys(api, client):
    api.seed_two_teams()
    api.on_field(
        "20001",
        "Q-1",
        {"auto_park": True, "auto_tips": 1, "teleop_tips": 1, "teleop_cycles": 3, "score_focus": "flower"},
        field_notes={"auto_park": "压线了，裁判没吹"},
    )
    api.on_field(
        "20001",
        "Q-2",
        {"auto_park": False, "auto_tips": 2, "teleop_tips": 2, "teleop_cycles": 6},
        field_notes={"teleop_cycles": "末段电池掉了"},
    )
    api.off_field("20001", {"drivetrain": "swerve"}, field_notes={"drivetrain": "换了新底盘"})

    body = client.get("/api/report/team/20001").json()

    matches = body["matches"]
    assert [item["match_label"] for item in matches] == ["Q-1", "Q-2"]
    assert all("field_notes" in item for item in matches)
    assert matches[0]["field_notes"] == {"auto_park": "压线了，裁判没吹"}
    assert matches[1]["field_notes"] == {"teleop_cycles": "末段电池掉了"}

    profile = body["profile"]
    assert profile["field_notes"] == {"drivetrain": "换了新底盘"}
    assert body["profile_field_notes"] == profile["field_notes"]

    aggregate = body["aggregate"]
    for key in (
        "auto_stability",
        "auto_stability_n",
        "avg_teleop_cycles",
        "avg_teleop_cycles_n",
        "last60_flower",
        "last60_flower_rate",
        "last60_flower_n",
        "avg_pollen_accuracy",
        "avg_pollen_accuracy_n",
        "avg_nectar_accuracy",
        "avg_nectar_accuracy_n",
        "avg_total_accuracy",
        "avg_total_accuracy_n",
        "collision_score",
        "collision_score_n",
        "defense_score",
        "defense_score_n",
        "speed_score",
        "speed_score_n",
        "interference_score",
        "interference_score_n",
        "avg_near_accuracy",
        "avg_near_accuracy_n",
        "avg_far_accuracy",
        "avg_far_accuracy_n",
        "rp_estimate",
        "pick",
        "matches_seen",
        "avg_score",
        "superseded_count",
    ):
        assert key in aggregate, key

    assert aggregate["avg_teleop_cycles"] == 4.5 and aggregate["avg_teleop_cycles_n"] == 2
    assert aggregate["last60_flower"] is True
    # 只有填了 score_focus 的那场计入比例（缺字段不算 0）
    assert aggregate["last60_flower_rate"] == 1.0 and aggregate["last60_flower_n"] == 1
    assert aggregate["avg_pollen_accuracy"] is None and aggregate["avg_pollen_accuracy_n"] == 0
    assert aggregate["rp_estimate"] is None
    assert aggregate["pick"] is None
    assert aggregate["matches_seen"] == 2


# ---------------------------------------------------------------------- 8. 简报
def test_tactic_picks_taps_and_ally_gating(api, client):
    api.seed_two_teams()
    api.import_teams([("20009", "友军队")])
    client.patch("/api/teams/20009", json={"is_ally": True})
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "20009", "20001", "")])

    auto_path = [[0.1, 0.1], [0.5, 0.5]]
    teleop_path = [[0.2, 0.8], [0.7, 0.3]]
    api.on_field(
        "20001",
        "Q-1",
        {
            "auto_paths": [{"points": auto_path}],
            "teleop_paths": [{"points": teleop_path}],
            "pollen_zone_dots": [[0.5, 0.5]],
            "nectar_zone_dots": [[0.3, 0.3]],
            "defense_points": [[0.2, 0.3]],
            "collision_effect": ["drop", "yaw"],
            "flower_owned": True,
            "auto_tips": 1,
            "teleop_tips": 1,
            "summary": "爱守中路",
        },
        field_notes={"collision_effect": "被撞后航向偏了"},
    )
    api.on_field("20009", "Q-1", {"auto_paths": [{"points": auto_path}], "auto_tips": 1, "teleop_tips": 1})

    body = client.get("/api/report/tactic").json()
    cards = {item["team_key"]: item for item in body["opponents"] + body["allies"]}

    opponent = cards["20001"]
    assert opponent["is_ally"] is False
    for key in (
        "picks",
        "flower_rate",
        "flower_n",
        "collision_score",
        "collision_symptoms",
        "defense_points",
        "hot_zones",
        "auto_launch_zones",
        "teleop_paths",
        "auto_paths",
        "notes",
        "profile",
        "photos",
    ):
        assert key in opponent, key

    assert len(opponent["picks"]) == 1
    pick = opponent["picks"][0]
    assert pick["match_label"] == "Q-1"
    assert pick["auto_paths"] == [{"points": auto_path}]
    assert pick["teleop_paths"] == [{"points": teleop_path}]
    # docs/03 §10.6：几何字段一律数组形状（不是单个对象）
    assert pick["pollen_zone_dots"] == [{"points": [[0.5, 0.5]]}]
    assert pick["nectar_zone_dots"] == [{"points": [[0.3, 0.3]]}]
    assert pick["defense_points"] == [{"points": [[0.2, 0.3]]}]
    assert pick["collision_effect"] == ["drop", "yaw"]

    assert opponent["flower_rate"] == 1.0 and opponent["flower_n"] == 1
    assert opponent["collision_score"] == 2.0
    assert opponent["collision_symptoms"] == {"yaw": 1, "drop": 1, "tip_over": 0}
    assert opponent["defense_points"] == [{"points": [[0.2, 0.3]]}]
    assert opponent["hot_zones"] == {
        "pollen": [{"points": [[0.5, 0.5]]}],
        "nectar": [{"points": [[0.3, 0.3]]}],
    }
    assert opponent["auto_launch_zones"] == []
    assert opponent["teleop_paths"] == [{"points": teleop_path}]
    # D-142：对手的自动路线不外泄
    assert opponent["auto_paths"] == []
    assert opponent["notes"] == {"summary": "爱守中路", "field_notes": {"collision_effect": "被撞后航向偏了"}}

    ally = cards["20009"]
    assert ally["is_ally"] is True
    assert ally["auto_paths"] == [{"points": auto_path}]


def test_tactic_normalizes_legacy_object_dots(api, client):
    """库内历史 shape 是对象 {points:[...]} 时，读出来也要归一成 [{"points":[...]}]。"""
    api.seed_two_teams()
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")])
    created = api.on_field("20001", "Q-1", {"pollen_zone_dots": [[0.4, 0.4]]}).json()

    db = db_rows(client)
    row = db.execute("SELECT payload FROM raw_response WHERE id = ?", (created["id"],)).fetchone()
    payload = json.loads(row["payload"])
    payload["pollen_zone_dots"] = {"points": [[0.4, 0.4]]}  # 模拟 v0.1 存量
    db.execute("UPDATE raw_response SET payload = ? WHERE id = ?", (json.dumps(payload, ensure_ascii=False), created["id"]))
    db.commit()

    card = next(item for item in client.get("/api/report/tactic").json()["opponents"] if item["team_key"] == "20001")
    assert card["picks"][0]["pollen_zone_dots"] == [{"points": [[0.4, 0.4]]}]
    assert card["hot_zones"]["pollen"] == [{"points": [[0.4, 0.4]]}]


# ---------------------------------------------------------------------- 9. 建议选盟
def test_pick_upsert_clear_and_errors(api, client):
    api.seed_two_teams()

    first = client.put(
        "/api/report/pick/20001",
        json={"status": "candidate", "stars": 4, "note": "第二轮优先问", "updated_by": "队长"},
    )
    assert first.status_code == 200, first.text
    pick = first.json()["pick"]
    assert pick["status"] == "candidate" and pick["stars"] == 4 and pick["note"] == "第二轮优先问"
    assert pick["updated_at"]

    # 幂等 upsert：同一队只有一行
    second = client.put("/api/report/pick/20001", json={"status": "picked", "stars": 5})
    assert second.status_code == 200
    assert second.json()["pick"]["status"] == "picked"
    assert second.json()["pick"]["stars"] == 5
    assert second.json()["pick"]["note"] is None
    assert count(db_rows(client), "team_pick") == 1

    # 总览里 pick 联动
    row = next(item for item in client.get("/api/report/overview").json()["rows"] if item["team_key"] == "20001")
    assert row["pick"]["status"] == "picked" and row["pick"]["stars"] == 5

    # 三键全空 = 清除（删行）
    cleared = client.put("/api/report/pick/20001", json={"status": None, "stars": None, "note": None})
    assert cleared.status_code == 200
    assert cleared.json() == {"team_key": "20001", "pick": None}
    assert count(db_rows(client), "team_pick") == 0

    # 未知队伍 → 404 team_not_found
    missing = client.put("/api/report/pick/99999", json={"status": "picked"})
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "team_not_found"

    # stars 越界 → 400 invalid_stars
    for bad in (0, 6):
        resp = client.put("/api/report/pick/20001", json={"stars": bad})
        assert resp.status_code == 400, bad
        assert resp.json()["error"]["code"] == "invalid_stars"

    # status 不在枚举里 → 400 invalid_status
    bad_status = client.put("/api/report/pick/20001", json={"status": "maybe"})
    assert bad_status.status_code == 400
    assert bad_status.json()["error"]["code"] == "invalid_status"


# ---------------------------------------------------------------------- 10. direct 下线
def test_direct_form_submit_rejected_but_history_readable(api, client):
    api.seed_two_teams()
    db = db_rows(client)
    db.execute(
        "INSERT INTO raw_response (form_type, team_key, submitter, payload) VALUES ('direct', '20001', '老队员', ?)",
        (json.dumps({"t_text": "历史直报"}, ensure_ascii=False),),
    )
    db.commit()

    # 历史仍可读（D-077：不能因为表单下线就看不到老数据；读法仍要显式给 mode）
    listed = client.get(
        "/api/responses", params={"mode": "all_records", "form_type": "direct"}
    ).json()
    assert listed["total"] == 1
    assert listed["items"][0]["form_type"] == "direct"
    assert listed["items"][0]["payload"]["t_text"] == "历史直报"

    # 提交被拒
    resp = client.post(
        "/api/responses",
        json={"form_type": "direct", "team_key": "20001", "submitter": "小明", "payload": {"t_text": "x"}},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "unknown_form_type"
