"""契约 §0 / §1：健康检查、表单配置、队员名单。"""

from __future__ import annotations

import pytest

TYPE_ENUM = {
    "single_choice",
    "multi_choice",
    "number",
    "boolean",
    "text",
    "image",
    "path_list",
    "tap_dots",
}


def test_health_reports_db_and_capabilities(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["schema_ver"] == 1
    assert body["config_ver"] == "0.1.2"
    assert body["json1"] is True
    assert body["wal"] is True
    assert body["vacuum_into"] is True
    assert body["sqlite_version"]
    assert isinstance(body["clock_drift_seconds"], int)
    # 出接口时间必须是带时区的 ISO8601
    assert body["time"].endswith("Z") or "+" in body["time"] or "-0" in body["time"][-6:]


def test_runtime_dirs_created_on_startup(client):
    root = client.runtime_root
    assert (root / "data" / "scouting.db").exists()
    for name in ("uploads", "backups", "logs"):
        assert (root / name).is_dir()
    logs = list((root / "logs").glob("app-*.log"))
    assert logs, "启动后应生成 logs/app-YYYYMMDD.log"
    assert "[startup]" in logs[0].read_text(encoding="utf-8")


def test_forms_document_shape(client):
    resp = client.get("/api/config/forms")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"config_ver", "forms"}
    assert body["config_ver"] == "0.1.2"
    forms = body["forms"]
    assert set(forms) == {"on_field", "off_field", "direct"}
    for form_type, form in forms.items():
        assert form["form_type"] == form_type
        assert form["label"] and form["title"]
        assert isinstance(form["fields"], list) and form["fields"]
        keys = [field["key"] for field in form["fields"]]
        assert len(keys) == len(set(keys)), f"{form_type} 字段 key 重复"
        for field in form["fields"]:
            assert {"key", "type", "label"} <= set(field)
            assert field["type"] in TYPE_ENUM
            if field["type"] in ("single_choice", "multi_choice"):
                assert field["options"], f"{field['key']} 缺 options"
                for option in field["options"]:
                    assert option["key"] and option["label"]


def test_on_field_extras_are_declared_and_exist(client):
    """D-118：父题 extras 引用的子题必须真实存在，且挂在正确的阶段题下。"""
    forms = client.get("/api/config/forms").json()["forms"]
    by_key = {field["key"]: field for field in forms["on_field"]["fields"]}
    expected = {
        "auto_path_id": ["auto_paths"],
        "teleop_route": ["teleop_paths"],
        "pollen_zone": ["pollen_zone_dots"],
        "nectar_zone": ["nectar_zone_dots"],
    }
    for parent, children in expected.items():
        assert by_key[parent]["extras"] == children
        for child in children:
            assert child in by_key


def test_forms_etag_returns_304(client):
    first = client.get("/api/config/forms")
    etag = first.headers.get("etag")
    assert etag
    second = client.get("/api/config/forms", headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.content == b""


def test_members_list(client):
    body = client.get("/api/members").json()
    members = body["members"]
    # 队员人数是 config/members.json 的内容，不该被测试写死；
    # 这里只要求「有名单」且每项形状正确（人数会随队伍规模变）。
    assert len(members) >= 1
    for member in members:
        assert set(member) == {"key", "name"}
        assert member["key"] and member["name"]
    keys = [member["key"] for member in members]
    assert len(keys) == len(set(keys)), "队员 key 不能重复"


def test_unknown_route_returns_json_error(client):
    resp = client.get("/api/definitely-not-here")
    assert resp.status_code == 404
    body = resp.json()
    assert body["error"]["code"]
