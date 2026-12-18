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
    assert body["schema_ver"] == 4
    assert body["config_ver"] == "0.2.1"
    assert body["json1"] is True
    assert body["wal"] is True
    assert body["vacuum_into"] is True
    # A2：公网可匿名访问的自检端点不暴露 sqlite 具体版本与环境名
    assert "sqlite_version" not in body
    assert "env" not in body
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
    assert body["config_ver"] == "0.2.1"
    forms = body["forms"]
    assert set(forms) == {"on_field", "off_field"}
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
    """D-118：父题 extras 引用的子题必须真实存在，且挂在正确的阶段题下。

    v0.2（D-126）把热区从「区域多选 + 打点」改成纯打点，``pollen_zone`` /
    ``nectar_zone`` 两个父题已删除；D-124/docs/14 §5.3 又把自动路线的文字四选一
    ``auto_path_id`` 删掉（只留 ``auto_paths`` 点图），所以现在唯一还挂子题的
    是手动阶段的 ``teleop_route`` → ``teleop_paths``。
    """
    forms = client.get("/api/config/forms").json()["forms"]
    by_key = {field["key"]: field for field in forms["on_field"]["fields"]}
    expected = {
        "teleop_route": ["teleop_paths"],
    }
    for parent, children in expected.items():
        assert by_key[parent]["extras"] == children
        for child in children:
            assert child in by_key
    # 已删除的父题不得回流
    assert "auto_path_id" not in by_key
    assert "pollen_zone" not in by_key and "nectar_zone" not in by_key
    assert "interference_effect" not in by_key
    assert by_key["interference_score"]["type"] == "number"


def test_auto_path_presets_are_valid_and_fill_existing_fields(client):
    """docs/03 §10.1：预设只是填表加速器——points 是 0–1 坐标，fills 只能指向本表 boolean/number 题。"""
    forms = client.get("/api/config/forms").json()["forms"]
    by_key = {field["key"]: field for field in forms["on_field"]["fields"]}
    auto_paths = by_key["auto_paths"]
    presets = auto_paths.get("presets")
    assert isinstance(presets, list) and len(presets) == 4
    assert len({preset["key"] for preset in presets}) == 4
    for preset in presets:
        assert preset["label"]
        assert 1 <= len(preset["points"]) <= auto_paths["max_points_per_path"]
        for point in preset["points"]:
            assert isinstance(point, list) and len(point) == 2
            assert all(0 <= value <= 1 for value in point), "预设点必须是 0–1 归一化坐标"
        for target, value in (preset.get("fills") or {}).items():
            assert target in by_key, f"预设 {preset['key']} 指向不存在的题 {target}"
            target_type = by_key[target]["type"]
            if target_type == "boolean":
                assert isinstance(value, bool)
            else:
                assert target_type == "number", f"预设 {preset['key']} 只能自动填 boolean/number 题"
                assert not isinstance(value, bool) and isinstance(value, (int, float))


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

def test_prod_hides_api_docs(client):
    """生产模式（默认）下 /docs 与 /openapi.json 必须真的 404，不能被 SPA 回落到 index.html。"""
    assert client.get("/api/health").status_code == 200
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 404, (path, response.status_code)
