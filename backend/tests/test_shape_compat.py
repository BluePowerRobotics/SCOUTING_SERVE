"""t5：几何字段（path_list / tap_dots）的形状兼容。

t3 端到端跑出的真实断链：前端按契约发 ``[{"points": [...]}]`` / ``{"points": [...]}``，
后端只认裸点数组，整条答卷 400 丢失。这里把「契约形状 + 历史裸数组 + 非法形状 + 回读 +
报告页抽取」全部钉住，避免再出现 54 passed 却漏掉真断点的情况。

v0.2 起 ``direct`` 测试表单已删除（D-124），几何用例改用真实题目：
``on_field.auto_paths``（path_list，D-155 起 **1 条 × 20 点**）、
``on_field.teleop_paths``（path_list，5 条 × 5 点，多路径形状用它测）与
``on_field.pollen_zone_dots``（tap_dots，≤10 点）。

入库形状（与 docs/04 §4 契约示例一致）：
- path_list → ``[{"points": [[x,y], ...]}, ...]``
- tap_dots  → ``{"points": [[x,y], ...]}``
"""

from __future__ import annotations

import pytest

CONTRACT_PATHS = [{"points": [[0.1, 0.2], [0.3, 0.4]]}]
LEGACY_PATHS_FLAT = [[0.1, 0.2], [0.3, 0.4]]          # 一条路径的裸点数组
LEGACY_PATHS_NESTED = [[[0.1, 0.2], [0.3, 0.4]]]      # 多条路径的裸嵌套数组
MULTI_PATHS = [{"points": [[0.1, 0.1], [0.2, 0.2]]}, {"points": [[0.3, 0.3], [0.4, 0.4]]}]
MULTI_PATHS_LEGACY = [[[0.1, 0.1], [0.2, 0.2]], [[0.3, 0.3], [0.4, 0.4]]]

TAP_CONTRACT = {"points": [[0.2, 0.2], [0.8, 0.8]]}
TAP_LEGACY = [[0.2, 0.2], [0.8, 0.8]]

ON_FIELD_POINTS = [[0.15, 0.25], [0.35, 0.45], [0.55, 0.65]]


# ---------------------------------------------------------------- 读回工具
def _read_payload(client, response_id: int, form_type: str = "on_field", team_key: str = "20001") -> dict:
    body = client.get(
        "/api/responses",
        params={
            "mode": "all_records",
            "form_type": form_type,
            "team_key": team_key,
            "limit": 500,
        },
    ).json()
    row = next(item for item in body["items"] if item["id"] == response_id)
    return row["payload"]


# ---------------------------------------------------------------- path_list 写入
def test_path_list_contract_shape_roundtrip(api, client):
    """前端真实形状 [{"points":...}] 必须 201，且回读形状与契约一致。"""
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"auto_paths": CONTRACT_PATHS}).json()
    assert created["mode"] == "new"
    assert _read_payload(client, created["id"])["auto_paths"] == CONTRACT_PATHS


@pytest.mark.parametrize("legacy", [LEGACY_PATHS_FLAT, LEGACY_PATHS_NESTED])
def test_path_list_legacy_shape_normalized_to_contract(api, client, legacy):
    """历史裸点数组仍能 201，但入库前归一化成契约对象形状。"""
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"auto_paths": legacy}, submitter="历史数据").json()
    assert _read_payload(client, created["id"])["auto_paths"] == CONTRACT_PATHS


def test_path_list_multiple_contract_objects(api, client):
    """多条路径（每条一个对象）照收；allow_multiple_paths=true 的手动路径仍支持（D-138）。"""
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"teleop_paths": MULTI_PATHS}, submitter="多路径").json()
    assert _read_payload(client, created["id"])["teleop_paths"] == MULTI_PATHS


def test_auto_paths_rejects_multiple_paths(api, client):
    """D-155：自动路径每张表只填 1 条（allow_multiple_paths=false），2 条 → 400。

    读取侧不受影响：历史多条记录照旧能回读（见 docs/04 §13 / D-155）。
    """
    api.seed_two_teams()
    resp = api.on_field("20001", "Q-1", {"auto_paths": MULTI_PATHS}, check=False)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_path_list_legacy_nested_two_point_paths_not_misread(api, client):
    """两条各含 2 个点的路径：不能被误判成「一条含 2 个点的路径」。"""
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"teleop_paths": MULTI_PATHS_LEGACY}, submitter="歧义形状").json()
    assert _read_payload(client, created["id"])["teleop_paths"] == MULTI_PATHS


@pytest.mark.parametrize(
    "bad_value",
    [
        "不是数组",
        {"points": [[0.1, 0.2]]},              # 整个字段就不是路径数组
        [{"points": "不是点数组"}],              # points 不是数组
        [{"nope": []}],                         # 对象缺 points
        [{"points": [[1.5, 0.2]]}],             # 坐标越界
        [["a", "b"]],                           # 非数字坐标
        [[0.1]],                                # 长度 1 的「点」
    ],
)
def test_path_list_invalid_shapes_400(api, client, bad_value):
    api.seed_two_teams()
    resp = api.on_field("20001", "Q-1", {"auto_paths": bad_value}, check=False)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] in {"VALIDATION_ERROR", "OUT_OF_RANGE"}


# ---------------------------------------------------------------- tap_dots 写入
def test_tap_dots_contract_shape_roundtrip(api, client):
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"pollen_zone_dots": TAP_CONTRACT}, submitter="打点契约").json()
    assert _read_payload(client, created["id"])["pollen_zone_dots"] == TAP_CONTRACT


def test_tap_dots_legacy_bare_array_normalized(api, client):
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"pollen_zone_dots": TAP_LEGACY}, submitter="打点历史").json()
    assert _read_payload(client, created["id"])["pollen_zone_dots"] == TAP_CONTRACT


@pytest.mark.parametrize(
    "bad_value",
    [
        "不是点集",
        {"points": "不是点数组"},
        {"x": 0.1, "y": 0.2},                  # 单点对象不是点集
        [[1.5, 0.2]],                          # 坐标越界
        [{"points": [[0.2, 0.3]]}],            # 拿 path_list 形状冒充点集
    ],
)
def test_tap_dots_invalid_shapes_400(api, client, bad_value):
    api.seed_two_teams()
    resp = api.on_field("20001", "Q-1", {"pollen_zone_dots": bad_value}, check=False)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] in {"VALIDATION_ERROR", "OUT_OF_RANGE"}


# ---------------------------------------------------------------- on_field + 报告
def _seed_match(api):
    api.seed_two_teams()
    api.import_matches([("Q-77", "77", "2099-12-10 14:00", "19725", "20001", "", "")])


def test_on_field_contract_paths_reach_team_and_tactic_reports(api, client):
    """on_field 存契约形状 → 单队情报与战术板都能取到路径点（必修 3）。"""
    _seed_match(api)
    created = api.on_field(
        "20001",
        "Q-77",
        {"teleop_score": 120, "auto_paths": [{"points": ON_FIELD_POINTS}]},
    ).json()

    assert _read_payload(client, created["id"], "on_field")["auto_paths"] == [
        {"points": ON_FIELD_POINTS}
    ]

    team = client.get("/api/report/team/20001").json()
    match = next(item for item in team["matches"] if item["match_label"] == "Q-77")
    assert [entry["points"] for entry in match["paths"]] == [ON_FIELD_POINTS]

    tactic = client.get("/api/report/tactic").json()
    # 20001 在 _seed_match 里排在红 2，与我方 19725 同色 → 按 FTC 2v2 属同盟，
    # 因此它出现在 allies 而非 opponents。这里只关心「路径能不能到达简报」，两个分区都查。
    cards = tactic["opponents"] + tactic.get("allies", [])
    opponent = next(item for item in cards if item["team_key"] == "20001")
    assert [entry["points"] for entry in opponent["paths"]["on_field"]] == [ON_FIELD_POINTS]


def test_on_field_legacy_paths_also_reach_reports(api, client):
    """老数据/手工提交的裸嵌套数组，入库归一化后报告页同样画得出。"""
    _seed_match(api)
    created = api.on_field(
        "20001",
        "Q-77",
        {"teleop_score": 80, "auto_paths": [ON_FIELD_POINTS]},
        submitter="历史观察",
    ).json()
    assert _read_payload(client, created["id"], "on_field")["auto_paths"] == [
        {"points": ON_FIELD_POINTS}
    ]
    team = client.get("/api/report/team/20001").json()
    match = next(item for item in team["matches"] if item["match_label"] == "Q-77")
    assert [entry["points"] for entry in match["paths"]] == [ON_FIELD_POINTS]


def test_on_field_stage_extras_reach_payload(api, client):
    """D-118/D-126：热区打点是普通字段，能入库、能回读、能进简报。"""
    _seed_match(api)
    payload = {"pollen_zone_dots": {"points": [[0.25, 0.5]]}}
    created = api.on_field("20001", "Q-77", payload).json()
    assert _read_payload(client, created["id"], "on_field")["pollen_zone_dots"] == payload[
        "pollen_zone_dots"
    ]

    tactic = client.get("/api/report/tactic").json()
    cards = tactic["opponents"] + tactic.get("allies", [])
    card = next(item for item in cards if item["team_key"] == "20001")
    assert [0.25, 0.5] in card["tap_points"]
    # 契约 §10.6：hot_zones 的每一项是 [{"points":[...]}]（不是裸点数组）
    assert card["hot_zones"]["pollen"] == [{"points": [[0.25, 0.5]]}]


# ---------------------------------------------------------------- 读取侧工具
def test_extract_helpers_tolerate_all_historical_shapes():
    from app.core.validation import extract_path_list, extract_points

    assert extract_path_list(CONTRACT_PATHS) == [CONTRACT_PATHS[0]["points"]]
    assert extract_path_list(LEGACY_PATHS_FLAT) == [LEGACY_PATHS_FLAT]
    assert extract_path_list(LEGACY_PATHS_NESTED) == [LEGACY_PATHS_NESTED[0]]
    assert extract_path_list(MULTI_PATHS) == [MULTI_PATHS[0]["points"], MULTI_PATHS[1]["points"]]
    assert extract_path_list("坏数据") == []
    assert extract_path_list([{"bad": []}, {"points": [[0.1, 0.2]]}]) == [[[0.1, 0.2]]]

    assert extract_points(TAP_CONTRACT) == TAP_LEGACY
    assert extract_points(TAP_LEGACY) == TAP_LEGACY
    assert extract_points({"bad": 1}) == []
    assert extract_points([[1.5, 0.2]]) == []
