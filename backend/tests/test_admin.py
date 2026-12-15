"""契约 §7：重载配置、备份。"""

from __future__ import annotations

import json
import shutil
import sqlite3

from conftest import ADMIN_CODE, CONFIG_DIR, TEST_PASSWORD, ensure_admin_identity


def test_reload_config_ok(api, client, admin_headers):
    resp = client.post("/api/admin/reload-config", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["config_ver"] == "0.2.0"
    assert body["forms_count"] == 2
    assert set(body["form_types"]) == {"on_field", "off_field"}
    # 队员人数来自 config/members.json，会随队伍规模变化，不写死具体值
    assert body["members_count"] >= 1
    assert body["reloaded_at"]


def test_reload_rejects_broken_config_and_keeps_old(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir()
    shutil.copy(CONFIG_DIR / "forms.json", cfg / "forms.json")
    shutil.copy(CONFIG_DIR / "members.json", cfg / "members.json")
    monkeypatch.setenv("SCOUTING_DATA_ROOT", str(tmp_path / "runtime"))
    monkeypatch.setenv("SCOUTING_CONFIG_DIR", str(cfg))

    from fastapi.testclient import TestClient

    from app.core import auth as auth_mod
    from app.core.ratelimit import LIMITER
    from app.main import app

    # 本用例自己起 TestClient（要观察 lifespan 内的旧配置），需手动登录一次
    auth_mod.TOKENS.clear()
    LIMITER.reset()
    auth_mod.write_password_hash(TEST_PASSWORD, tmp_path / "runtime" / "data" / "auth.json")
    ensure_admin_identity(tmp_path / "runtime")

    with TestClient(app) as client:
        token = client.post("/api/auth/login", json={"password": ADMIN_CODE}).json()["token"]
        client.headers.update({"Authorization": f"Bearer {token}"})
        assert client.get("/api/config/forms").json()["config_ver"] == "0.2.0"

        (cfg / "forms.json").write_text("{ 这不是 JSON", encoding="utf-8")
        broken = client.post("/api/admin/reload-config")
        assert broken.status_code == 400, broken.text
        body = broken.json()
        assert body["error"]["code"] == "CONFIG_INVALID"
        assert body["errors"], "必须逐条告诉用户哪里错了"
        # 旧配置继续服务，前端拿到的还是上一版
        assert client.get("/api/config/forms").json()["config_ver"] == "0.2.0"

        shutil.copy(CONFIG_DIR / "forms.json", cfg / "forms.json")
        fixed = client.post("/api/admin/reload-config")
        assert fixed.status_code == 200


def test_backup_creates_verified_snapshot(api, client, admin_headers):
    api.seed_two_teams()
    api.on_field("20001", "Q-1", {"teleop_score": 150})
    api.off_field("20001", {"drivetrain": "mecanum"})

    resp = client.post("/api/admin/backup", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["verified"] is True
    assert body["response_count"] == 2
    assert body["db_bytes"] > 0

    from pathlib import Path

    # A6：接口只回相对路径（不暴露服务器磁盘布局），测试自己拼回运行时目录
    backup_dir = client.runtime_root / body["backup_dir"]
    assert backup_dir.is_dir()
    snapshot = client.runtime_root / body["db_path"]
    assert snapshot.exists() and snapshot.name == "scouting.db"
    assert (client.runtime_root / body["uploads_tar"]).exists()
    assert (backup_dir / "manifest.json").exists()
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sha256"]["scouting.db"] and manifest["sha256"]["uploads.tar"]

    # 快照必须能独立打开并查到同样的数据
    conn = sqlite3.connect(snapshot)
    try:
        assert conn.execute("SELECT count(*) FROM raw_response").fetchone()[0] == 2
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_backup_twice_makes_distinct_dirs(api, client, admin_headers):
    api.seed_two_teams()
    first = client.post("/api/admin/backup", headers=admin_headers).json()
    second = client.post("/api/admin/backup", headers=admin_headers).json()
    assert first["backup_dir"] != second["backup_dir"]
    from pathlib import Path

    for item in (first, second):
        assert (client.runtime_root / item["db_path"]).exists()
