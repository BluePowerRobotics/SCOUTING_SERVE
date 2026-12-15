"""冲突裁决（2026-12-15 用户裁决）：独立 JSON 存储 + 冲突枚举 + 报告覆盖。

覆盖点：
- verdicts.json 读写/同键覆盖/撤销/文件缺失/损坏显式报错/原子写无临时文件残留；
- 冲突列表：热区字段（pollen_zone_dots / defense_points）也参与、多选子集合并 merged、
  空值忽略、group_by=team|match 两种视角与确定性排序；
- 仅管理员（公共口令令牌 403）、PUT 校验失败（未知字段/类型不符/图片字段/空值）、
  match_label 空白归一化为 null、同键 PUT 即改判；
- 报告：tactic 的 verdicts、已裁决字段从 conflicts 移除（conflicts_total 同步）、
  热区/防守点/档案字段覆盖、多场次取 decided_at 最新；team 报告 verdicts + verdict_fields；
- 裁决不写 scouting.db（表清单无 verdict 表、raw_response 不变、数据库文件 mtime 不变）。
"""

from __future__ import annotations

import json

import pytest

from conftest import ADMIN_CODE, count, db_rows

TAPS_A = {"points": [[0.1, 0.2]]}
TAPS_B = {"points": [[0.8, 0.9]]}
TAPS_C = {"points": [[0.4, 0.4]]}
TAPS_D = {"points": [[0.6, 0.6]]}
TAPS_E = {"points": [[0.9, 0.9]]}
DPTS_A = {"points": [[0.2, 0.2]]}
DPTS_B = {"points": [[0.7, 0.7]]}


def _verdicts_path(client):
    return client.runtime_root / "data" / "verdicts.json"


def _seed_teams_and_matches(api):
    api.seed_two_teams()  # 19725 我方队 / 20001 对手甲 / 20002 对手乙
    api.import_matches(
        [
            ("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", ""),
            ("Q-2", "2", "2099-12-10 09:40", "19725", "", "20002", ""),
        ]
    )


def _insert_raw_row(client, *, form_type, team_key, match_label, submitter, payload):
    """直接往 raw_response 插一条历史记录（接口对 off_field 是「编辑档案」不会留第二条）。"""
    db = db_rows(client)
    db.execute(
        "INSERT INTO raw_response (form_type, team_key, match_label, submitter, payload) "
        "VALUES (?, ?, ?, ?, ?)",
        (form_type, team_key, match_label, submitter, json.dumps(payload, ensure_ascii=False)),
    )
    db.commit()
    db.close()


def _seed_conflicts(api, client):
    """两支队伍各造一点冲突：热区字段、单选、多选子集、档案字段。"""
    _seed_teams_and_matches(api)
    # 20001 / Q-1：ball_types 单选冲突 + pollen_zone_dots 热区冲突；score_focus 相同不算冲突
    api.on_field(
        "20001",
        "Q-1",
        {"ball_types": "small", "pollen_zone_dots": TAPS_A, "score_focus": "flower"},
        submitter="金熙",
    )
    api.on_field(
        "20001",
        "Q-1",
        {"ball_types": "large", "pollen_zone_dots": TAPS_B, "score_focus": "flower"},
        submitter="何昊伦",
    )
    # 20002 / Q-2（Q-2 是 19725 vs 20002）：collision_effect 多选子集合并（merged）+ defense_points 热区冲突
    api.on_field(
        "20002",
        "Q-2",
        {"collision_effect": ["drop"], "defense_points": DPTS_A},
        submitter="甲",
    )
    api.on_field(
        "20002",
        "Q-2",
        {"collision_effect": ["drop", "yaw"], "defense_points": DPTS_B},
        submitter="乙",
    )
    # 20001 档案（match_label 为空）：drivetrain 冲突（接口的 off_field 编辑会把第二条并进同一行，
    # 所以第二条历史记录直接入库模拟旧数据）
    api.off_field("20001", {"drivetrain": "mecanum"}, submitter="甲")
    _insert_raw_row(
        client,
        form_type="off_field",
        team_key="20001",
        match_label=None,
        submitter="乙",
        payload={"drivetrain": "swerve"},
    )


def _put(client, admin_headers, **body):
    return client.put("/api/admin/verdicts", json=body, headers=admin_headers)


def _fields_by_key(conflict_item):
    return {field["field"]: field for field in conflict_item["fields"]}


# ---------------------------------------------------------------------- 存储（core.verdicts）
def test_verdicts_path_follows_data_root(runtime_root):
    from app import paths

    assert paths.verdicts_path() == runtime_root / "data" / "verdicts.json"


def test_load_verdicts_missing_file_is_empty(runtime_root):
    from app.core import verdicts

    assert not runtime_root.exists()
    assert verdicts.load_verdicts() == []


def test_set_verdict_writes_file_and_overwrites_same_key(auth_setup):
    from app.core import verdicts
    from app.paths import verdicts_path

    path = verdicts_path()
    first = verdicts.set_verdict(
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="ball_types",
        value="small",
        custom=False,
        decided_by="管理员",
        decided_at="2026-12-15T01:00:00Z",
    )
    assert first["decided_at"] == "2026-12-15T01:00:00Z"
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["version"] == 1
    assert len(doc["items"]) == 1
    assert set(doc["items"][0]) == set(verdicts.VERDICT_FIELDS)

    # 同键（match_label 首尾空白 / 空串与 null 等价）PUT 覆盖 = 改判，列表长度不变
    updated = verdicts.set_verdict(
        team_key="20001",
        form_type="on_field",
        match_label=" Q-1 ",
        field="ball_types",
        value="large",
        custom=True,
        decided_by="管理员2",
        decided_at="2026-12-15T02:00:00Z",
    )
    items = verdicts.load_verdicts()
    assert len(items) == 1
    assert items[0]["value"] == "large"
    assert items[0]["custom"] is True
    assert items[0]["decided_by"] == "管理员2"
    assert items[0]["match_label"] == "Q-1"
    assert updated["decided_at"] == "2026-12-15T02:00:00Z"

    # 空串与 null 等价：归到同一条
    verdicts.set_verdict(
        team_key="20001",
        form_type="off_field",
        match_label="",
        field="drivetrain",
        value="mecanum",
        custom=False,
        decided_by="管理员",
        decided_at="2026-12-15T03:00:00Z",
    )
    verdicts.set_verdict(
        team_key="20001",
        form_type="off_field",
        match_label=None,
        field="drivetrain",
        value="swerve",
        custom=False,
        decided_by="管理员",
        decided_at="2026-12-15T04:00:00Z",
    )
    items = verdicts.load_verdicts()
    assert len(items) == 2
    off = next(item for item in items if item["form_type"] == "off_field")
    assert off["match_label"] is None and off["value"] == "swerve"

    # 原子写：目录里不残留临时文件
    assert list(path.parent.glob("verdicts.json.*")) == []
    assert path.exists()


def test_remove_verdict_is_idempotent(auth_setup):
    from app.core import verdicts

    verdicts.set_verdict(
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="ball_types",
        value="small",
        custom=False,
        decided_by="管理员",
        decided_at="2026-12-15T01:00:00Z",
    )
    assert verdicts.remove_verdict("20001", "on_field", "Q-1", "ball_types") is True
    assert verdicts.load_verdicts() == []
    # 再删一次：幂等，不报错、不写文件
    assert verdicts.remove_verdict("20001", "on_field", "Q-1", "ball_types") is False
    # 空串 / 空白 match_label 与 null 等价
    verdicts.set_verdict(
        team_key="20001",
        form_type="off_field",
        match_label=None,
        field="drivetrain",
        value="mecanum",
        custom=False,
        decided_by="管理员",
        decided_at="2026-12-15T01:00:00Z",
    )
    assert verdicts.remove_verdict("20001", "off_field", "   ", "drivetrain") is True
    assert verdicts.load_verdicts() == []


def test_corrupt_verdicts_file_reports_explicit_error(auth_setup):
    from app.core import verdicts
    from app.core.errors import ApiError
    from app.paths import verdicts_path

    path = verdicts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{不是合法 JSON", encoding="utf-8")
    with pytest.raises(ApiError) as excinfo:
        verdicts.load_verdicts()
    error = excinfo.value
    assert error.status_code == 500
    assert error.code == "VERDICTS_CORRUPT"
    assert str(path) in error.message
    assert "verdicts.json" in error.message


@pytest.mark.parametrize(
    "doc",
    [
        {"version": 2, "items": []},  # 版本不认识
        {"version": 1, "items": "nope"},  # items 不是数组
        {"version": 1, "items": [{"team_key": "20001"}]},  # 缺字段
        {
            "version": 1,
            "items": [
                {
                    "team_key": "20001",
                    "form_type": "on_field",
                    "match_label": "Q-1",
                    "field": "ball_types",
                    "value": "small",
                    "custom": False,
                    "decided_by": "管理员",
                    "decided_at": "2026-12-15T01:00:00Z",
                },
                {
                    "team_key": "20001",
                    "form_type": "on_field",
                    "match_label": "Q-1",
                    "field": "ball_types",
                    "value": "large",
                    "custom": False,
                    "decided_by": "管理员",
                    "decided_at": "2026-12-15T02:00:00Z",
                },
            ],
        },  # 同键重复
    ],
)
def test_malformed_verdicts_file_is_rejected(auth_setup, doc):
    from app.core import verdicts
    from app.core.errors import ApiError
    from app.paths import verdicts_path

    path = verdicts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ApiError) as excinfo:
        verdicts.load_verdicts()
    assert excinfo.value.status_code == 500
    assert excinfo.value.code == "VERDICTS_CORRUPT"


# ---------------------------------------------------------------------- 权限
def test_conflicts_and_verdicts_require_admin(client, api):
    """默认 client 是公共口令令牌（普通队员）：三个裁决端点都 403。"""
    from conftest import TEST_PASSWORD

    login = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert login.status_code == 200
    assert login.json()["member"] is None
    params = {"team_key": "20001", "form_type": "on_field", "match_label": "Q-1", "field": "ball_types"}
    for method, path, kwargs in [
        ("get", "/api/admin/conflicts", {}),
        ("put", "/api/admin/verdicts", {"json": {"team_key": "20001", "form_type": "on_field", "field": "ball_types", "value": "small"}}),
        ("delete", "/api/admin/verdicts", {"params": params}),
    ]:
        resp = getattr(client, method)(path, **kwargs)
        assert resp.status_code == 403, (method, path, resp.text)
        assert resp.json()["error"] == {"code": "FORBIDDEN", "message": "需要管理员权限"}
    # 未登录 401
    assert client.get("/api/admin/conflicts", headers={"Authorization": ""}).status_code == 401
    # 管理员令牌形如 admin 登录码
    login = client.post("/api/auth/login", json={"password": ADMIN_CODE})
    admin_token = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.get("/api/admin/conflicts", headers=admin_token).status_code == 200


# ---------------------------------------------------------------------- 冲突枚举
def test_conflicts_group_by_team_includes_tap_dots(api, client, admin_headers):
    _seed_conflicts(api, client)
    resp = client.get("/api/admin/conflicts", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["group_by"] == "team"
    groups = {group["key"]: group for group in body["groups"]}
    assert set(groups) == {"20001", "20002"}
    assert groups["20001"]["title"] == "20001 对手甲"
    assert groups["20002"]["title"] == "20002 对手乙"

    # 20001：on_field / Q-1 在前，off_field（未指定场次）在后（form 顺序 + match 排序）
    conflicts_20001 = groups["20001"]["conflicts"]
    assert [item["form_type"] for item in conflicts_20001] == ["on_field", "off_field"]
    on_field = conflicts_20001[0]
    assert on_field["team_key"] == "20001"
    assert on_field["team_name"] == "对手甲"
    assert on_field["match_label"] == "Q-1"
    fields = _fields_by_key(on_field)
    assert set(fields) == {"ball_types", "pollen_zone_dots"}

    pollen = fields["pollen_zone_dots"]
    assert pollen["type"] == "tap_dots"
    assert pollen["label"].startswith("小球热区打点")
    assert pollen["merged"] is False
    assert pollen["verdict"] is None
    assert pollen["options"] == [
        {"value": TAPS_A, "count": 1, "submitters": ["金熙"]},
        {"value": TAPS_B, "count": 1, "submitters": ["何昊伦"]},
    ]
    ball_types = fields["ball_types"]
    assert ball_types["type"] == "single_choice"
    assert [option["value"] for option in ball_types["options"]] == ["large", "small"]
    assert [option["count"] for option in ball_types["options"]] == [1, 1]

    off_field = conflicts_20001[1]
    assert off_field["match_label"] is None
    assert set(_fields_by_key(off_field)) == {"drivetrain"}

    # 20002：多选子集合并（merged）作为单个选项 + defense_points 热区冲突
    conflicts_20002 = groups["20002"]["conflicts"]
    assert len(conflicts_20002) == 1
    fields = _fields_by_key(conflicts_20002[0])
    assert list(fields) == ["collision_effect", "defense_points"]
    merged = fields["collision_effect"]
    assert merged["merged"] is True
    assert len(merged["options"]) == 1
    option = merged["options"][0]
    assert set(option["value"]) == {"drop", "yaw"}
    assert option["count"] == 2
    assert set(option["submitters"]) == {"甲", "乙"}
    assert fields["defense_points"]["type"] == "tap_dots"
    assert fields["defense_points"]["merged"] is False

    # total_conflicts = 冲突字段总数（不是组数）
    assert body["total_conflicts"] == sum(
        len(conflict["fields"]) for group in body["groups"] for conflict in group["conflicts"]
    )
    assert body["total_conflicts"] == 5


def test_conflicts_group_by_match(api, client, admin_headers):
    _seed_conflicts(api, client)
    resp = client.get(
        "/api/admin/conflicts", params={"group_by": "match"}, headers=admin_headers
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["group_by"] == "match"
    # 按 event_match 的赛程顺位：Q-1、Q-2 都在；未指定场次（off_field 的 null match_label）归入「未指定场次」排最后
    assert [group["key"] for group in body["groups"]] == ["Q-1", "Q-2", "未指定场次"]
    assert [group["title"] for group in body["groups"]] == ["Q-1", "Q-2", "未指定场次"]
    q1 = body["groups"][0]
    assert [item["team_key"] for item in q1["conflicts"]] == ["20001"]
    assert [item["match_label"] for item in q1["conflicts"]] == ["Q-1"]
    q2 = body["groups"][1]
    assert [item["team_key"] for item in q2["conflicts"]] == ["20002"]
    assert [item["match_label"] for item in q2["conflicts"]] == ["Q-2"]
    assert [item["team_name"] for item in q2["conflicts"]] == ["对手乙"]
    unscheduled = body["groups"][2]
    assert len(unscheduled["conflicts"]) == 1
    assert unscheduled["conflicts"][0]["team_key"] == "20001"
    assert unscheduled["conflicts"][0]["match_label"] is None
    assert body["total_conflicts"] == 5


def test_conflicts_group_by_rejects_unknown_value(api, client, admin_headers):
    _seed_teams_and_matches(api)
    resp = client.get("/api/admin/conflicts", params={"group_by": "field"}, headers=admin_headers)
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["field"] == "group_by"


def test_conflicts_ignore_empty_and_single_value(api, client, admin_headers):
    _seed_teams_and_matches(api)
    api.on_field(
        "20001",
        "Q-1",
        {"teleop_score": 100, "pollen_zone_dots": TAPS_A, "summary": "同一句"},
        submitter="甲",
    )
    api.on_field(
        "20001",
        "Q-1",
        {"teleop_score": 100, "pollen_zone_dots": {"points": []}, "summary": "同一句"},
        submitter="乙",
    )
    body = client.get("/api/admin/conflicts", headers=admin_headers).json()
    assert body["groups"] == []
    assert body["total_conflicts"] == 0


def test_conflicts_show_attached_verdict(api, client, admin_headers):
    _seed_conflicts(api, client)
    resp = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="ball_types",
        value="small",
        custom=True,
    )
    assert resp.status_code == 200, resp.text
    body = client.get("/api/admin/conflicts", headers=admin_headers).json()
    group = next(group for group in body["groups"] if group["key"] == "20001")
    on_field = next(item for item in group["conflicts"] if item["form_type"] == "on_field")
    verdict = _fields_by_key(on_field)["ball_types"]["verdict"]
    assert verdict["value"] == "small"
    assert verdict["custom"] is True
    assert verdict["decided_by"] == "管理员"
    assert isinstance(verdict["decided_at"], str) and verdict["decided_at"]
    # 裁决后冲突条目仍保留（后台能看、能撤销）
    assert "ball_types" in _fields_by_key(on_field)


# ---------------------------------------------------------------------- PUT / DELETE 与校验
def test_put_verdict_shape_and_match_label_normalization(api, client, admin_headers):
    _seed_teams_and_matches(api)
    resp = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="  Q-1  ",
        field="ball_types",
        value="small",
    )
    assert resp.status_code == 200, resp.text
    verdict = resp.json()["verdict"]
    assert verdict["team_key"] == "20001"
    assert verdict["form_type"] == "on_field"
    assert verdict["match_label"] == "Q-1"
    assert verdict["field"] == "ball_types"
    assert verdict["value"] == "small"
    assert verdict["custom"] is False
    assert verdict["decided_by"] == "管理员"
    assert isinstance(verdict["decided_at"], str)
    assert "T" in verdict["decided_at"] and not verdict["decided_at"].endswith("Z")

    # 落盘：version 1 + items + decided_at 存 UTC Z
    doc = json.loads(_verdicts_path(client).read_text(encoding="utf-8"))
    assert doc["version"] == 1
    stored = doc["items"][0]
    assert stored["decided_by"] == "管理员"
    assert stored["decided_at"].endswith("Z")

    # match_label 空白 → 存 null；省略 → null
    blank = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="off_field",
        match_label="   ",
        field="drivetrain",
        value="mecanum",
    )
    assert blank.status_code == 200, blank.text
    assert blank.json()["verdict"]["match_label"] is None
    omitted = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="off_field",
        field="drivetrain",
        value="swerve",
    )
    assert omitted.status_code == 200, omitted.text
    assert omitted.json()["verdict"]["match_label"] is None
    # 同一键（null 场次）改判：文件里 off_field 只有一条
    stored_items = json.loads(_verdicts_path(client).read_text(encoding="utf-8"))["items"]
    assert len([item for item in stored_items if item["form_type"] == "off_field"]) == 1
    assert next(item for item in stored_items if item["form_type"] == "off_field")["value"] == "swerve"

    # 值规范化：裸点数组 → {"points": [...]}；数字字符串 → 数字
    raw_taps = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="pollen_zone_dots",
        value=[[0.1, 0.2]],
    )
    assert raw_taps.status_code == 200, raw_taps.text
    assert raw_taps.json()["verdict"]["value"] == {"points": [[0.1, 0.2]]}
    number = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="teleop_score",
        value="210",
    )
    assert number.status_code == 200, number.text
    assert number.json()["verdict"]["value"] == 210


def test_put_verdict_rejects_empty_value(api, client, admin_headers):
    _seed_teams_and_matches(api)
    for field, value in [
        ("ball_types", ""),
        ("pollen_zone_dots", {"points": []}),
        ("collision_effect", []),
    ]:
        resp = _put(
            client,
            admin_headers,
            team_key="20001",
            form_type="on_field",
            match_label="Q-1",
            field=field,
            value=value,
        )
        assert resp.status_code == 400, (field, resp.text)
        error = resp.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert error["field"] == "value"
    assert not _verdicts_path(client).exists()


def test_put_verdict_validation_failures(api, client, admin_headers):
    _seed_teams_and_matches(api)
    base = {"team_key": "20001", "form_type": "on_field", "match_label": "Q-1"}

    # 未知 field
    resp = _put(client, admin_headers, **base, field="no_such_field", value="x")
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "VALIDATION_ERROR" and error["field"] == "field"
    assert "no_such_field" in error["message"]

    # 类型不符：ball_types 是 single_choice，需要字符串
    resp = _put(client, admin_headers, **base, field="ball_types", value=123)
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "VALIDATION_ERROR" and error["field"] == "ball_types"

    # 坐标越界：沿用现有 validation 的结构性错误，重新包装成 VALIDATION_ERROR 并指明字段
    resp = _put(
        client, admin_headers, **base, field="pollen_zone_dots", value={"points": [[2, 3]]}
    )
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "VALIDATION_ERROR" and error["field"] == "pollen_zone_dots"

    # 图片字段不参与裁决
    resp = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="off_field",
        field="pit_photos",
        value="images/x.jpg",
    )
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "VALIDATION_ERROR" and error["field"] == "field"
    assert "图片字段" in error["message"]

    # 未知 form_type
    resp = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="direct",
        field="ball_types",
        value="small",
    )
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "VALIDATION_ERROR" and error["field"] == "form_type"

    # 队伍不存在
    resp = _put(
        client,
        admin_headers,
        team_key="29999",
        form_type="on_field",
        field="ball_types",
        value="small",
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "TEAM_NOT_FOUND"

    # 未知 body 字段（extra="forbid"）
    resp = _put(
        client,
        admin_headers,
        **base,
        field="ball_types",
        value="small",
        decided_by="冒名",
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

    assert not _verdicts_path(client).exists()


def test_delete_verdict_idempotent(api, client, admin_headers):
    _seed_teams_and_matches(api)
    put = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="ball_types",
        value="small",
    )
    assert put.status_code == 200
    params = {"team_key": "20001", "form_type": "on_field", "match_label": "Q-1", "field": "ball_types"}
    first = client.delete("/api/admin/verdicts", params=params, headers=admin_headers)
    assert first.status_code == 200, first.text
    assert first.json() == {"ok": True, "removed": True}
    second = client.delete("/api/admin/verdicts", params=params, headers=admin_headers)
    assert second.status_code == 200, second.text
    assert second.json() == {"ok": True, "removed": False}
    # 空串场次与 null 等价
    _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="off_field",
        field="drivetrain",
        value="mecanum",
    )
    blank = client.delete(
        "/api/admin/verdicts",
        params={"team_key": "20001", "form_type": "off_field", "match_label": "  ", "field": "drivetrain"},
        headers=admin_headers,
    )
    assert blank.status_code == 200
    assert blank.json() == {"ok": True, "removed": True}
    assert json.loads(_verdicts_path(client).read_text(encoding="utf-8"))["items"] == []


def test_corrupt_verdicts_file_surfaces_via_admin_api(api, client, admin_headers):
    _seed_teams_and_matches(api)
    path = _verdicts_path(client)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    resp = client.get("/api/admin/conflicts", headers=admin_headers)
    assert resp.status_code == 500
    error = resp.json()["error"]
    assert error["code"] == "VERDICTS_CORRUPT"
    assert "verdicts.json" in error["message"]


# ---------------------------------------------------------------------- 报告集成
def _seed_report(api):
    _seed_teams_and_matches(api)
    api.on_field(
        "20001",
        "Q-1",
        {"pollen_zone_dots": TAPS_A, "defense_points": DPTS_A, "ball_types": "small"},
        submitter="金熙",
    )
    api.on_field(
        "20001",
        "Q-1",
        {"pollen_zone_dots": TAPS_B, "defense_points": DPTS_B, "ball_types": "large"},
        submitter="何昊伦",
    )
    api.off_field("20001", {"drivetrain": "mecanum"}, submitter="甲")
    api.off_field("20001", {"drivetrain": "swerve"}, submitter="乙")


def _opponent(client, team_key="20001"):
    body = client.get("/api/report/tactic")
    assert body.status_code == 200, body.text
    return next(item for item in body.json()["opponents"] if item["team_key"] == team_key)


def test_report_tactic_without_verdicts_has_empty_keys(api, client):
    _seed_report(api)
    opponent = _opponent(client)
    assert opponent["verdicts"] == []
    conflicts = {item["field"] for item in opponent["conflicts"]}
    assert {"ball_types", "defense_points"} <= conflicts
    assert opponent["conflicts_total"] == len(opponent["conflicts"])


def test_report_tactic_verdicts_replace_conflicts_and_hot_zones(api, client, admin_headers):
    _seed_report(api)
    before = _opponent(client)
    assert {"ball_types", "defense_points"} <= {item["field"] for item in before["conflicts"]}
    assert before["hot_zones"]["pollen"] == [{"points": [[0.1, 0.2], [0.8, 0.9]]}]
    assert before["drivetrain"] == "swerve"  # 最新 off_field 档案

    # 1) 单选字段裁决：从 conflicts 消失，conflicts_total 同步减一
    resp = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="ball_types",
        value="small",
    )
    assert resp.status_code == 200, resp.text
    after = _opponent(client)
    assert "ball_types" not in {item["field"] for item in after["conflicts"]}
    assert after["conflicts_total"] == before["conflicts_total"] - 1
    assert after["out_of_range_conflicts"] == 0
    verdicts = {item["field"]: item for item in after["verdicts"]}
    assert verdicts["ball_types"]["value"] == "small"
    assert verdicts["ball_types"]["label"] == "做球的种类"
    assert verdicts["ball_types"]["team_key"] == "20001"
    assert verdicts["ball_types"]["form_type"] == "on_field"
    assert verdicts["ball_types"]["match_label"] == "Q-1"
    assert verdicts["ball_types"]["custom"] is False
    assert verdicts["ball_types"]["decided_by"] == "管理员"
    assert verdicts["ball_types"]["decided_at"]

    # 2) 热区字段裁决：hot_zones.pollen 换成裁决值（不再与旧记录合并）
    resp = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="pollen_zone_dots",
        value=TAPS_C,
    )
    assert resp.status_code == 200, resp.text
    after = _opponent(client)
    assert after["hot_zones"]["pollen"] == [{"points": [[0.4, 0.4]]}]
    assert after["hot_zones"]["nectar"] == []

    # 3) 防守点裁决：defense_points 顶层字段换成裁决值，同时它也从 conflicts 消失
    before_dp = after
    resp = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="defense_points",
        value=TAPS_D,
    )
    assert resp.status_code == 200, resp.text
    after = _opponent(client)
    assert after["defense_points"] == [{"points": [[0.6, 0.6]]}]
    assert "defense_points" not in {item["field"] for item in after["conflicts"]}
    assert after["conflicts_total"] == before_dp["conflicts_total"] - 1
    assert after["conflicts_total"] == 0
    assert after["conflicts"] == []

    # 4) 档案字段裁决（match_label 为空）：profile 与顶层 drivetrain 一起覆盖
    resp = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="off_field",
        field="drivetrain",
        value="x_drive",
    )
    assert resp.status_code == 200, resp.text
    after = _opponent(client)
    assert after["profile"]["drivetrain"] == "x_drive"
    assert after["drivetrain"] == "x_drive"
    assert {item["field"] for item in after["verdicts"]} == {
        "ball_types",
        "pollen_zone_dots",
        "defense_points",
        "drivetrain",
    }

    # 5) 撤销裁决：冲突恢复、热区回到合并值
    deleted = client.delete(
        "/api/admin/verdicts",
        params={"team_key": "20001", "form_type": "on_field", "match_label": "Q-1", "field": "ball_types"},
        headers=admin_headers,
    )
    assert deleted.status_code == 200 and deleted.json()["removed"] is True
    restored = _opponent(client)
    assert "ball_types" in {item["field"] for item in restored["conflicts"]}
    assert restored["conflicts_total"] == 1
    deleted = client.delete(
        "/api/admin/verdicts",
        params={"team_key": "20001", "form_type": "on_field", "match_label": "Q-1", "field": "pollen_zone_dots"},
        headers=admin_headers,
    )
    assert deleted.status_code == 200 and deleted.json()["removed"] is True
    restored = _opponent(client)
    assert restored["hot_zones"]["pollen"] == [{"points": [[0.1, 0.2], [0.8, 0.9]]}]


def test_report_team_verdicts_and_profile_override(api, client, admin_headers):
    _seed_report(api)
    before = client.get("/api/report/team/20001")
    assert before.status_code == 200, before.text
    before_body = before.json()
    assert before_body["verdicts"] == []
    assert before_body["verdict_fields"] == []
    assert before_body["profile"]["drivetrain"] == "swerve"
    assert "profile_field_notes" in before_body  # 旧字段保持

    put = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="off_field",
        field="drivetrain",
        value="tank",
    )
    assert put.status_code == 200, put.text
    # 同时挂一条 on_field 裁决：team_report 的 verdicts 是「该队全部裁决」，但 profile 只吃 off_field 空场次
    put2 = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="ball_types",
        value="large",
    )
    assert put2.status_code == 200, put2.text

    body = client.get("/api/report/team/20001").json()
    assert body["profile"]["drivetrain"] == "tank"
    assert body["verdict_fields"] == ["drivetrain"]
    fields = {item["field"]: item for item in body["verdicts"]}
    assert set(fields) == {"drivetrain", "ball_types"}
    assert fields["drivetrain"]["value"] == "tank"
    assert fields["drivetrain"]["match_label"] is None
    assert fields["drivetrain"]["label"] == "底盘类型"
    assert fields["drivetrain"]["decided_by"] == "管理员"
    assert fields["ball_types"]["match_label"] == "Q-1"
    assert fields["ball_types"]["form_type"] == "on_field"

    # on_field 裁决不影响 profile 覆盖列表
    assert "ball_types" not in body["verdict_fields"]
    assert body["profile"].get("ball_types") != "large"


def test_report_tactic_multi_match_verdict_newest_wins(api, client):
    """同一 (队, 表单, 字段) 多条裁决：报告取 decided_at 最新的一条（off_field 只认空场次）。"""
    from app.core import verdicts

    _seed_teams_and_matches(api)
    api.on_field("20001", "Q-1", {"pollen_zone_dots": TAPS_A}, submitter="甲")
    api.on_field("20001", "Q-1", {"pollen_zone_dots": TAPS_B}, submitter="乙")

    def set_pollen(match_label, value, decided_at):
        verdicts.set_verdict(
            team_key="20001",
            form_type="on_field",
            match_label=match_label,
            field="pollen_zone_dots",
            value=value,
            custom=False,
            decided_by="管理员",
            decided_at=decided_at,
        )

    set_pollen("Q-1", TAPS_C, "2026-12-15T01:00:00Z")
    set_pollen("Q-2", TAPS_E, "2026-12-15T02:00:00Z")
    opponent = _opponent(client)
    assert opponent["hot_zones"]["pollen"] == [{"points": [[0.9, 0.9]]}]

    # 反过来：Q-1 的裁决时间更新 → Q-1 生效
    verdicts.remove_verdict("20001", "on_field", "Q-2", "pollen_zone_dots")
    set_pollen("Q-1", TAPS_C, "2026-12-15T03:00:00Z")
    opponent = _opponent(client)
    assert opponent["hot_zones"]["pollen"] == [{"points": [[0.4, 0.4]]}]

    # 全部该队该字段的裁决都在 verdicts 列表里（两条）
    pollen_items = [
        item for item in opponent["verdicts"] if item["field"] == "pollen_zone_dots"
    ]
    assert len(pollen_items) == 1


def test_verdicts_do_not_write_database(api, client, admin_headers):
    _seed_report(api)
    db_file = client.runtime_root / "data" / "scouting.db"
    db = db_rows(client)
    tables_before = [
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    ]
    raw_before = [
        tuple(row)
        for row in db.execute(
            "SELECT id, team_key, form_type, payload, is_superseded FROM raw_response ORDER BY id"
        )
    ]
    raw_count_before = count(db, "raw_response")
    db.close()
    mtime_before = db_file.stat().st_mtime_ns

    put = _put(
        client,
        admin_headers,
        team_key="20001",
        form_type="on_field",
        match_label="Q-1",
        field="ball_types",
        value="small",
    )
    assert put.status_code == 200, put.text
    assert _verdicts_path(client).exists()
    assert _verdicts_path(client).parent == db_file.parent
    deleted = client.delete(
        "/api/admin/verdicts",
        params={"team_key": "20001", "form_type": "on_field", "match_label": "Q-1", "field": "ball_types"},
        headers=admin_headers,
    )
    assert deleted.status_code == 200

    db_after = db_rows(client)
    tables_after = [
        row[0]
        for row in db_after.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    ]
    assert tables_after == tables_before
    assert not any("verdict" in name.lower() for name in tables_after)
    raw_after = [
        tuple(row)
        for row in db_after.execute(
            "SELECT id, team_key, form_type, payload, is_superseded FROM raw_response ORDER BY id"
        )
    ]
    assert raw_after == raw_before
    assert count(db_after, "raw_response") == raw_count_before
    db_after.close()
    assert db_file.stat().st_mtime_ns == mtime_before
