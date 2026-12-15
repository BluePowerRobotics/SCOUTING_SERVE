"""pytest 公共夹具。

每个测试都拿**独立的运行时根**（临时目录）+ 真实配置目录（只读），
所以测试之间不会互相污染数据库，也不会碰仓库里的 data/。

约定：``client`` 是 ``TestClient``，``api`` 是几个常用请求的薄封装。
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
CONFIG_DIR = BACKEND_DIR / "config"
if str(BACKEND_DIR) not in sys.path:  # 让 `import app` 在任何 cwd 下都成立
    sys.path.insert(0, str(BACKEND_DIR))


@pytest.fixture()
def runtime_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "runtime"
    monkeypatch.setenv("SCOUTING_DATA_ROOT", str(root))
    monkeypatch.setenv("SCOUTING_CONFIG_DIR", str(CONFIG_DIR))
    return root


TEST_PASSWORD = "test-pass-19725"
# 2026-12-15 用户裁决：管理员沿用 admin 账号登录码 ADMIN19725（不另设口令）
ADMIN_CODE = "ADMIN19725"
ADMIN_MEMBER = {"key": "admin", "name": "管理员"}


def ensure_admin_identity(root: Path) -> None:
    """保证 identities.json 里有 admin 管理员（不动其他队员的码）。"""
    from app.core import identities as identities_mod

    records = identities_mod.load_identities()
    records[ADMIN_MEMBER["key"]] = dict(ADMIN_MEMBER, code=ADMIN_CODE)
    identities_mod.save_identities(records)


@pytest.fixture()
def auth_setup(runtime_root: Path) -> Path:
    """D-122：每个测试一份独立口令 + 清空令牌/限流状态，测试之间互不影响。"""
    from app.core import auth as auth_mod
    from app.core import ratelimit

    auth_mod.TOKENS.clear()
    ratelimit.LIMITER.reset()
    auth_mod.write_password_hash(TEST_PASSWORD, runtime_root / "data" / "auth.json")
    ensure_admin_identity(runtime_root)
    return runtime_root


@pytest.fixture()
def admin_headers(client) -> "dict[str, str]":
    """管理员请求头：用 ADMIN19725 登录（公共口令令牌仍是普通队员）。"""
    ensure_admin_identity(client.runtime_root)
    login = client.post("/api/auth/login", json={"password": ADMIN_CODE})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['token']}"}


@pytest.fixture()
def client(auth_setup: Path):
    """默认已登录的 TestClient：``Authorization`` 头已带好，测试不用每条请求重复登录。"""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        test_client.runtime_root = auth_setup  # type: ignore[attr-defined]
        login = test_client.post("/api/auth/login", json={"password": TEST_PASSWORD})
        assert login.status_code == 200, login.text
        test_client.headers.update({"Authorization": f"Bearer {login.json()['token']}"})
        yield test_client


@pytest.fixture()
def unauth_client(auth_setup: Path):
    """不带令牌的 TestClient（测 401 / 登录失败 / 限频）。"""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        test_client.runtime_root = auth_setup  # type: ignore[attr-defined]
        yield test_client


@pytest.fixture()
def api(client) -> "Api":
    return Api(client)


def db_rows(client) -> "sqlite3.Connection":
    db_file = client.runtime_root / "data" / "scouting.db"
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    return conn


def count(db: sqlite3.Connection, table: str) -> int:
    return int(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0])


def json_of(row: sqlite3.Row, key: str = "payload") -> dict[str, Any]:
    return json.loads(row[key]) if row[key] else {}


class Api:
    """把测试里最常敲的请求收进来；返回原始 Response，断言留给测试自己写。"""

    def __init__(self, client) -> None:
        self.client = client

    # ------------------------------------------------------------------ 管理员
    def admin_headers(self) -> dict[str, str]:
        """每次现登录取管理员令牌（admin 码固定 ADMIN19725）。"""
        ensure_admin_identity(self.client.runtime_root)
        resp = self.client.post("/api/auth/login", json={"password": ADMIN_CODE})
        assert resp.status_code == 200, resp.text
        return {"Authorization": f"Bearer {resp.json()['token']}"}

    # ------------------------------------------------------------------ CSV
    def teams_csv(self, text: str):
        return self.client.post(
            "/api/teams/import",
            files={"file": ("teams.csv", text.encode("utf-8-sig"), "text/csv")},
            headers=self.admin_headers(),
        )

    def import_teams(
        self,
        rows: Sequence[Sequence[str]],
        headers: Sequence[str] = ("team_key", "team_name"),
    ):
        lines = [",".join(headers)] + [",".join(row) for row in rows]
        return self.teams_csv("\n".join(lines))

    def import_matches(self, rows: Sequence[Sequence[str]]):
        headers = ("match_label", "match_no", "scheduled_at", "red_1", "red_2", "blue_1", "blue_2")
        lines = [",".join(headers)] + [",".join(row) for row in rows]
        return self.client.post(
            "/api/matches/import",
            files={"file": ("matches.csv", "\n".join(lines).encode("utf-8-sig"), "text/csv")},
            headers=self.admin_headers(),
        )

    # ------------------------------------------------------------------ 响应
    def submit(
        self,
        form_type: str,
        team_key: str,
        payload: dict[str, Any] | None = None,
        *,
        match_label: str | None = None,
        submitter: str = "小明",
        field_notes: dict[str, Any] | None = None,
        check: bool = True,
    ):
        body = {
            "form_type": form_type,
            "team_key": team_key,
            "submitter": submitter,
            "payload": payload or {},
        }
        if match_label is not None:
            body["match_label"] = match_label
        if field_notes is not None:
            body["field_notes"] = field_notes
        resp = self.client.post("/api/responses", json=body)
        if check:
            assert resp.status_code in (200, 201), resp.text
        return resp

    def on_field(
        self,
        team_key: str,
        match_label: str = "Q-1",
        payload: dict[str, Any] | None = None,
        **kwargs,
    ):
        return self.submit("on_field", team_key, payload, match_label=match_label, **kwargs)

    def off_field(self, team_key: str, payload: dict[str, Any] | None = None, **kwargs):
        return self.submit("off_field", team_key, payload, **kwargs)

    def seed_two_teams(self):
        return self.import_teams([("19725", "我方队"), ("20001", "对手甲"), ("20002", "对手乙")])
