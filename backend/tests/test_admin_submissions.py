"""队员表单填写日志 GET /api/admin/submissions（仅管理员）。

覆盖：完整字段结构（含 LEFT JOIN team 的 team_name、解析后的 payload/field_notes）、
created_at DESC, id DESC 排序、精确筛选（submitter/match_label/team_key/form_type）、
组合筛选、分页（默认 50 上限 500、limit/offset 归一）、作废标记、非法参数、
不破坏现有 /api/responses 契约。
"""

from __future__ import annotations

import pytest

from conftest import db_rows

# 6 条提交的构造顺序即 id 顺序；created_at 用 UTC 写入，接口应转 UTC+8 本地时间返回
SUBMISSIONS = [
    # (key, form_type, team_key, match_label, submitter, payload, field_notes, created_at_utc)
    ("a", "on_field", "19725", "Q-1", "小明", {"teleop_score": 100}, None, "2026-12-15T01:00:00.000Z"),
    ("b", "on_field", "19725", "Q-1", "小明", {"teleop_score": 120}, None, "2026-12-15T01:00:00.000Z"),
    ("c", "on_field", "20002", "战术组", "小明", {"teleop_score": 50}, None, "2026-12-15T03:00:00.000Z"),
    ("d", "off_field", "19725", "", "小明", {"drivetrain": "mecanum"}, {"drivetrain": "备注甲"}, "2026-12-15T02:00:00.000Z"),
    ("e", "on_field", "20001", "Q-1", "小红", {"teleop_score": 90}, None, "2026-12-15T01:30:00.000Z"),
    ("f", "off_field", "20002", "", "小红", {"drivetrain": "swerve"}, None, "2026-12-15T01:00:00.000Z"),
]
# 期望顺序：created_at DESC, id DESC
EXPECTED_ORDER = ["c", "d", "e", "f", "b", "a"]


@pytest.fixture()
def seeded(client, api):
    """建 3 支队 + 6 条答卷，并把 created_at 改成受控时间（含两条同秒）。"""
    assert api.seed_two_teams().status_code == 200
    ids: dict[str, int] = {}
    for key, form_type, team_key, match_label, submitter, payload, notes, _ in SUBMISSIONS:
        resp = api.submit(
            form_type,
            team_key,
            payload,
            match_label=match_label or None,
            submitter=submitter,
            field_notes=notes,
        )
        assert resp.status_code in (200, 201), resp.text
        ids[key] = int(resp.json()["id"])

    db = db_rows(client)
    try:
        for key, _form_type, _team_key, _match, _submitter, _payload, _notes, created in SUBMISSIONS:
            db.execute(
                "UPDATE raw_response SET created_at = ? WHERE id = ?", (created, ids[key])
            )
        db.commit()
    finally:
        db.close()
    return ids


def _items(client, admin_headers, **params) -> list[dict]:
    resp = client.get("/api/admin/submissions", params=params, headers=admin_headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


def _keys(items: list[dict], seeded: dict[str, int]) -> list[str]:
    reverse = {v: k for k, v in seeded.items()}
    return [reverse[item["id"]] for item in items]


# ---------------------------------------------------------------------- 结构
def test_submissions_item_structure_and_order(client, admin_headers, seeded):
    resp = client.get("/api/admin/submissions", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"items", "total", "limit", "offset"}
    assert body["total"] == 6
    assert body["limit"] == 50
    assert body["offset"] == 0
    items = body["items"]
    assert len(items) == 6
    assert _keys(items, seeded) == EXPECTED_ORDER

    expected_fields = {
        "id",
        "created_at",
        "form_type",
        "team_key",
        "team_name",
        "match_label",
        "submitter",
        "is_superseded",
        "payload",
        "field_notes",
    }
    for item in items:
        assert set(item) == expected_fields
        assert isinstance(item["id"], int)
        assert isinstance(item["is_superseded"], bool)
        assert isinstance(item["payload"], dict)
        assert isinstance(item["field_notes"], dict)

    by_key = {key: item for key, item in zip(EXPECTED_ORDER, items)}
    # LEFT JOIN team：我方队/对手甲/对手乙
    assert by_key["c"]["team_key"] == "20002"
    assert by_key["c"]["team_name"] == "对手乙"
    assert by_key["e"]["team_name"] == "对手甲"
    assert by_key["d"]["team_name"] == "我方队"
    assert by_key["c"]["match_label"] == "战术组"
    # payload 是解析后的 dict（不是 JSON 字符串）
    assert by_key["c"]["payload"] == {"teleop_score": 50}
    assert by_key["d"]["payload"] == {"drivetrain": "mecanum"}
    # field_notes 解析为 dict，无备注时是 {}
    assert by_key["d"]["field_notes"] == {"drivetrain": "备注甲"}
    assert by_key["c"]["field_notes"] == {}
    # created_at 返回本地时间（UTC+8）：01:00Z → 09:00
    assert by_key["a"]["created_at"] == "2026-12-15T09:00:00+08:00"
    assert by_key["c"]["created_at"] == "2026-12-15T11:00:00+08:00"


def test_submissions_marks_superseded_on_field_resubmit(client, admin_headers, api, seeded):
    """同队同场同提交人再填 on_field：旧行 is_superseded=True，新行 False，日志里都能看到。"""
    resp = api.on_field("19725", "Q-1", {"teleop_score": 150}, submitter="小明")
    assert resp.status_code in (200, 201), resp.text
    new_id = int(resp.json()["id"])

    items = _items(client, admin_headers, submitter="小明", form_type="on_field", match_label="Q-1")
    by_id = {item["id"]: item for item in items}
    assert new_id in by_id
    assert by_id[new_id]["is_superseded"] is False
    assert by_id[new_id]["payload"] == {"teleop_score": 150}
    # 之前小明在 Q-1 对该队的两条 on_field（100 / 100 作废后 120）都已作废
    assert by_id[seeded["a"]]["is_superseded"] is True
    assert by_id[seeded["b"]]["is_superseded"] is True


# ---------------------------------------------------------------------- 筛选
@pytest.mark.parametrize(
    "params, expected",
    [
        ({"submitter": "小明"}, ["c", "d", "b", "a"]),
        ({"submitter": "小红"}, ["e", "f"]),
        ({"submitter": "小"}, []),  # 精确匹配，不做模糊
        ({"submitter": "  小明  "}, []),  # 精确匹配，查询参数不去空白（与 /api/responses 一致）
        ({"match_label": "Q-1"}, ["e", "b", "a"]),
        ({"match_label": "战术组"}, ["c"]),
        ({"match_label": "Q"}, []),
        ({"team_key": "19725"}, ["d", "b", "a"]),
        ({"team_key": "20001"}, ["e"]),
        ({"team_key": "20002"}, ["c", "f"]),
        ({"form_type": "on_field"}, ["c", "e", "b", "a"]),
        ({"form_type": "off_field"}, ["d", "f"]),
        (
            {"submitter": "小明", "form_type": "on_field", "match_label": "Q-1", "team_key": "19725"},
            ["b", "a"],
        ),
        ({"submitter": "小红", "team_key": "20002"}, ["f"]),
        ({"submitter": "不存在的人"}, []),
    ],
)
def test_submissions_filters(client, admin_headers, seeded, params, expected):
    resp = client.get("/api/admin/submissions", params=params, headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert _keys(body["items"], seeded) == expected
    assert body["total"] == len(expected)
    assert body["limit"] == 50
    assert body["offset"] == 0


# ---------------------------------------------------------------------- 分页
@pytest.mark.parametrize(
    "params, expected, total, limit, offset",
    [
        ({"limit": 2}, ["c", "d"], 6, 2, 0),
        ({"limit": 2, "offset": 2}, ["e", "f"], 6, 2, 2),
        ({"limit": 2, "offset": 4}, ["b", "a"], 6, 2, 4),
        ({"limit": 2, "offset": 6}, [], 6, 2, 6),
        ({"limit": 2, "offset": 999}, [], 6, 2, 999),
        ({"offset": 5}, ["a"], 6, 50, 5),
        ({"limit": 9999}, EXPECTED_ORDER, 6, 500, 0),  # 超过上限按 500
        ({"limit": 0}, EXPECTED_ORDER, 6, 50, 0),  # page_bounds：0 视作未传 → 默认 50
        ({"limit": -5}, ["c"], 6, 1, 0),  # 低于下限按 1
        ({"offset": -3}, EXPECTED_ORDER, 6, 50, 0),
        ({"limit": 2, "offset": 2, "form_type": "on_field"}, ["b", "a"], 4, 2, 2),
    ],
)
def test_submissions_pagination(
    client, admin_headers, seeded, params, expected, total, limit, offset
):
    resp = client.get("/api/admin/submissions", params=params, headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert _keys(body["items"], seeded) == expected
    assert body["total"] == total
    assert body["limit"] == limit
    assert body["offset"] == offset


# ---------------------------------------------------------------------- 非法参数
@pytest.mark.parametrize(
    "params, code, field",
    [
        ({"limit": "abc"}, "VALIDATION_ERROR", "limit"),
        ({"offset": "abc"}, "VALIDATION_ERROR", "offset"),
        ({"limit": "1.5"}, "VALIDATION_ERROR", "limit"),
        ({"form_type": "bogus", "submitter": "小明"}, "FORM_TYPE_INVALID", "form_type"),
        ({"team_key": "abc"}, "TEAM_KEY_INVALID", "team_key"),
    ],
)
def test_submissions_rejects_bad_query(client, admin_headers, seeded, params, code, field):
    resp = client.get("/api/admin/submissions", params=params, headers=admin_headers)
    assert resp.status_code == 400, resp.text
    err = resp.json()["error"]
    assert err["code"] == code
    assert err["field"] == field


# ---------------------------------------------------------------------- LEFT JOIN 缺队
def test_submissions_team_missing_gives_null_team_name(client, admin_headers, seeded):
    """参考答案里出现未入库队伍：LEFT JOIN 仍返回该行，team_name 为 None。"""
    db = db_rows(client)
    try:
        db.execute(
            """
            INSERT INTO raw_response
                (form_type, team_key, match_label, submitter, payload, is_superseded,
                 created_at, updated_at)
            VALUES ('on_field', '29999', 'Q-9', '神秘人', '{"teleop_score": 1}', 0,
                    '2026-12-15T05:00:00.000Z', '2026-12-15T05:00:00.000Z')
            """
        )
        db.commit()
    finally:
        db.close()

    items = _items(client, admin_headers, team_key="29999")
    assert len(items) == 1
    item = items[0]
    assert item["team_key"] == "29999"
    assert item["team_name"] is None
    assert item["submitter"] == "神秘人"
    assert item["match_label"] == "Q-9"
    assert item["payload"] == {"teleop_score": 1}
    assert item["field_notes"] == {}
    assert item["is_superseded"] is False
    assert client.get("/api/admin/submissions", headers=admin_headers).json()["total"] == 7


# ---------------------------------------------------------------------- 不破坏 /api/responses
def test_existing_responses_contract_untouched(client, admin_headers, seeded):
    """给 admin 接口加守卫后，现有 /api/responses 的筛选/结构仍按原契约工作。"""
    resp = client.get(
        "/api/responses",
        params={"mode": "all_records", "form_type": "on_field", "submitter": "小红"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "all_records"
    assert body["total"] == 1
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["team_key"] == "20001"
    assert item["submitter"] == "小红"
    assert item["payload"] == {"teleop_score": 90}
    # 管理员也能照常读
    assert client.get("/api/responses", params={"mode": "all_records"}, headers=admin_headers).status_code == 200
