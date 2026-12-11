"""t6：GET/PATCH /api/config/settings（我方队号 HTTP 读写入口）。

契约 docs/03 尚未收录这两个端点（captain 统一更新），形状以此为准：

- ``GET   /api/config/settings`` → ``{"my_team_keys": [...], "season": str,
  "game_name": str, "config_ver": str}``
- ``PATCH /api/config/settings`` ← ``{"my_team_keys": ["19725"]}``
  → ``{"ok": true, "my_team_keys": [...], "config_ver": str}``
- 错误码复用既有：``TEAM_KEY_INVALID``（队号格式）/ ``VALIDATION_ERROR``
  （请求形状、只读字段、超过 4 个）。
"""

from __future__ import annotations

import json

import pytest

from conftest import db_rows


def _app_config(db) -> dict:
    row = db.execute("SELECT * FROM app_config WHERE id = 1").fetchone()
    assert row is not None
    data = dict(row)
    data["my_team_keys"] = json.loads(data["my_team_keys"])
    return data


def _error(resp) -> dict:
    return resp.json()["error"]


def test_get_settings_returns_defaults(client, api):
    api.seed_two_teams()
    resp = client.get("/api/config/settings")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "my_team_keys": ["19725"],  # E-01：建库默认我方队号
        "season": "2026-2027",
        "game_name": "BIOBUZZ",
        "config_ver": "0.2.0",
    }


def test_patch_updates_keys_bumps_config_ver_everywhere(api, client):
    api.seed_two_teams()
    before = client.get("/api/config/settings").json()["config_ver"]
    resp = client.patch("/api/config/settings", json={"my_team_keys": ["19725", "20001"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # PATCH 必然自增补丁号，所以不能写死版本；只断言「变了」且三处口径一致。
    after = body["config_ver"]
    assert after != before, f"PATCH 后 config_ver 应自增，实际仍是 {after}"
    assert body["my_team_keys"] == ["19725", "20001"]

    # 回读：GET / PATCH 同一份数据
    assert client.get("/api/config/settings").json()["my_team_keys"] == ["19725", "20001"]
    assert client.get("/api/config/settings").json()["config_ver"] == after

    # 同一套版本口径：health 与 forms 也报新版本
    assert client.get("/api/health").json()["config_ver"] == after
    assert client.get("/api/config/forms").json()["config_ver"] == after

    # 落库
    db = db_rows(client)
    try:
        row = _app_config(db)
        assert row["my_team_keys"] == ["19725", "20001"]
        assert row["config_ver"] == after
        # season / game_name 原样保留
        assert row["season"] == "2026-2027"
        assert row["game_name"] == "BIOBUZZ"
    finally:
        db.close()

    # 再改一次继续递增补丁位
    again = client.patch("/api/config/settings", json={"my_team_keys": ["20001"]})
    again_ver = again.json()["config_ver"]
    assert again_ver != after, f"第二次 PATCH 应继续自增，实际仍是 {again_ver}"


def test_patch_dedupes_and_keeps_order(api, client):
    resp = client.patch(
        "/api/config/settings",
        json={"my_team_keys": ["20001", "19725", "20001", " 20002 "]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["my_team_keys"] == ["20001", "19725", "20002"]


@pytest.mark.parametrize(
    "bad",
    [
        ["197"],          # 3 位
        ["197256"],       # 6 位
        ["1972a"],        # 非数字
        [""],             # 空串
        ["   "],          # 空白
        [19725],          # 不是字符串
        [None],           # 不是字符串
        [["19725"]],      # 嵌套数组
        ["19725", "abc"],  # 混入非法值
    ],
)
def test_patch_invalid_team_keys_returns_team_key_invalid(api, client, bad):
    resp = client.patch("/api/config/settings", json={"my_team_keys": bad})
    assert resp.status_code == 400, resp.text
    err = _error(resp)
    assert err["code"] == "TEAM_KEY_INVALID"
    assert err["field"] == "my_team_keys"
    # 校验失败绝不落库
    assert client.get("/api/config/settings").json()["my_team_keys"] == ["19725"]


def test_patch_more_than_four_keys_rejected(api, client):
    resp = client.patch(
        "/api/config/settings",
        json={"my_team_keys": ["19725", "20001", "20002", "20003", "20004"]},
    )
    assert resp.status_code == 400, resp.text
    err = _error(resp)
    assert err["code"] == "VALIDATION_ERROR"
    assert err["field"] == "my_team_keys"
    assert "最多 4 个" in err["message"]
    assert client.get("/api/config/settings").json()["my_team_keys"] == ["19725"]


@pytest.mark.parametrize(
    "body",
    [
        {},                                  # 缺 my_team_keys
        {"my_team_keys": "19725"},           # 不是数组
        {"my_team_keys": None},              # 不是数组
        {"my_team_keys": {"19725": True}},   # 不是数组
        {"foo": 1},                          # 未知字段
        {"my_team_keys": ["19725"], "foo": 1},  # 夹带未知字段
    ],
)
def test_patch_bad_body_returns_validation_error(api, client, body):
    resp = client.patch("/api/config/settings", json=body)
    assert resp.status_code == 400, resp.text
    assert _error(resp)["code"] == "VALIDATION_ERROR"
    assert client.get("/api/config/settings").json()["my_team_keys"] == ["19725"]


def test_patch_readonly_fields_rejected(api, client):
    for readonly_body in (
        {"season": "2027-2028"},
        {"game_name": "OTHER"},
        {"my_team_keys": ["20001"], "season": "2027-2028"},
    ):
        resp = client.patch("/api/config/settings", json=readonly_body)
        assert resp.status_code == 400, resp.text
        assert _error(resp)["code"] == "VALIDATION_ERROR"
    settings = client.get("/api/config/settings").json()
    assert settings["season"] == "2026-2027"
    assert settings["game_name"] == "BIOBUZZ"
    assert settings["my_team_keys"] == ["19725"]  # 整条请求被拒，不做部分更新


def test_patch_empty_keys_allowed_and_upcoming_gives_hint(api, client):
    api.seed_two_teams()
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")])

    resp = client.patch("/api/config/settings", json={"my_team_keys": []})
    assert resp.status_code == 200, resp.text
    assert resp.json()["my_team_keys"] == []

    payload = client.get("/api/matches", params={"upcoming": 1}).json()
    assert payload["upcoming"] is None
    assert payload["upcoming_note"] == "app_config.my_team_keys 为空，无法判断哪场是我方比赛"


def test_patch_changes_upcoming_opponents(api, client):
    api.seed_two_teams()  # 19725 我方 / 20001 对手甲 / 20002 对手乙
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "20001", "20002", "")])

    first = client.get("/api/matches", params={"upcoming": 1}).json()["upcoming"]
    assert first["match_label"] == "Q-1"
    # FTC 2v2：19725 与 20001 同在红方 → 20001 是同盟，只有蓝方的 20002 是对手（D-027 修正）
    assert [item["team_key"] for item in first["opponents"]] == ["20002"]
    assert [item["team_key"] for item in first["allies"]] == ["20001"]

    # 换我方队号（借机器/换赛季）：同一场里「对手」定义随之变化
    assert client.patch("/api/config/settings", json={"my_team_keys": ["20002"]}).status_code == 200
    second = client.get("/api/matches", params={"upcoming": 1}).json()["upcoming"]
    assert second["match_label"] == "Q-1"
    # 我方改到蓝方后，红方两队都成了对手，同盟位为空
    assert [item["team_key"] for item in second["opponents"]] == ["19725", "20001"]
    assert second["allies"] == []

    # 改成不在赛程里的队号 → 明确提示「没有找到」，而不是瞎猜一场
    assert client.patch("/api/config/settings", json={"my_team_keys": ["19999"]}).status_code == 200
    payload = client.get("/api/matches", params={"upcoming": 1}).json()
    assert payload["upcoming"] is None
    assert "19999" in payload["upcoming_note"]
    assert "待打比赛" in payload["upcoming_note"]
