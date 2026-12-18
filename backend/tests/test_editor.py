"""契约 §13：在线表单编辑器（/api/editor/*，docs/29、docs/decisions/07）。

覆盖：
- 权限：未登录 401；editor / admin 可用；普通队员与公共口令 403；
- field-keys：当前 key + 历史版本 key + raw_response 顶层 key；DB 读失败退化；
- sync：只替换目标表 fields，保留 _comment / 另一张表 / form 级元数据 / help / 未知属性；
  完整校验、CONFIG_INVALID 零副作用、changed:false、复用历史 key 警告；
- history：新的在前、limit 1–100、坏行跳过、previous_available；
- restore：恢复最近且与当前不同的版本、无旧版 400 NO_PREVIOUS_VERSION、旧版非法 400 CONFIG_INVALID；
- dry-run：发布元数据 + 草稿 fields、未知 key / 未知 note key、校验器错误与 flags、不写库；
- 并发：同进程 sync 串行，最后写入者胜出。
"""

from __future__ import annotations

import copy
import json
import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conftest import ADMIN_CODE, ADMIN_MEMBER, CONFIG_DIR, TEST_PASSWORD

# 只用于临时数据根下的测试身份；不含任何真实口令/登录码
EDITOR_CODE = "EDITOR2026"
MEMBER_CODE = "MEMBER2026"
EDITOR_MEMBER = {"key": "editor", "name": "表单编辑"}
MEMBER_MEMBER = {"key": "member_x", "name": "普通队员"}
SYNC_ACTION = "sync"


# ---------------------------------------------------------------------- fixtures
@pytest.fixture()
def editor_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """独立数据根 + 独立 config 副本：绝不碰真实 data/ 与真实 config/。"""
    from app.core import auth as auth_mod
    from app.core import identities as identities_mod
    from app.core import ratelimit

    root = tmp_path / "runtime"
    cfg = tmp_path / "config"
    cfg.mkdir()
    shutil.copy(CONFIG_DIR / "forms.json", cfg / "forms.json")
    shutil.copy(CONFIG_DIR / "members.json", cfg / "members.json")
    monkeypatch.setenv("SCOUTING_DATA_ROOT", str(root))
    monkeypatch.setenv("SCOUTING_CONFIG_DIR", str(cfg))

    auth_mod.TOKENS.clear()
    ratelimit.LIMITER.reset()
    (root / "data").mkdir(parents=True, exist_ok=True)
    auth_mod.write_password_hash(TEST_PASSWORD, root / "data" / "auth.json")
    records = {
        ADMIN_MEMBER["key"]: dict(ADMIN_MEMBER, code=ADMIN_CODE),
        EDITOR_MEMBER["key"]: dict(EDITOR_MEMBER, code=EDITOR_CODE),
        MEMBER_MEMBER["key"]: dict(MEMBER_MEMBER, code=MEMBER_CODE),
    }
    identities_mod.save_identities(records, root / "data" / "identities.json")
    return {"root": root, "config": cfg}


@pytest.fixture()
def editor_client(editor_env: dict[str, Path]):
    """以 editor 身份登录的 TestClient（隔离在 editor_env 的临时数据根里）。"""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        test_client.editor_root = editor_env["root"]  # type: ignore[attr-defined]
        test_client.editor_config = editor_env["config"]  # type: ignore[attr-defined]
        test_client.editor_env = editor_env  # type: ignore[attr-defined]
        test_client.headers.update(login_headers(test_client, EDITOR_CODE))
        yield test_client


# ---------------------------------------------------------------------- helpers
def login_headers(client, code: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": code})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def read_forms(env: dict) -> dict:
    return json.loads((env["config"] / "forms.json").read_text(encoding="utf-8"))


def published_fields(client, form_type: str = "on_field") -> list[dict]:
    resp = client.get("/api/config/forms")
    assert resp.status_code == 200, resp.text
    return copy.deepcopy(resp.json()["forms"][form_type]["fields"])


def get_field(fields: list[dict], key: str) -> dict:
    for field in fields:
        if field.get("key") == key:
            return field
    raise AssertionError(f"字段 {key} 不在 fields 中")


def without_key(fields: list[dict], key: str) -> list[dict]:
    return [f for f in fields if f.get("key") != key]


def sync(client, fields: list[dict], form_type: str = "on_field", **kwargs):
    return client.post(
        f"/api/editor/forms/{form_type}/sync", json={"fields": fields}, **kwargs
    )


def restore(client, form_type: str = "on_field", **kwargs):
    return client.post(f"/api/editor/forms/{form_type}/restore", **kwargs)


def dry_run(client, body: dict, form_type: str = "on_field", **kwargs):
    return client.post(f"/api/editor/forms/{form_type}/dry-run", json=body, **kwargs)


def field_keys(client, form_type: str = "on_field", **kwargs):
    return client.get(f"/api/editor/forms/{form_type}/field-keys", **kwargs)


def history(client, form_type: str = "on_field", **params):
    return client.get(f"/api/editor/forms/{form_type}/history", params=params)


def history_path(root: Path, form_type: str = "on_field") -> Path:
    return root / "data" / "forms-history" / f"{form_type}.jsonl"


def read_history_records(root: Path, form_type: str = "on_field") -> list[dict]:
    path = history_path(root, form_type)
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def backup_files(root: Path) -> list[Path]:
    directory = root / "data" / "forms-history" / "backups"
    if not directory.exists():
        return []
    return sorted(directory.glob("*.json"))


def db_state(root: Path) -> tuple[str, int]:
    db = sqlite3.connect(root / "data" / "scouting.db")
    try:
        row = db.execute(
            "SELECT config_ver, schema_ver FROM app_config WHERE id = 1"
        ).fetchone()
    finally:
        db.close()
    assert row is not None
    return str(row[0]), int(row[1])


def insert_raw_response(
    root: Path,
    form_type: str,
    payload: dict,
    *,
    match_label: str = "Q-1",
    team_key: str = "19725",
) -> None:
    db = sqlite3.connect(root / "data" / "scouting.db")
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute(
            "INSERT OR IGNORE INTO team(team_key, team_name) VALUES (?, ?)",
            (team_key, "测试小队"),
        )
        db.execute(
            "INSERT INTO raw_response(form_type, team_key, match_label, submitter, payload)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                form_type,
                team_key,
                match_label,
                "测试提交人",
                json.dumps(payload, ensure_ascii=False),
            ),
        )
        db.commit()
    finally:
        db.close()


def raw_response_count(root: Path) -> int:
    db = sqlite3.connect(root / "data" / "scouting.db")
    try:
        row = db.execute("SELECT COUNT(*) FROM raw_response").fetchone()
    finally:
        db.close()
    return int(row[0])


def uploads_snapshot(root: Path) -> list[str]:
    uploads = root / "uploads"
    if not uploads.exists():
        return []
    return sorted(str(p.relative_to(root)) for p in uploads.rglob("*") if p.is_file())


# ---------------------------------------------------------------------- 权限
def test_permissions_and_form_type_guard(editor_client):
    client = editor_client
    published = published_fields(client)

    # 未登录 → 401
    for method, url, kwargs in (
        ("GET", "/api/editor/forms/on_field/field-keys", {}),
        ("GET", "/api/editor/forms/on_field/history", {}),
        ("POST", "/api/editor/forms/on_field/sync", {"json": {"fields": published}}),
        ("POST", "/api/editor/forms/on_field/restore", {"json": {}}),
        (
            "POST",
            "/api/editor/forms/on_field/dry-run",
            {"json": {"fields": published, "payload": {}}},
        ),
    ):
        resp = client.request(method, url, headers={"Authorization": ""}, **kwargs)
        assert resp.status_code == 401, (url, resp.text)

    # editor 可用
    assert field_keys(client).status_code == 200
    assert history(client).status_code == 200

    # editor 不是管理员：/api/admin/* 仍然 403
    denied_admin = client.post("/api/admin/reload-config")
    assert denied_admin.status_code == 403, denied_admin.text
    assert denied_admin.json()["error"]["code"] == "FORBIDDEN"

    # 普通队员 / 公共口令（无身份）→ 403 需要表单编辑权限
    for code in (MEMBER_CODE, TEST_PASSWORD):
        headers = login_headers(client, code)
        for method, url, kwargs in (
            ("GET", "/api/editor/forms/on_field/field-keys", {}),
            ("GET", "/api/editor/forms/on_field/history", {}),
            ("POST", "/api/editor/forms/on_field/sync", {"json": {"fields": published}}),
            ("POST", "/api/editor/forms/on_field/restore", {"json": {}}),
            (
                "POST",
                "/api/editor/forms/on_field/dry-run",
                {"json": {"fields": published, "payload": {}}},
            ),
        ):
            resp = client.request(method, url, headers=headers, **kwargs)
            assert resp.status_code == 403, (code, url, resp.text)
            assert resp.json() == {
                "error": {"code": "FORBIDDEN", "message": "需要表单编辑权限"}
            }, (code, url, resp.text)

    # admin 也可用
    admin = login_headers(client, ADMIN_CODE)
    ok = field_keys(client, "off_field", headers=admin)
    assert ok.status_code == 200, ok.text
    assert ok.json()["form_type"] == "off_field"

    # 只允许 on_field / off_field（direct 已下线）
    for method, url, kwargs in (
        ("GET", "/api/editor/forms/direct/field-keys", {}),
        ("GET", "/api/editor/forms/direct/history", {}),
        ("POST", "/api/editor/forms/direct/sync", {"json": {"fields": published}}),
        ("POST", "/api/editor/forms/direct/restore", {"json": {}}),
        (
            "POST",
            "/api/editor/forms/direct/dry-run",
            {"json": {"fields": published, "payload": {}}},
        ),
    ):
        resp = client.request(method, url, **kwargs)
        assert resp.status_code == 400, (url, resp.text)
        assert resp.json() == {
            "error": {"code": "FORM_TYPE_INVALID", "message": "未知表单类型"}
        }, (url, resp.text)

    # 以上 403/400 都没有改配置
    assert read_forms(client.editor_env)["config_ver"] == "0.2.1"
    assert db_state(client.editor_root) == ("0.2.1", 4)


# ---------------------------------------------------------------------- field-keys
def test_field_keys_merge_raw_response_and_degrade(editor_client):
    client = editor_client
    root = client.editor_root

    forms = read_forms(client.editor_env)
    current = [f["key"] for f in forms["forms"]["on_field"]["fields"]]
    initial = field_keys(client)
    assert initial.status_code == 200, initial.text
    assert initial.json() == {
        "form_type": "on_field",
        "current_keys": current,
        "historical_keys": sorted(current),
    }

    # raw_response 里的顶层 key（当前字段表里没有）也要进 historical_keys
    insert_raw_response(root, "on_field", {"legacy_raw_key": 1})
    after = field_keys(client).json()
    assert after["current_keys"] == current
    assert after["historical_keys"] == sorted(set(current) | {"legacy_raw_key"})

    # 去掉 summary 发布后：current 不含 summary；历史版本仍保留它
    stripped = without_key(published_fields(client), "summary")
    resp = sync(client, stripped)
    assert resp.status_code == 200, resp.text
    keys = field_keys(client).json()
    assert keys["current_keys"] == [f["key"] for f in stripped]
    assert "summary" not in keys["current_keys"]
    assert keys["historical_keys"] == sorted(
        {f["key"] for f in stripped} | {"summary", "legacy_raw_key"}
    )
    assert keys["historical_keys"] == sorted(set(keys["historical_keys"]))

    # DB 只读探测失败：field-keys 退化（不 500），仍保留 current ∪ 历史版本 key
    ctx = client.app.state.ctx
    old_db = ctx.db_file
    ctx.db_file = root / "data" / "no-such-dir" / "missing.db"
    try:
        degraded = field_keys(client)
    finally:
        ctx.db_file = old_db
    assert degraded.status_code == 200, degraded.text
    dbody = degraded.json()
    assert dbody["current_keys"] == [f["key"] for f in stripped]
    assert dbody["historical_keys"] == sorted({f["key"] for f in stripped} | {"summary"})

    # 恢复真实 DB 路径后 raw_response key 又回来
    assert field_keys(client).json()["historical_keys"] == keys["historical_keys"]

    # off_field 与 on_field 互不串
    off = field_keys(client, "off_field").json()
    off_current = [
        f["key"] for f in read_forms(client.editor_env)["forms"]["off_field"]["fields"]
    ]
    assert off == {
        "form_type": "off_field",
        "current_keys": off_current,
        "historical_keys": sorted(off_current),
    }


# ---------------------------------------------------------------------- sync
def test_sync_preserves_metadata_and_publishes(editor_client, editor_env):
    client = editor_client
    root = editor_env["root"]
    forms_file = editor_env["config"] / "forms.json"
    original_bytes = forms_file.read_bytes()
    original = json.loads(original_bytes.decode("utf-8"))
    assert isinstance(original.get("_comment"), list)
    on_field_meta = {
        k: copy.deepcopy(v)
        for k, v in original["forms"]["on_field"].items()
        if k != "fields"
    }
    off_field_orig = copy.deepcopy(original["forms"]["off_field"])
    comment_orig = copy.deepcopy(original["_comment"])
    original_fields = copy.deepcopy(original["forms"]["on_field"]["fields"])
    real_config_before = (CONFIG_DIR / "forms.json").read_bytes()

    fields = copy.deepcopy(original_fields)
    tips = get_field(fields, "teleop_tips")
    tips["help"] = "旧帮助文字"
    tips["x_legacy"] = {"keep": True}
    fields.append(
        {
            "key": "new_probe_key",
            "type": "number",
            "label": "新探测项",
            "min": 0,
            "max": 10,
            "help": "新字段帮助",
            "x_note": "保留",
        }
    )
    fields = without_key(fields, "summary")
    score = get_field(fields, "teleop_score")
    score["type"] = "text"
    score.pop("min", None)
    score.pop("max", None)
    get_field(fields, "auto_park")["label"] = "自动阶段停靠（新）"

    ctx = client.app.state.ctx
    reload_before = ctx.config.reload_count
    resp = sync(client, fields)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {
        "ok",
        "changed",
        "form_type",
        "config_ver",
        "fields_count",
        "added_keys",
        "removed_keys",
        "warnings",
        "synced_at",
        "history_id",
    }
    assert body["ok"] is True and body["changed"] is True
    assert body["form_type"] == "on_field"
    assert body["config_ver"] == "0.2.2"
    assert body["fields_count"] == len(fields)
    assert body["added_keys"] == ["new_probe_key"]
    assert body["removed_keys"] == ["summary"]
    assert body["warnings"] == [
        "新增 key：new_probe_key（暂无历史数据，简报/总报告数据源暂未调整）",
        "停用 key：summary（历史数据保留在库中，新表单不再显示，简报/总报告数据源暂未调整）",
        "字段 teleop_score 类型由 number 改为 text（历史数据保留，旧值可能无法按新类型解释）",
    ]
    assert body["synced_at"]
    assert body["history_id"]
    assert ctx.config.reload_count == reload_before + 1

    # 磁盘：只替换目标表 fields + config_ver；_comment / 另一张表 / form 级元数据 / 字段旧属性全保留
    written = json.loads(forms_file.read_text(encoding="utf-8"))
    assert written["config_ver"] == "0.2.2"
    assert written["_comment"] == comment_orig
    assert written["forms"]["off_field"] == off_field_orig
    for key, value in on_field_meta.items():
        assert written["forms"]["on_field"][key] == value, key
    assert set(written["forms"]["on_field"]) == set(original["forms"]["on_field"])
    assert written["forms"]["on_field"]["fields"] == fields
    assert get_field(written["forms"]["on_field"]["fields"], "teleop_tips") == {
        **get_field(original_fields, "teleop_tips"),
        "help": "旧帮助文字",
        "x_legacy": {"keep": True},
    }
    # 真实 config / members.json 不被碰
    assert (CONFIG_DIR / "forms.json").read_bytes() == real_config_before
    assert (editor_env["config"] / "members.json").read_bytes() == (
        CONFIG_DIR / "members.json"
    ).read_bytes()

    # 内存 / 公开接口 / health / DB 同步更新
    assert client.get("/api/config/forms").json()["config_ver"] == "0.2.2"
    assert client.get("/api/config/forms").json()["forms"]["on_field"]["fields"] == fields
    health = client.get("/api/health")
    assert health.status_code == 200, health.text
    assert health.json()["config_ver"] == "0.2.2"
    assert db_state(root) == ("0.2.2", 4)

    # 发布历史：先补 snapshot（旧状态），再追加 sync；旧 forms.json 字节备份
    records = read_history_records(root)
    assert [r["action"] for r in records] == ["snapshot", "sync"]
    snapshot, sync_record = records
    assert snapshot["fields"] == original_fields
    assert snapshot["config_ver_before"] == "0.2.1"
    assert snapshot["config_ver_after"] == "0.2.1"
    assert snapshot["saved_by"] == "表单编辑"
    assert snapshot["field_count"] == len(original_fields)
    assert snapshot["id"]
    assert sync_record["id"] == body["history_id"]
    assert sync_record["saved_at"] == body["synced_at"]
    assert sync_record["fields"] == fields
    assert sync_record["config_ver_before"] == "0.2.1"
    assert sync_record["config_ver_after"] == "0.2.2"
    assert sync_record["saved_by"] == "表单编辑"
    assert sync_record["field_count"] == len(fields)
    backups = backup_files(root)
    assert len(backups) == 1
    assert backups[0].read_bytes() == original_bytes
    assert not history_path(root, "off_field").exists()

    # 历史/备份全部落在数据根下，没有进 config 或仓库
    assert not list((editor_env["config"]).glob("*history*"))
    assert not list((editor_env["config"]).glob("*.jsonl"))

    # 管理员 reload 后仍读到新版本（磁盘格式可被 ConfigStore 重新载入）
    admin = login_headers(client, ADMIN_CODE)
    reloaded = client.post("/api/admin/reload-config", headers=admin)
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["config_ver"] == "0.2.2"
    assert published_fields(client) == fields


def test_sync_same_fields_is_noop(editor_client):
    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    before = forms_file.read_bytes()
    fields = published_fields(client)
    ctx = client.app.state.ctx
    reload_before = ctx.config.reload_count

    resp = sync(client, fields)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {
        "ok",
        "changed",
        "form_type",
        "config_ver",
        "fields_count",
        "added_keys",
        "removed_keys",
        "warnings",
        "synced_at",
        "history_id",
    }
    assert body["ok"] is True and body["changed"] is False
    assert body["form_type"] == "on_field"
    assert body["config_ver"] == "0.2.1"
    assert body["fields_count"] == len(fields)
    assert body["added_keys"] == []
    assert body["removed_keys"] == []
    assert body["warnings"] == []
    assert body["history_id"] is None
    assert body["synced_at"]

    # 不落盘、不升版、不记历史、不写备份、不重载
    assert forms_file.read_bytes() == before
    assert ctx.config.reload_count == reload_before
    assert not (root / "data" / "forms-history").exists()
    assert db_state(root) == ("0.2.1", 4)
    assert published_fields(client) == fields
    assert client.get("/api/config/forms").json()["config_ver"] == "0.2.1"
    assert not history_path(root).exists()
    assert backup_files(root) == []


def test_sync_reused_history_key_warns(editor_client):
    client = editor_client
    root = client.editor_root
    original = published_fields(client)
    summary_field = copy.deepcopy(get_field(original, "summary"))

    # 第一次：去掉 summary（停用警告）
    stripped = without_key(original, "summary")
    first = sync(client, stripped)
    assert first.status_code == 200, first.text
    assert first.json()["warnings"] == [
        "停用 key：summary（历史数据保留在库中，新表单不再显示，简报/总报告数据源暂未调整）"
    ]
    assert first.json()["removed_keys"] == ["summary"]
    assert first.json()["added_keys"] == []

    # 历史 raw_response 有 legacy_raw_key（字段表已没有）→ 加回它应当提示「复用历史 key」
    insert_raw_response(root, "on_field", {"legacy_raw_key": 1})

    rebuilt = copy.deepcopy(stripped)
    rebuilt.append(copy.deepcopy(summary_field))
    rebuilt.append(
        {"key": "legacy_raw_key", "type": "number", "label": "旧 key", "min": 0, "max": 10}
    )
    rebuilt.append({"key": "brand_new_key", "type": "text", "label": "全新 key"})
    second = sync(client, rebuilt)
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["config_ver"] == "0.2.3"
    assert body["added_keys"] == ["summary", "legacy_raw_key", "brand_new_key"]
    assert body["removed_keys"] == []
    assert body["warnings"] == [
        "复用历史 key：summary（历史数据可继续读取，简报/总报告数据源暂未调整）",
        "复用历史 key：legacy_raw_key（历史数据可继续读取，简报/总报告数据源暂未调整）",
        "新增 key：brand_new_key（暂无历史数据，简报/总报告数据源暂未调整）",
    ]
    # 历史：snapshot(原始) + sync(第一次) + sync(第二次)；不重复补 snapshot
    records = read_history_records(root)
    assert [r["action"] for r in records] == ["snapshot", "sync", "sync"]
    assert records[0]["fields"] == original
    assert records[1]["fields"] == stripped
    assert records[2]["fields"] == rebuilt
    assert records[2]["config_ver_before"] == "0.2.2"
    assert records[2]["config_ver_after"] == "0.2.3"
    assert records[2]["id"] == body["history_id"]
    assert len(backup_files(root)) == 2
    assert db_state(root) == ("0.2.3", 4)


# ---- 非法候选：CONFIG_INVALID，零副作用
def _mut_duplicate_key(fields):
    fields.append({"key": "summary", "type": "text", "label": "重复 key"})
    return fields, "字段 key 重复"


def _mut_bad_key(fields):
    fields.append({"key": "Bad-Key", "type": "text", "label": "坏 key"})
    return fields, "只允许小写字母"


def _mut_unknown_type(fields):
    fields.append({"key": "probe_weird", "type": "weird", "label": "未知题型"})
    return fields, "未知题型"


def _mut_empty_label(fields):
    fields.append({"key": "probe_label", "type": "text", "label": "   "})
    return fields, "label: 必须是非空字符串"


def _mut_bad_extras(fields):
    fields.append(
        {"key": "probe_extras", "type": "text", "label": "附加", "extras": ["nope"]}
    )
    return fields, "引用了不存在的字段 'nope'"


def _mut_bad_hidden_when(fields):
    fields.append(
        {
            "key": "probe_hidden",
            "type": "text",
            "label": "联动",
            "hidden_when": {"field": "auto_park"},
        }
    )
    return fields, "in 与 not_in 至少要有一个"


def _mut_bad_presets(fields):
    fields.append(
        {
            "key": "probe_paths",
            "type": "path_list",
            "label": "测试路径",
            "presets": [
                {
                    "key": "p1",
                    "label": "预设",
                    "points": [[0.5, 0.5]],
                    "fills": {"missing_target": True},
                }
            ],
        }
    )
    return fields, "presets[0].fills: 引用了不存在的字段 'missing_target'"


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        pytest.param(_mut_duplicate_key, "字段 key 重复", id="duplicate-key"),
        pytest.param(_mut_bad_key, "只允许小写字母", id="bad-key"),
        pytest.param(_mut_unknown_type, "未知题型", id="unknown-type"),
        pytest.param(_mut_empty_label, "label: 必须是非空字符串", id="empty-label"),
        pytest.param(_mut_bad_extras, "引用了不存在的字段 'nope'", id="bad-extras"),
        pytest.param(_mut_bad_hidden_when, "in 与 not_in 至少要有一个", id="bad-hidden-when"),
        pytest.param(_mut_bad_presets, "presets[0].fills: 引用了不存在的字段", id="bad-presets"),
    ],
)
def test_sync_rejects_invalid_fields_without_side_effects(editor_client, mutate, expected):
    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    before = forms_file.read_bytes()
    ctx = client.app.state.ctx
    reload_before = ctx.config.reload_count
    fields, expected_text = mutate(published_fields(client))

    resp = sync(client, fields)
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body["error"]["code"] == "CONFIG_INVALID"
    assert body["error"]["message"] == "表单校验失败，未写入（当前配置保持不变）"
    assert isinstance(body.get("errors"), list) and body["errors"]
    assert all(isinstance(item, str) for item in body["errors"])
    assert any(expected_text in item for item in body["errors"]), body["errors"]

    # 零副作用：文件/内存/DB/历史/备份全部不变
    assert forms_file.read_bytes() == before
    assert ctx.config.reload_count == reload_before
    assert not (root / "data" / "forms-history").exists()
    assert published_fields(client) == json.loads(before.decode("utf-8"))["forms"]["on_field"]["fields"]
    assert client.get("/api/config/forms").json()["config_ver"] == "0.2.1"
    assert db_state(root) == ("0.2.1", 4)


def test_sync_request_shape_errors(editor_client):
    client = editor_client
    root = client.editor_root
    before = (client.editor_config / "forms.json").read_bytes()

    for payload in ({}, {"fields": "not-array"}, {"fields": {"summary": {}}}, {"fields": None}):
        resp = client.post("/api/editor/forms/on_field/sync", json=payload)
        assert resp.status_code == 400, (payload, resp.text)
        err = resp.json()["error"]
        assert err["code"] == "VALIDATION_ERROR"
        assert err.get("field") == "fields"
        assert "fields 必填且必须是字段定义数组" in err["message"]

    # 非对象 JSON 请求体
    resp = client.post("/api/editor/forms/on_field/sync", json=[1, 2])
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    # 完全没有请求体
    resp = client.post("/api/editor/forms/on_field/sync")
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

    assert (client.editor_config / "forms.json").read_bytes() == before
    assert not (root / "data" / "forms-history").exists()
    assert db_state(root) == ("0.2.1", 4)


# ---------------------------------------------------------------------- off_field 隔离
def test_off_field_sync_and_restore_do_not_touch_on_field(editor_client, editor_env):
    client = editor_client
    root = editor_env["root"]
    forms_file = editor_env["config"] / "forms.json"
    original = json.loads(forms_file.read_text(encoding="utf-8"))
    on_field_orig = copy.deepcopy(original["forms"]["on_field"])
    off_field_meta = {
        k: copy.deepcopy(v)
        for k, v in original["forms"]["off_field"].items()
        if k != "fields"
    }
    comment_orig = copy.deepcopy(original["_comment"])

    fields = copy.deepcopy(original["forms"]["off_field"]["fields"])
    fields = without_key(fields, "oral_note")
    fields.append({"key": "pit_extra", "type": "text", "label": "新增观察项"})

    resp = sync(client, fields, "off_field")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["changed"] is True
    assert body["form_type"] == "off_field"
    assert body["config_ver"] == "0.2.2"
    assert body["added_keys"] == ["pit_extra"]
    assert body["removed_keys"] == ["oral_note"]
    assert body["warnings"] == [
        "新增 key：pit_extra（暂无历史数据，简报/总报告数据源暂未调整）",
        "停用 key：oral_note（历史数据保留在库中，新表单不再显示，简报/总报告数据源暂未调整）",
    ]

    written = json.loads(forms_file.read_text(encoding="utf-8"))
    assert written["config_ver"] == "0.2.2"
    assert written["_comment"] == comment_orig
    assert written["forms"]["on_field"] == on_field_orig
    for key, value in off_field_meta.items():
        assert written["forms"]["off_field"][key] == value, key
    assert written["forms"]["off_field"]["fields"] == fields

    assert history_path(root, "off_field").exists()
    assert not history_path(root, "on_field").exists()
    off_records = read_history_records(root, "off_field")
    assert [r["action"] for r in off_records] == ["snapshot", "sync"]
    assert off_records[0]["fields"] == original["forms"]["off_field"]["fields"]
    assert off_records[1]["id"] == body["history_id"]

    # 恢复 off_field：回到原 fields；on_field 与 _comment 仍原样
    restored = restore(client, "off_field")
    assert restored.status_code == 200, restored.text
    rbody = restored.json()
    assert rbody["ok"] is True and rbody["changed"] is True
    assert rbody["form_type"] == "off_field"
    assert rbody["config_ver"] == "0.2.3"
    assert rbody["fields_count"] == len(original["forms"]["off_field"]["fields"])
    assert rbody["restored_from"] == {
        "id": off_records[0]["id"],
        "saved_at": off_records[0]["saved_at"],
        "config_ver_after": "0.2.1",
    }
    final = json.loads(forms_file.read_text(encoding="utf-8"))
    assert final["forms"]["on_field"] == on_field_orig
    assert final["_comment"] == comment_orig
    assert final["forms"]["off_field"]["fields"] == original["forms"]["off_field"]["fields"]
    assert published_fields(client, "off_field") == original["forms"]["off_field"]["fields"]
    assert published_fields(client, "on_field") == original["forms"]["on_field"]["fields"]
    assert db_state(root) == ("0.2.3", 4)


# ---------------------------------------------------------------------- history
def test_history_ordering_limit_and_previous_available(editor_client):
    client = editor_client
    root = client.editor_root
    original = published_fields(client)

    empty = history(client)
    assert empty.status_code == 200, empty.text
    assert empty.json() == {
        "form_type": "on_field",
        "current_config_ver": "0.2.1",
        "previous_available": False,
        "items": [],
    }

    stripped = without_key(original, "summary")
    first = sync(client, stripped)
    assert first.status_code == 200
    records = read_history_records(root)
    snapshot, sync_record = records

    resp = history(client)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"form_type", "current_config_ver", "previous_available", "items"}
    assert body["form_type"] == "on_field"
    assert body["current_config_ver"] == "0.2.2"
    assert body["previous_available"] is True
    items = body["items"]
    assert [i["action"] for i in items] == ["sync", "snapshot"]
    assert [i["id"] for i in items] == [sync_record["id"], snapshot["id"]]
    item_keys = {
        "id",
        "saved_at",
        "saved_by",
        "action",
        "config_ver_before",
        "config_ver_after",
        "field_count",
    }
    for item in items:
        assert set(item) == item_keys
        assert "fields" not in item
        assert item["saved_by"] == "表单编辑"
    assert items[0]["config_ver_before"] == "0.2.1"
    assert items[0]["config_ver_after"] == "0.2.2"
    assert items[0]["field_count"] == len(stripped)
    assert items[1]["config_ver_before"] == "0.2.1"
    assert items[1]["config_ver_after"] == "0.2.1"
    assert items[1]["field_count"] == len(original)
    assert items[0]["saved_at"] == first.json()["synced_at"]

    # limit
    assert len(history(client, limit=1).json()["items"]) == 1
    assert history(client, limit=1).json()["items"][0]["id"] == sync_record["id"]
    assert len(history(client, limit=100).json()["items"]) == 2
    assert len(history(client, limit=20).json()["items"]) == 2
    for bad in (0, 101, -1):
        bad_resp = history(client, limit=bad)
        assert bad_resp.status_code == 400, (bad, bad_resp.text)
        assert bad_resp.json()["error"]["code"] == "VALIDATION_ERROR"
    bad_text = history(client, limit="abc")
    assert bad_text.status_code == 400, bad_text.text
    assert bad_text.json()["error"]["code"] == "VALIDATION_ERROR"

    # off_field 没有历史 → previous_available false
    off = history(client, "off_field").json()
    assert off["items"] == []
    assert off["previous_available"] is False
    # current_config_ver 是全局配置版本（on_field 发布后已升到 0.2.2）
    assert off["current_config_ver"] == "0.2.2"


def test_history_corrupt_lines_are_skipped(editor_client):
    client = editor_client
    root = client.editor_root
    original = published_fields(client)
    stripped = without_key(original, "summary")
    assert sync(client, stripped).status_code == 200
    path = history_path(root)
    valid_before = read_history_records(root)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("not-json\n")
        fh.write(json.dumps({"id": "", "action": "sync", "fields": []}) + "\n")
        fh.write(json.dumps({"id": "x1", "action": "weird", "fields": []}) + "\n")
        fh.write(json.dumps({"id": "x2", "action": "sync", "fields": "nope"}) + "\n")
        fh.write("\n")

    resp = history(client)
    assert resp.status_code == 200, resp.text
    assert [i["id"] for i in resp.json()["items"]] == [
        valid_before[1]["id"],
        valid_before[0]["id"],
    ]
    assert resp.json()["previous_available"] is True
    keys = field_keys(client).json()
    assert "summary" in keys["historical_keys"]
    # 坏行不影响恢复：仍能回到 snapshot（原始 fields）
    restored = restore(client)
    assert restored.status_code == 200, restored.text
    assert restored.json()["restored_from"]["id"] == valid_before[0]["id"]
    assert published_fields(client) == original


def test_history_all_corrupt_is_empty_not_error(editor_client):
    client = editor_client
    root = client.editor_root
    path = history_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("garbage\n{}\n[1,2,3]\n", encoding="utf-8")

    resp = history(client)
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []
    assert resp.json()["previous_available"] is False

    keys = field_keys(client)
    assert keys.status_code == 200, keys.text
    current = [f["key"] for f in published_fields(client)]
    assert keys.json()["historical_keys"] == sorted(current)

    no_prev = restore(client)
    assert no_prev.status_code == 400, no_prev.text
    assert no_prev.json() == {
        "error": {"code": "NO_PREVIOUS_VERSION", "message": "没有可恢复的上一版"}
    }


# ---------------------------------------------------------------------- restore
def test_restore_previous_version_roundtrip(editor_client):
    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    original = published_fields(client)
    stripped = without_key(original, "summary")

    first = sync(client, stripped)
    assert first.status_code == 200, first.text
    history_after_sync = read_history_records(root)
    snapshot, sync_record = history_after_sync
    forms_before_restore = forms_file.read_bytes()

    # 请求体里带 id 也不参与选择（契约：不接受指定历史 id）
    restored = restore(client, json={"id": "not-a-real-id"})
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert set(body) == {
        "ok",
        "changed",
        "form_type",
        "config_ver",
        "fields_count",
        "added_keys",
        "removed_keys",
        "warnings",
        "synced_at",
        "history_id",
        "restored_from",
    }
    assert body["ok"] is True and body["changed"] is True
    assert body["form_type"] == "on_field"
    assert body["config_ver"] == "0.2.3"
    assert body["fields_count"] == len(original)
    assert body["added_keys"] == ["summary"]
    assert body["removed_keys"] == []
    assert body["warnings"] == [
        "复用历史 key：summary（历史数据可继续读取，简报/总报告数据源暂未调整）"
    ]
    assert body["restored_from"] == {
        "id": snapshot["id"],
        "saved_at": snapshot["saved_at"],
        "config_ver_after": "0.2.1",
    }
    assert body["history_id"] and body["history_id"] != snapshot["id"]
    assert body["synced_at"]

    # 文件 / 内存 / DB / 历史
    assert published_fields(client) == original
    assert client.get("/api/config/forms").json()["config_ver"] == "0.2.3"
    assert db_state(root) == ("0.2.3", 4)
    written = json.loads(forms_file.read_text(encoding="utf-8"))
    assert written["forms"]["on_field"]["fields"] == original
    assert forms_file.read_bytes() != forms_before_restore

    records = read_history_records(root)
    assert [r["action"] for r in records] == ["snapshot", "sync", "restore"]
    restore_record = records[2]
    assert restore_record["id"] == body["history_id"]
    assert restore_record["fields"] == original
    assert restore_record["config_ver_before"] == "0.2.2"
    assert restore_record["config_ver_after"] == "0.2.3"
    assert restore_record["saved_by"] == "表单编辑"
    assert len(backup_files(root)) == 2

    # 恢复后 previous_available 仍为 true（最近且与当前不同的版本是 sync 的 stripped）
    h = history(client).json()
    assert h["current_config_ver"] == "0.2.3"
    assert h["previous_available"] is True
    assert [i["action"] for i in h["items"]] == ["restore", "sync", "snapshot"]

    # 再 restore 一次：无可空请求体，回到 stripped（选 sync 记录的 fields）
    second = restore(client)
    assert second.status_code == 200, second.text
    sbody = second.json()
    assert sbody["config_ver"] == "0.2.4"
    assert sbody["restored_from"]["id"] == sync_record["id"]
    assert sbody["added_keys"] == []
    assert sbody["removed_keys"] == ["summary"]
    assert sbody["warnings"] == [
        "停用 key：summary（历史数据保留在库中，新表单不再显示，简报/总报告数据源暂未调整）"
    ]
    assert published_fields(client) == stripped
    records = read_history_records(root)
    assert [r["action"] for r in records] == ["snapshot", "sync", "restore", "restore"]
    assert records[3]["fields"] == stripped
    assert records[3]["config_ver_before"] == "0.2.3"
    assert records[3]["config_ver_after"] == "0.2.4"
    assert db_state(root) == ("0.2.4", 4)
    assert history(client).json()["previous_available"] is True


def test_restore_without_history_returns_no_previous(editor_client):
    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    before = forms_file.read_bytes()

    resp = restore(client, json={})
    assert resp.status_code == 400, resp.text
    assert resp.json() == {
        "error": {"code": "NO_PREVIOUS_VERSION", "message": "没有可恢复的上一版"}
    }
    assert forms_file.read_bytes() == before
    assert not (root / "data" / "forms-history").exists()
    assert db_state(root) == ("0.2.1", 4)

    # 无请求体也走同一错误（请求形状没问题）
    resp = restore(client)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "NO_PREVIOUS_VERSION"


def test_restore_rejects_invalid_previous_version(editor_client):
    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    original = published_fields(client)
    stripped = without_key(original, "summary")
    assert sync(client, stripped).status_code == 200
    before = forms_file.read_bytes()
    history_before = read_history_records(root)
    backups_before = backup_files(root)

    # 往历史文件追加一个「形状合法但 fields 非法」的最新版本
    bad_record = {
        "id": "bad-previous-version",
        "saved_at": "2026-12-18T00:00:00+08:00",
        "saved_by": "破坏者",
        "action": "sync",
        "config_ver_before": "0.2.1",
        "config_ver_after": "0.2.2",
        "fields": [{"key": "bad_probe", "type": "weird", "label": "坏字段"}],
        "field_count": 1,
    }
    with history_path(root).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(bad_record, ensure_ascii=False) + "\n")

    resp = restore(client)
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body["error"]["code"] == "CONFIG_INVALID"
    assert body["error"]["message"] == "表单校验失败，未写入（当前配置保持不变）"
    assert any("未知题型" in item for item in body["errors"]), body["errors"]

    # 零副作用（历史文件本身只多了测试追加的那一行）
    assert forms_file.read_bytes() == before
    assert published_fields(client) == stripped
    assert client.get("/api/config/forms").json()["config_ver"] == "0.2.2"
    assert db_state(root) == ("0.2.2", 4)
    assert backup_files(root) == backups_before
    records = read_history_records(root)
    assert [r["id"] for r in records][-1] == "bad-previous-version"
    assert len(records) == len(history_before) + 1
    # 内存配置仍是已发布的 stripped（不是坏候选）
    assert published_fields(client) == stripped


def test_restore_history_survives_restart(editor_env):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as first:
        first.headers.update(login_headers(first, EDITOR_CODE))
        original = published_fields(first)
        stripped = without_key(original, "summary")
        assert sync(first, stripped).status_code == 200
        assert history(first).json()["items"][0]["action"] == "sync"

    # 模拟进程重启：同一数据根 / 同一 config，新的 TestClient（重新走 lifespan）
    with TestClient(app) as second:
        second.headers.update(login_headers(second, EDITOR_CODE))
        assert [f["key"] for f in published_fields(second)] == [f["key"] for f in stripped]
        h = history(second).json()
        assert [i["action"] for i in h["items"]] == ["sync", "snapshot"]
        assert h["previous_available"] is True
        restored = restore(second)
        assert restored.status_code == 200, restored.text
        assert published_fields(second) == original
        records = read_history_records(editor_env["root"])
        assert [r["action"] for r in records] == ["snapshot", "sync", "restore"]
        assert records[0]["fields"] == original


# ---------------------------------------------------------------------- dry-run
def test_dry_run_ok_and_does_not_write(editor_client):
    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    fields = published_fields(client)
    before_forms = forms_file.read_bytes()
    before_uploads = uploads_snapshot(root)
    before_responses = raw_response_count(root)
    before_db_ver = db_state(root)

    resp = dry_run(
        client,
        {
            "fields": fields,
            "payload": {"ball_jam": True, "teleop_score": 12},
            "field_notes": {"ball_jam": "备注"},
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {
        "ok",
        "valid",
        "db",
        "known_keys",
        "unknown_keys",
        "unknown_note_keys",
        "errors",
        "flags",
    }
    assert body["ok"] is True and body["valid"] is True
    assert body["db"] == {"ok": True}
    assert body["known_keys"] == ["ball_jam", "teleop_score"]
    assert body["unknown_keys"] == []
    assert body["unknown_note_keys"] == []
    assert body["errors"] == []
    assert body["flags"] == []

    # 不写 raw_response / 图片 / 文件，不改 forms / config_ver / 历史
    assert forms_file.read_bytes() == before_forms
    assert uploads_snapshot(root) == before_uploads
    assert raw_response_count(root) == before_responses
    assert db_state(root) == before_db_ver == ("0.2.1", 4)
    assert not (root / "data" / "forms-history").exists()
    assert published_fields(client) == fields
    assert client.get("/api/config/forms").json()["config_ver"] == "0.2.1"

    # 缺省 field_notes（不传）也可以
    resp = dry_run(client, {"fields": fields, "payload": {"ball_jam": True}})
    assert resp.status_code == 200, resp.text
    assert resp.json()["valid"] is True


def test_dry_run_reports_unknown_keys_errors_and_flags(editor_client):
    client = editor_client
    fields = published_fields(client)

    # 未知 payload key + 未知 note key + 校验器错误一次收集
    resp = dry_run(
        client,
        {
            "fields": fields,
            "payload": {"ball_jam": True, "nope": 1, "teleop_score": "abc"},
            "field_notes": {"nope2": "备注", "summary": "正常", "ball_jam": 123},
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["valid"] is False
    assert body["known_keys"] == ["ball_jam", "teleop_score"]
    assert body["unknown_keys"] == ["nope"]
    assert body["unknown_note_keys"] == ["nope2"]
    assert {"field": "nope", "code": "PAYLOAD_UNKNOWN_FIELD", "message": "payload 含有未定义字段：nope"} in body["errors"]
    assert any(
        e.get("field") == "teleop_score" and e["code"] == "VALIDATION_ERROR" and "需要数字" in e["message"]
        for e in body["errors"]
    ), body["errors"]
    assert any(e.get("field") == "nope2" and e["code"] == "unknown_field_key" for e in body["errors"]), body["errors"]
    assert any(
        e.get("field") == "field_notes.ball_jam" and e["code"] == "VALIDATION_ERROR"
        for e in body["errors"]
    ), body["errors"]
    assert body["flags"] == []

    # 只有未知 key：即使校验器原本不拒绝，也要列出并使 valid=false
    resp = dry_run(client, {"fields": fields, "payload": {"nope": 1}})
    body = resp.json()
    assert body["valid"] is False
    assert body["errors"] == [
        {"field": "nope", "code": "PAYLOAD_UNKNOWN_FIELD", "message": "payload 含有未定义字段：nope"}
    ]
    assert body["unknown_keys"] == ["nope"]

    # 字段 key 是否存在以「草稿 fields」为准：草稿删掉 summary 后 payload 里的 summary 变未知
    draft = without_key(fields, "summary")
    resp = dry_run(client, {"fields": draft, "payload": {"summary": "旧字段"}})
    body = resp.json()
    assert body["valid"] is False
    assert body["unknown_keys"] == ["summary"]
    assert body["errors"] == [
        {"field": "summary", "code": "PAYLOAD_UNKNOWN_FIELD", "message": "payload 含有未定义字段：summary"}
    ]
    assert body["known_keys"] == []
    # 草稿没有新增字段时，payload 用当前已发布字段照常通过
    resp = dry_run(client, {"fields": draft, "payload": {"ball_jam": False}})
    body = resp.json()
    assert body["valid"] is True
    assert body["errors"] == []

    # 校验收到的 flags 照常返回，不把 valid 置 false
    resp = dry_run(client, {"fields": fields, "payload": {"teleop_score": 600}})
    body = resp.json()
    assert body["valid"] is True
    assert body["errors"] == []
    assert body["flags"] == ["teleop_score 超出范围 0~500（实际 600）"]

    # 草稿新增字段也能通过校验器（用草稿 fields）
    grown = copy.deepcopy(fields)
    grown.append({"key": "draft_only_key", "type": "number", "label": "草稿新字段", "min": 0, "max": 5})
    resp = dry_run(client, {"fields": grown, "payload": {"draft_only_key": 3}})
    body = resp.json()
    assert body["valid"] is True
    assert body["known_keys"] == ["draft_only_key"]
    assert body["errors"] == []


def test_dry_run_request_and_config_errors(editor_client):
    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    fields = published_fields(client)
    before = forms_file.read_bytes()

    # 缺 fields → 400 VALIDATION_ERROR
    resp = dry_run(client, {"payload": {"ball_jam": True}})
    assert resp.status_code == 400, resp.text
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err.get("field") == "fields"
    # fields 非数组
    resp = dry_run(client, {"fields": "nope", "payload": {"ball_jam": True}})
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    # 缺 payload / payload 非对象
    for body in ({"fields": fields}, {"fields": fields, "payload": []}, {"fields": fields, "payload": None}):
        resp = dry_run(client, body)
        assert resp.status_code == 400, (body, resp.text)
        err = resp.json()["error"]
        assert err["code"] == "VALIDATION_ERROR"
        assert err.get("field") == "payload"
        assert "payload 必填且必须是 JSON 对象" in err["message"]
    # field_notes 非对象
    resp = dry_run(client, {"fields": fields, "payload": {}, "field_notes": []})
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    assert resp.json()["error"].get("field") == "field_notes"
    # 非对象请求体
    resp = client.post("/api/editor/forms/on_field/dry-run", json=[1, 2])
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    # 没有请求体
    resp = client.post("/api/editor/forms/on_field/dry-run")
    assert resp.status_code == 400, resp.text

    # 草稿 fields 内容非法 → 400 CONFIG_INVALID（带 errors），仍不写任何东西
    bad = copy.deepcopy(fields)
    bad.append({"key": "summary", "type": "text", "label": "重复"})
    resp = dry_run(client, {"fields": bad, "payload": {}})
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body["error"]["code"] == "CONFIG_INVALID"
    assert "表单校验失败" in body["error"]["message"]
    assert any("字段 key 重复" in item for item in body["errors"]), body["errors"]

    assert forms_file.read_bytes() == before
    assert not (root / "data" / "forms-history").exists()
    assert raw_response_count(root) == 0
    assert db_state(root) == ("0.2.1", 4)


def test_dry_run_db_unavailable(editor_client):
    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    fields = published_fields(client)
    before = forms_file.read_bytes()
    ctx = client.app.state.ctx
    old_db = ctx.db_file
    ctx.db_file = root / "data" / "no-such-dir" / "missing.db"
    try:
        resp = dry_run(client, {"fields": fields, "payload": {"ball_jam": True}})
    finally:
        ctx.db_file = old_db
    assert resp.status_code == 503, resp.text
    assert resp.json() == {"error": {"code": "DB_UNAVAILABLE", "message": "数据库连接失败"}}
    assert forms_file.read_bytes() == before
    assert raw_response_count(root) == 0
    assert db_state(root) == ("0.2.1", 4)

    # 恢复 DB 路径后同一请求 200
    ok = dry_run(client, {"fields": fields, "payload": {"ball_jam": True}})
    assert ok.status_code == 200, ok.text
    assert ok.json()["valid"] is True


# ---------------------------------------------------------------------- 并发
def test_concurrent_sync_last_writer_wins(editor_client, editor_env):
    from app.core import forms_editor

    client = editor_client
    root = editor_env["root"]
    forms_file = editor_env["config"] / "forms.json"
    ctx = client.app.state.ctx
    db_file = root / "data" / "scouting.db"
    original = published_fields(client)
    off_before = copy.deepcopy(client.get("/api/config/forms").json()["forms"]["off_field"])
    base = without_key(original, "summary")
    variant_a = copy.deepcopy(base)
    get_field(variant_a, "auto_park")["label"] = "并发-A"
    variant_b = copy.deepcopy(base)
    get_field(variant_b, "auto_park")["label"] = "并发-B"
    assert variant_a != variant_b

    results: list[dict] = []
    results_lock = threading.Lock()
    barrier = threading.Barrier(2)

    def worker(fields: list[dict], label: str) -> dict:
        conn = sqlite3.connect(db_file, timeout=10)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            barrier.wait(timeout=15)
            result = forms_editor.sync_form_fields(
                ctx.config, conn, db_file, "on_field", fields, label
            )
            with results_lock:
                results.append(result)
            return result
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(worker, variant_a, "并发-A"),
            pool.submit(worker, variant_b, "并发-B"),
        ]
        for future in futures:
            result = future.result(timeout=30)
            assert result["ok"] is True and result["changed"] is True

    # 两个请求都成功，且版本严格递增：先写者 0.2.2，后写者 0.2.3
    assert sorted(r["config_ver"] for r in results) == ["0.2.2", "0.2.3"]
    final_written = json.loads(forms_file.read_text(encoding="utf-8"))
    final_fields = final_written["forms"]["on_field"]["fields"]
    assert final_fields in (variant_a, variant_b)
    # 最后写盘者与版本 0.2.3 的返回结果一致（同一把锁内完成写盘 + 返回）
    last = max(results, key=lambda r: r["config_ver"])
    assert final_written["config_ver"] == "0.2.3"
    assert last["config_ver"] == "0.2.3"
    assert published_fields(client) == final_fields
    assert client.get("/api/config/forms").json()["config_ver"] == "0.2.3"
    assert db_state(root) == ("0.2.3", 4)

    # 历史：snapshot(原始) + sync + sync（第二次不重复补 snapshot）
    records = read_history_records(root)
    assert [r["action"] for r in records] == ["snapshot", "sync", "sync"]
    assert records[0]["fields"] == original
    assert records[1]["fields"] in (variant_a, variant_b)
    assert records[2]["fields"] == final_fields
    assert records[2]["id"] == last["history_id"]
    assert len(backup_files(root)) == 2
    assert "_comment" in final_written

    # 两张表互不影响
    assert final_written["forms"]["off_field"] == off_before


# ---------------------------------------------------------------------- 写失败回滚
def test_write_failure_rolls_back_history_and_backup(editor_client, monkeypatch):
    from app.core import forms_editor

    client = editor_client
    root = client.editor_root
    forms_file = client.editor_config / "forms.json"
    original = published_fields(client)
    stripped = without_key(original, "summary")
    before = forms_file.read_bytes()

    original_atomic_write = forms_editor._atomic_write

    def boom(path, data):
        raise OSError("磁盘已满（测试模拟）")

    monkeypatch.setattr(forms_editor, "_atomic_write", boom)
    resp = sync(client, stripped)
    assert resp.status_code == 500, resp.text
    body = resp.json()
    assert body["error"]["code"] == "CONFIG_WRITE_FAILED"
    assert "当前配置保持不变" in body["error"]["message"]

    # 回滚：forms 字节不变、内存仍是旧配置、历史追加撤销、备份删除、DB 不变
    assert forms_file.read_bytes() == before
    assert published_fields(client) == original
    assert client.get("/api/config/forms").json()["config_ver"] == "0.2.1"
    assert db_state(root) == ("0.2.1", 4)
    assert not history_path(root).exists()
    assert read_history_records(root) == []
    assert backup_files(root) == []
    # 失败没有占用历史 id / 版本；修好之后还能正常发布
    monkeypatch.setattr(forms_editor, "_atomic_write", original_atomic_write)
    retry = sync(client, stripped)
    assert retry.status_code == 200, retry.text
    assert retry.json()["config_ver"] == "0.2.2"
    assert [r["action"] for r in read_history_records(root)] == ["snapshot", "sync"]
