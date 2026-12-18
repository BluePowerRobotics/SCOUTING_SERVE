"""契约 §14 / docs/30 / 决策 08：报告编辑器后端（配置、引擎、接口、历史）。

覆盖：
- GET /api/config/reports 登录可读、无 _comment、ETag/304；
- ReportStore：缺失文件用内置默认、存在非法报错、reload 失败保留旧快照、
  默认配置与旧硬编码口径等价（16 列 / 6 块）；
- 权限：未登录 401、普通队员/公共口令 403、editor/admin 可用、未知报告类型 400；
- sync：只换目标报告、保留 _comment/另一报告/未知顶层键、升 report_ver、原子写、
  同配置 changed:false、历史 snapshot+sync、备份落在数据根、不碰 forms.json/数据库 schema；
- 校验：非法草稿 400 REPORT_CONFIG_INVALID + 顶层 errors、零副作用（预览同样）；
  公式白名单/未知别名/未知函数/代码注入被拒；
- 预览：只读（配置/数据根/DB 均无变化）、preview:true、report_ver:null、warnings；
- 历史/恢复：新的在前、limit 1–100、坏行跳过、previous_available、
  无旧版 400 NO_PREVIOUS_VERSION、旧版非法 400 REPORT_CONFIG_INVALID、恢复往返；
- 引擎：旧字段保留 + metrics/metric_n、默认等价、多来源、公式、内置计算器、
  越界/旧评分换算、tactic.settings 上限（数字/null）与固定附加项不可配置；
- 并发 sync 串行（最后写入者胜出）、写盘失败回滚文件/历史/备份。
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

from conftest import ADMIN_CODE, ADMIN_MEMBER, CONFIG_DIR, TEST_PASSWORD, Api

# 只用于临时数据根下的测试身份；不含任何真实口令/登录码
EDITOR_CODE = "EDITOR2026"
MEMBER_CODE = "MEMBER2026"
EDITOR_MEMBER = {"key": "editor", "name": "表单编辑"}
MEMBER_MEMBER = {"key": "member_x", "name": "普通队员"}

OVERVIEW_COLUMN_IDS = [
    "team_key",
    "photo",
    "drivetrain",
    "auto_stability",
    "avg_teleop_cycles",
    "last60_flower",
    "avg_pollen_accuracy",
    "avg_nectar_accuracy",
    "avg_total_accuracy",
    "collision_score",
    "defense_score",
    "speed_score",
    "rp_estimate",
    "pick",
    "avg_near_accuracy",
    "avg_far_accuracy",
]
TACTIC_BLOCK_IDS = [
    "hot_zones",
    "flower",
    "collision",
    "defense_points",
    "teleop_paths",
    "auto_paths",
]


# ---------------------------------------------------------------------- fixtures
@pytest.fixture()
def report_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """独立数据根 + 独立 config 副本：绝不碰真实 data/ 与真实 config/。"""
    from app.core import auth as auth_mod
    from app.core import identities as identities_mod
    from app.core import ratelimit

    root = tmp_path / "runtime"
    cfg = tmp_path / "config"
    cfg.mkdir()
    for name in ("forms.json", "members.json", "reports.json"):
        source = CONFIG_DIR / name
        if source.exists():
            shutil.copy(source, cfg / name)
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


@contextmanager
def make_client(env: dict[str, Path]):
    """在 env 的临时根里启动应用，并以 editor 身份登录。"""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        test_client.report_env = env  # type: ignore[attr-defined]
        test_client.report_root = env["root"]  # type: ignore[attr-defined]
        test_client.runtime_root = env["root"]  # type: ignore[attr-defined]
        test_client.headers.update(login_headers(test_client, EDITOR_CODE))
        yield test_client


@pytest.fixture()
def report_client(report_env: dict[str, Path]):
    with make_client(report_env) as client:
        yield client


@pytest.fixture()
def report_api(report_client):
    return Api(report_client)


# ---------------------------------------------------------------------- helpers
def login_headers(client, code: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": code})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def reports_file(env: dict) -> Path:
    return env["config"] / "reports.json"


def read_reports(env: dict) -> dict:
    return json.loads(reports_file(env).read_text(encoding="utf-8"))


def write_reports(env: dict, doc: dict) -> None:
    reports_file(env).write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")


def get_config(client) -> dict:
    resp = client.get("/api/config/reports")
    assert resp.status_code == 200, resp.text
    return resp.json()


def preview(client, report_type: str, report: dict, **kwargs):
    body = {"report": report}
    body.update(kwargs.pop("json", None) or {})
    return client.post(f"/api/editor/reports/{report_type}/preview", json=body, **kwargs)


def sync_report(client, report_type: str, report: dict, **kwargs):
    body = {"report": report}
    body.update(kwargs.pop("json", None) or {})
    return client.post(f"/api/editor/reports/{report_type}/sync", json=body, **kwargs)


@contextmanager
def submit_as(client, code: str):
    """切换登录身份提交：服务端会把 submitter 写死为当前登录成员的名字。"""
    saved = client.headers.get("Authorization")
    client.headers["Authorization"] = login_headers(client, code)["Authorization"]
    try:
        yield
    finally:
        if saved is None:
            client.headers.pop("Authorization", None)
        else:
            client.headers["Authorization"] = saved


def add_identities(client, prefix: str, names: list[str]) -> list[str]:
    """给临时数据根追加队员身份，返回每个名字对应的登录码（最多 8 位）。"""
    from app.core import identities as identities_mod

    path = client.report_root / "data" / "identities.json"
    records = dict(identities_mod.load_identities(path))
    codes: list[str] = []
    for index, name in enumerate(names):
        code = f"{prefix.upper()}{index:04d}"[:8]
        records[f"{prefix}{index}"] = {"name": name, "code": code}
        codes.append(code)
    identities_mod.save_identities(records, path)
    return codes


def restore(client, report_type: str, **kwargs):
    return client.post(f"/api/editor/reports/{report_type}/restore", **kwargs)


def history(client, report_type: str, **params):
    return client.get(f"/api/editor/reports/{report_type}/history", params=params)


def history_path(root: Path, report_type: str = "overview") -> Path:
    return root / "data" / "report-history" / f"{report_type}.jsonl"


def read_history_records(root: Path, report_type: str = "overview") -> list[dict]:
    path = history_path(root, report_type)
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def backup_files(root: Path) -> list[Path]:
    directory = root / "data" / "report-history" / "backups"
    if not directory.exists():
        return []
    return sorted(directory.glob("*.json"))


def snapshot_tree(*directories: Path) -> dict[str, str]:
    """目录下所有文件的相对路径 → sha256（用于断言只读预览没有写任何东西）。"""
    digest: dict[str, str] = {}
    for directory in directories:
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                rel = f"{directory.name}/{path.relative_to(directory).as_posix()}"
                digest[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest


def db_state(root: Path) -> tuple[str, int]:
    db = sqlite3.connect(root / "data" / "scouting.db")
    try:
        row = db.execute("SELECT config_ver, schema_ver FROM app_config WHERE id = 1").fetchone()
    finally:
        db.close()
    assert row is not None
    return str(row[0]), int(row[1])


def row_of(payload: dict, team_key: str) -> dict:
    for row in payload["rows"]:
        if row["team_key"] == team_key:
            return row
    raise AssertionError(f"总览里没有 {team_key}")


def opponent_of(payload: dict, team_key: str) -> dict:
    for item in payload.get("opponents", []):
        if item["team_key"] == team_key:
            return item
    raise AssertionError(f"战术简报里没有对手 {team_key}")


def seed_sample(report_api: Api) -> None:
    """两支队伍 + 一场赛程 + 对手（20001）的一批真实答卷。"""
    assert report_api.seed_two_teams().status_code in (200, 201)
    resp = report_api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")])
    assert resp.status_code in (200, 201), resp.text
    common = {
        "pollen_zone_dots": [[0.1, 0.2], [0.3, 0.4]],
        "nectar_zone_dots": [[0.5, 0.6]],
        "teleop_paths": [[[0.0, 0.0], [0.1, 0.1]]],
        "defense_points": [[0.5, 0.6]],
        "can_shoot_large": True,
        "flower_owned": True,
        "collision_effect": ["tip_over"],
        "score_focus": "flower",
    }
    with submit_as(report_api.client, EDITOR_CODE):
        report_api.on_field(
            "20001",
            "Q-1",
            {
                **common,
                "teleop_score": 40,
                "auto_park": True,
                "auto_shot_attempts": 2,
                "auto_balls": 1,
                "teleop_cycles": 3,
                "defense_rating": 6,
                "speed_rating": 7,
                "interference_score": 2,
                "total_accuracy": 30,
                "pollen_accuracy": 20,
                "nectar_accuracy": 25,
                "near_accuracy": 10,
                "far_accuracy": 5,
                "last_minute_flowers": 1,
            },
            submitter="小明",
        )
    with submit_as(report_api.client, MEMBER_CODE):
            report_api.on_field(
                "20001",
                "Q-1",
                {
                    **common,
                    "teleop_score": 60,
                    "auto_park": False,
                    "auto_shot_attempts": 4,
                    "auto_balls": 2,
                    "teleop_cycles": 5,
                    "defense_rating": 8,
                    "speed_rating": 9,
                    "interference_score": 4,
                    "total_accuracy": 50,
                    "pollen_accuracy": 40,
                    "nectar_accuracy": 45,
                    "near_accuracy": 20,
                    "far_accuracy": 15,
                    "last_minute_flowers": 2,
                    "collision_effect": ["fine"],
                    "score_focus": "garden",
                    "pollen_zone_dots": [[0.7, 0.8]],
                    "nectar_zone_dots": [[0.9, 0.1]],
                    "teleop_paths": [[[0.2, 0.2], [0.3, 0.3]]],
                    "auto_paths": [[[0.4, 0.4], [0.5, 0.5]]],
                },
                submitter="小红",
            )


# ---------------------------------------------------------------------- 权限
def test_permissions_and_report_type_guard(report_client):
    client = report_client
    published = get_config(client)
    overview_draft = published["reports"]["overview"]
    tactic_draft = published["reports"]["tactic"]

    # 未登录 → 401（配置接口与编辑接口都要求登录）
    assert client.get("/api/config/reports", headers={"Authorization": ""}).status_code == 401
    for method, url, kwargs in (
        ("POST", "/api/editor/reports/overview/preview", {"json": {"report": overview_draft}}),
        ("POST", "/api/editor/reports/overview/sync", {"json": {"report": overview_draft}}),
        ("GET", "/api/editor/reports/overview/history", {}),
        ("POST", "/api/editor/reports/overview/restore", {"json": {}}),
        ("POST", "/api/editor/reports/tactic/preview", {"json": {"report": tactic_draft}}),
    ):
        resp = client.request(method, url, headers={"Authorization": ""}, **kwargs)
        assert resp.status_code == 401, (url, resp.text)

    # editor 可用（sync 同配置 → changed:false，无副作用）
    assert preview(client, "overview", overview_draft).status_code == 200
    same = sync_report(client, "overview", overview_draft)
    assert same.status_code == 200 and same.json()["changed"] is False
    assert history(client, "overview").status_code == 200

    # 普通队员 / 公共口令（无身份）→ 403 需要表单编辑权限
    for code in (MEMBER_CODE, TEST_PASSWORD):
        headers = login_headers(client, code)
        # 配置接口登录可读
        assert client.get("/api/config/reports", headers=headers).status_code == 200
        for method, url, kwargs in (
            ("POST", "/api/editor/reports/overview/preview", {"json": {"report": overview_draft}}),
            ("POST", "/api/editor/reports/overview/sync", {"json": {"report": overview_draft}}),
            ("GET", "/api/editor/reports/overview/history", {}),
            ("POST", "/api/editor/reports/overview/restore", {"json": {}}),
            ("POST", "/api/editor/reports/tactic/preview", {"json": {"report": tactic_draft}}),
            ("POST", "/api/editor/reports/tactic/sync", {"json": {"report": tactic_draft}}),
            ("GET", "/api/editor/reports/tactic/history", {}),
            ("POST", "/api/editor/reports/tactic/restore", {"json": {}}),
        ):
            resp = client.request(method, url, headers=headers, **kwargs)
            assert resp.status_code == 403, (code, url, resp.text)
            assert resp.json() == {"error": {"code": "FORBIDDEN", "message": "需要表单编辑权限"}}, (
                code,
                url,
                resp.text,
            )

    # admin 也可用
    admin = login_headers(client, ADMIN_CODE)
    assert preview(client, "overview", overview_draft, headers=admin).status_code == 200
    assert history(client, "tactic", headers=admin).status_code == 200

    # 只允许 overview / tactic
    for method, url, kwargs in (
        ("POST", "/api/editor/reports/team/preview", {"json": {"report": overview_draft}}),
        ("POST", "/api/editor/reports/team/sync", {"json": {"report": overview_draft}}),
        ("GET", "/api/editor/reports/team/history", {}),
        ("POST", "/api/editor/reports/team/restore", {"json": {}}),
    ):
        resp = client.request(method, url, **kwargs)
        assert resp.status_code == 400, (url, resp.text)
        assert resp.json() == {"error": {"code": "REPORT_TYPE_INVALID", "message": "未知报告类型"}}, (
            url,
            resp.text,
        )

    # 以上 403/400 都没有改配置
    assert get_config(client) == published


# ---------------------------------------------------------------------- 配置接口
def test_config_reports_endpoint_etag_and_shape(report_client):
    client = report_client
    resp = client.get("/api/config/reports")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 顶层只有 report_ver 与 reports（_comment 不下发）
    assert set(body) == {"report_ver", "reports"}
    assert set(body["reports"]) == {"overview", "tactic"}
    assert body["report_ver"] == read_reports(client.report_env)["report_ver"]
    assert [c["id"] for c in body["reports"]["overview"]["columns"]] == OVERVIEW_COLUMN_IDS
    assert [b["id"] for b in body["reports"]["tactic"]["blocks"]] == TACTIC_BLOCK_IDS
    # 默认上限 10/10/6
    assert body["reports"]["tactic"]["settings"] == {
        "conflicts_limit": 10,
        "summaries_limit": 10,
        "photos_limit": 6,
    }

    etag = resp.headers.get("etag")
    assert etag
    cached = client.get("/api/config/reports", headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""


# ---------------------------------------------------------------------- ReportStore
def test_store_command_defaults_and_invalid_file(report_env, monkeypatch):
    from app.core.report_defaults import default_reports_doc
    from app.core.report_store import ReportError, ReportStore

    # 仓库里的 reports.json 与内置默认逐项等价（16 列 / 6 块）
    store = ReportStore()
    assert store.using_default is False
    assert store.report("overview") == default_reports_doc()["reports"]["overview"]
    assert store.report("tactic") == default_reports_doc()["reports"]["tactic"]
    assert len(store.report("overview")["columns"]) == 16
    assert len(store.report("tactic")["blocks"]) == 6
    assert store.report_ver == "1.0.0"

    # 未知顶层键与 _comment 允许存在，并被 raw_doc 完整保留
    doc = read_reports(report_env)
    doc["_comment"] = "保留我"
    doc["future_field"] = {"keep": True}
    write_reports(report_env, doc)
    store = ReportStore()
    assert store.raw_doc()["_comment"] == "保留我"
    assert store.raw_doc()["future_field"] == {"keep": True}
    assert "future_field" not in store.public_doc()

    # 文件存在但非法 → ReportStore() 抛 ReportError（不静默回退）
    bad = copy.deepcopy(doc)
    bad["reports"]["overview"]["columns"] = [
        c for c in bad["reports"]["overview"]["columns"] if c["kind"] != "team_key"
    ]
    write_reports(report_env, bad)
    with pytest.raises(ReportError) as excinfo:
        ReportStore()
    assert excinfo.value.errors
    assert any("team_key" in str(message) for message in excinfo.value.errors)

    # reload 失败保留旧快照（旧配置继续生效）
    write_reports(report_env, doc)
    store = ReportStore()
    before_overview = store.report("overview")
    before_ver = store.report_ver
    before_reloads = store.reload_count
    write_reports(report_env, {**doc, "report_ver": ""})
    with pytest.raises(ReportError):
        store.reload()
    assert store.report("overview") == before_overview
    assert store.report_ver == before_ver
    assert store.reload_count == before_reloads

    # reload 成功 → 新快照
    new_doc = copy.deepcopy(doc)
    new_doc["report_ver"] = "1.0.7"
    write_reports(report_env, new_doc)
    store.reload()
    assert store.report_ver == "1.0.7"
    assert store.reload_count == before_reloads + 1

    # 文件缺失 → 内置默认（1.0.0），且 load 不写文件
    reports_file(report_env).unlink()
    fresh = ReportStore()
    assert fresh.using_default is True
    assert fresh.report_ver == "1.0.0"
    assert fresh.report("overview") == default_reports_doc()["reports"]["overview"]
    assert fresh.report("tactic") == default_reports_doc()["reports"]["tactic"]
    assert not reports_file(report_env).exists()


def test_store_invalid_file_fails_app_startup(report_env):
    from fastapi.testclient import TestClient

    from app.main import app

    (report_env["config"] / "reports.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(Exception) as excinfo:
        with TestClient(app):
            pass
    assert "reports.json" in str(excinfo.value) or "JSON" in str(excinfo.value)


# ---------------------------------------------------------------------- 默认等价
def test_default_config_equivalent_to_legacy_report_fields(report_client, report_api):
    """默认配置下旧字段全部保留，metrics/metric_n 与旧口径逐项相等。"""
    client = report_client
    seed_sample(report_api)

    resp = client.get("/api/report/overview")
    assert resp.status_code == 200, resp.text
    overview = resp.json()
    assert overview["report_ver"] == "1.0.0"
    assert [c["id"] for c in overview["column_specs"]] == OVERVIEW_COLUMN_IDS
    assert len(overview["columns"]) == 16
    row = row_of(overview, "20001")
    assert set(row["metrics"]) == set(OVERVIEW_COLUMN_IDS)
    assert set(row["metric_n"]) == set(OVERVIEW_COLUMN_IDS)
    # 旧字段仍在
    for old_key in (
        "team_key",
        "team_name",
        "category",
        "photo",
        "drivetrain",
        "auto_stability",
        "avg_teleop_cycles",
        "last60_flower",
        "avg_pollen_accuracy",
        "avg_nectar_accuracy",
        "avg_total_accuracy",
        "collision_score",
        "defense_score",
        "speed_score",
        "rp_estimate",
        "pick",
        "avg_near_accuracy",
        "avg_far_accuracy",
        "record_count",
        "avg_score",
        "can_shoot_large",
    ):
        assert old_key in row, old_key

    # metrics 与旧字段逐项相等；metric_n 与旧 <id>_n 逐项相等
    for cid in OVERVIEW_COLUMN_IDS:
        assert row["metrics"][cid] == row[cid], cid
        n_key = f"{cid}_n"
        if n_key in row:
            assert row["metric_n"][cid] == row[n_key], cid
        else:
            # 旧行没有 <id>_n 的列：first_non_empty（如 drivetrain）按契约 n=0/1，其余为 null
            assert row["metric_n"][cid] in (None, 0), cid
    # 具体值抽查
    assert row["metrics"]["team_key"] == "20001"
    assert row["metrics"]["avg_teleop_cycles"] == 4.0  # (3 + 5) / 2
    assert row["metric_n"]["avg_teleop_cycles"] == 2
    assert row["metrics"]["last60_flower"] is True  # 任一条 score_focus == flower 即 True
    assert row["metrics"]["auto_stability"] == row["auto_stability"]

    # ---- 战术简报：旧字段 + block_specs / blocks
    tactic = client.get("/api/report/tactic")
    assert tactic.status_code == 200, tactic.text
    tbody = tactic.json()
    assert tbody["report_ver"] == "1.0.0"
    assert [b["id"] for b in tbody["block_specs"]] == TACTIC_BLOCK_IDS
    opponent = opponent_of(tbody, "20001")
    assert opponent["is_ally"] is False
    assert set(opponent["blocks"]) == set(TACTIC_BLOCK_IDS)
    # 固定附加项仍在（photo/verdicts/summaries/conflicts/notes）
    for fixed_key in ("photo", "verdicts", "summaries", "conflicts", "notes", "drivetrain"):
        assert fixed_key in opponent, fixed_key
    assert opponent["flower_n"] == 2
    assert opponent["blocks"]["flower"]["value"] == opponent["flower_rate"]
    assert opponent["blocks"]["flower"]["n"] == opponent["flower_n"]
    assert opponent["blocks"]["collision"]["score"] == opponent["collision_score"]
    assert opponent["blocks"]["collision"]["n"] == 2
    assert opponent["blocks"]["defense_points"]["total"] == sum(
        len(item["points"]) for item in opponent["defense_points"]
    )
    # 热区默认块：小球 3 个不同点 + 大球 2 个不同点（merge_dedup 每来源一层，total 为各层点数之和）
    hot = opponent["blocks"]["hot_zones"]
    assert [layer["source_id"] for layer in hot["layers"]] == ["pollen", "nectar"]
    assert [len(layer["points"]) for layer in hot["layers"]] == [3, 2]
    assert hot["total"] == 5
    assert opponent["blocks"]["teleop_paths"]["total"] == 2
    # 对手的自动路径固定为空（D-142），块口径同样为空
    assert opponent["auto_paths"] == []
    assert opponent["blocks"]["auto_paths"]["total"] == 0


# ---------------------------------------------------------------------- 口径回归（F1/F2）
def test_regression_first_non_empty_uses_latest_row_only(report_client, report_api):
    """F1：first_non_empty 只看每个来源「最新一条答卷行」的原始值，不回退更早非空行。

    旧 ``_drivetrain`` 用 ``latest_field_value`` 只看每张表最新一行；最新行没填就换
    下一个来源，绝不回溯更早的 mecanum/swerve。默认 drivetrain 列必须与旧字段逐队相等。
    """
    client = report_client
    api = report_api
    assert api.seed_two_teams().status_code in (200, 201)
    assert api.import_matches(
        [
            ("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", ""),
            ("Q-2", "2", "2099-12-10 10:00", "19725", "", "20002", ""),
        ]
    ).status_code in (200, 201)
    codes = add_identities(client, "mate", [f"队员{index}" for index in range(9)])

    def submit(index: int, form: str, team_key: str, payload: dict, match_label: str | None = None):
        with submit_as(client, codes[index]):
            if form == "on_field":
                api.on_field(team_key, match_label, payload, submitter=f"队员{index}")
            else:
                api.off_field(team_key, payload, submitter=f"队员{index}")

    # 19725：场下档案有值（tank）→ 场下优先于场上（on_field 的 swerve 不覆盖）
    # 注意 off_field 是「档案语义」：同队只有一份档案，再次提交是编辑同一行。
    submit(0, "off_field", "19725", {"drivetrain": "tank"})
    submit(2, "on_field", "19725", {"drivetrain": "swerve"}, "Q-1")
    # 20001：没有场下档案；场上最新行（flower_owned）没填 drivetrain，更早行有 mecanum
    # → 旧口径 None，不能回溯到更早的 mecanum
    submit(0, "on_field", "20001", {"drivetrain": "mecanum"}, "Q-1")
    submit(3, "on_field", "20001", {"flower_owned": True}, "Q-1")
    # 20002：场下档案没填 drivetrain → 换场上最新行 x_drive（更早的 tank 不算）
    submit(0, "off_field", "20002", {"oral_note": "无底盘"})
    submit(2, "on_field", "20002", {"drivetrain": "tank"}, "Q-2")
    submit(3, "on_field", "20002", {"drivetrain": "x_drive"}, "Q-2")

    overview = client.get("/api/report/overview", params={"category": "all"}).json()
    row_ally = row_of(overview, "19725")
    row_none = row_of(overview, "20001")
    row_next = row_of(overview, "20002")
    assert row_ally["drivetrain"] == "tank" == row_ally["metrics"]["drivetrain"]
    assert row_ally["metric_n"]["drivetrain"] == 1
    assert row_none["drivetrain"] is None and row_none["metrics"]["drivetrain"] is None
    assert row_none["metric_n"]["drivetrain"] == 0
    assert row_next["drivetrain"] == "x_drive" == row_next["metrics"]["drivetrain"]
    assert row_next["metric_n"]["drivetrain"] == 1

    # 默认配置下全部旧字段与 metrics/metric_n 逐列一致
    for row in overview["rows"]:
        for cid in OVERVIEW_COLUMN_IDS:
            assert row["metrics"][cid] == row[cid], (row["team_key"], cid)
            n_key = f"{cid}_n"
            if n_key in row:
                assert row["metric_n"][cid] == row[n_key], (row["team_key"], cid)
            else:
                # 旧行没有 <id>_n 的列：first_non_empty（drivetrain）按契约 n=0/1，其余为 null/0
                allowed = (0, 1) if cid == "drivetrain" else (None, 0)
                assert row["metric_n"][cid] in allowed, (row["team_key"], cid)

    # 通用语义（非默认来源顺序，草稿预览）：on_field 在前 → 19725 取 on_field 最新行
    # swerve；20001 两个来源最新行都没填 → None（不回溯）；20002 取 on_field x_drive。
    draft = copy.deepcopy(get_config(client)["reports"]["overview"])
    draft["columns"].append(
        {
            "id": "drv_first",
            "label": "先场上后场下",
            "kind": "metric",
            "sources": [
                {"id": "on", "form": "on_field", "key": "drivetrain"},
                {"id": "off", "form": "off_field", "key": "drivetrain"},
            ],
            "processor": {"type": "first_non_empty"},
            "show_n": True,
        }
    )
    resp = preview(client, "overview", draft, json={"category": "all"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["preview"] is True
    assert row_of(body, "19725")["metrics"]["drv_first"] == "swerve"
    assert row_of(body, "20001")["metrics"]["drv_first"] is None
    assert row_of(body, "20002")["metrics"]["drv_first"] == "x_drive"
    assert row_of(body, "20002")["metric_n"]["drv_first"] == 1


def test_regression_rate_window_uses_latest_rows_before_non_empty_filter(
    report_client, report_api
):
    """F2：rate 的 window(mode=latest) 先取最近 count 条答卷「行」，再统计非空值。

    旧 ``_rate`` 先把最近 5 行截出来再统计 ``flower_owned``；窗口内没填的行仍占一行，
    不能先过滤非空再取 5 条（那会回退到更早行，把 flower_n 变大）。
    """
    client = report_client
    api = report_api
    assert api.seed_two_teams().status_code in (200, 201)
    assert api.import_matches(
        [("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")]
    ).status_code in (200, 201)
    codes = add_identities(client, "mate", [f"队员{index}" for index in range(6)])
    payloads = [
        {"drivetrain": "mecanum", "flower_owned": True},  # 第 1 条（窗口外，不得计入）
        {"flower_owned": True},
        {"flower_owned": False},
        {"teleop_score": 40},  # 最近 5 行内的空值：仍占一行，不能回退取第 1 条
        {"flower_owned": True},
        {"flower_owned": True},
    ]
    for index, payload in enumerate(payloads):
        with submit_as(client, codes[index]):
            api.on_field("20001", "Q-1", payload, submitter=f"队员{index}")

    tactic = client.get("/api/report/tactic").json()
    opponent = opponent_of(tactic, "20001")
    # 最近 5 行 = 第 2~6 条 → 非空 flower_owned = 4 条（True, False, True, True）
    assert opponent["flower_n"] == 4
    assert opponent["flower_rate"] == 0.75
    flower = opponent["blocks"]["flower"]
    assert flower["value"] == opponent["flower_rate"] == 0.75
    assert flower["n"] == opponent["flower_n"] == 4
    assert [item["label"] for item in flower["items"]] == ["队员1", "队员2", "队员4", "队员5"]
    assert [item["value"] for item in flower["items"]] == [True, False, True, True]
    # 默认 drivetrain：最新 off_field（无行）/ on_field 最新行都没填，不回溯更早 mecanum
    assert opponent["drivetrain"] is None

    # 同一批数据下默认 overview 新旧字段逐列一致
    overview = client.get("/api/report/overview", params={"category": "all"}).json()
    for row in overview["rows"]:
        for cid in OVERVIEW_COLUMN_IDS:
            assert row["metrics"][cid] == row[cid], (row["team_key"], cid)
            n_key = f"{cid}_n"
            if n_key in row:
                assert row["metric_n"][cid] == row[n_key], (row["team_key"], cid)
            else:
                # 旧行没有 <id>_n 的列：first_non_empty（drivetrain）按契约 n=0/1，其余为 null/0
                allowed = (0, 1) if cid == "drivetrain" else (None, 0)
                assert row["metric_n"][cid] in allowed, (row["team_key"], cid)

    # 通用 rate 语义（草稿预览）：无 window / count=null 为全量非空值；
    # count=3 先取最近 3 行（第 4~6 条，其中第 4 条没填）→ 非空 2 条；
    # 公式 rate(f) 仍按全量非空值口径（与无 window 的 rate 一致，不随 window 变化）。
    draft = copy.deepcopy(get_config(client)["reports"]["overview"])
    draft["columns"].extend(
        [
            {
                "id": "rate_all",
                "label": "全量做花率",
                "kind": "metric",
                "sources": [{"id": "f", "form": "on_field", "key": "flower_owned"}],
                "processor": {"type": "rate"},
            },
            {
                "id": "rate_latest3",
                "label": "最近3行做花率",
                "kind": "metric",
                "sources": [{"id": "f", "form": "on_field", "key": "flower_owned"}],
                "processor": {"type": "rate", "window": {"mode": "latest", "count": 3}},
            },
            {
                "id": "rate_latest_null",
                "label": "最近不限行做花率",
                "kind": "metric",
                "sources": [{"id": "f", "form": "on_field", "key": "flower_owned"}],
                "processor": {"type": "rate", "window": {"mode": "latest", "count": None}},
            },
            {
                "id": "rate_formula",
                "label": "公式做花率",
                "kind": "metric",
                "sources": [{"id": "f", "form": "on_field", "key": "flower_owned"}],
                "processor": {"type": "formula", "formula": "rate(f)"},
            },
        ]
    )
    resp = preview(client, "overview", draft, json={"category": "all"})
    assert resp.status_code == 200, resp.text
    row = row_of(resp.json(), "20001")
    # 全量非空 flower_owned = 5 条（True, True, False, True, True）→ 4/5
    assert row["metrics"]["rate_all"] == 0.8 and row["metric_n"]["rate_all"] == 5
    assert row["metrics"]["rate_latest_null"] == 0.8 and row["metric_n"]["rate_latest_null"] == 5
    # 最近 3 行 = 第 4~6 条 → 非空 2 条（均 True）
    assert row["metrics"]["rate_latest3"] == 1.0 and row["metric_n"]["rate_latest3"] == 2
    assert row["metrics"]["rate_formula"] == 0.8


# ---------------------------------------------------------------------- 预览只读
def test_preview_is_readonly_and_uses_draft(report_client, report_api):
    client = report_client
    seed_sample(report_api)
    env = client.report_env

    overview_draft = copy.deepcopy(get_config(client)["reports"]["overview"])
    label_index = next(
        i for i, c in enumerate(overview_draft["columns"]) if c["id"] == "avg_teleop_cycles"
    )
    overview_draft["columns"][label_index]["label"] = "预览-场均循环"
    overview_draft["columns"].append(
        {
            "id": "dots_total",
            "label": "点位合计",
            "kind": "metric",
            "sources": [
                {"id": "p", "form": "on_field", "key": "pollen_zone_dots"},
                {"id": "n", "form": "on_field", "key": "nectar_zone_dots"},
            ],
            "processor": {"type": "formula", "formula": "count(p) + count(n)"},
            "show_n": True,
        }
    )
    tactic_draft = copy.deepcopy(get_config(client)["reports"]["tactic"])
    tactic_draft["settings"]["summaries_limit"] = 1
    tactic_draft["blocks"].append(
        {
            "id": "avg_score_metric",
            "kind": "metric",
            "title": "均分",
            "sources": [{"id": "s", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "mean"},
        }
    )

    before = snapshot_tree(env["root"], env["config"])

    resp = preview(client, "overview", overview_draft, json={"report": overview_draft, "category": "all"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["preview"] is True
    assert body["report_ver"] is None
    assert body["warnings"] == []
    assert body["columns"][label_index] == "预览-场均循环"
    assert body["column_specs"][label_index]["label"] == "预览-场均循环"
    row = row_of(body, "20001")
    # 两次答卷各自有 1 个 pollen/nectar 样本 → count(p)=2, count(n)=2
    assert row["metrics"]["dots_total"] == 4
    assert row["metric_n"]["dots_total"] == 2
    assert "dots_total" not in row  # 新列只进 metrics，不凭空改旧行字段

    resp = preview(
        client, "tactic", tactic_draft, json={"report": tactic_draft, "match_label": "Q-1"}
    )
    assert resp.status_code == 200, resp.text
    tbody = resp.json()
    assert tbody["preview"] is True
    assert tbody["report_ver"] is None
    assert tbody["next_match"]["match_label"] == "Q-1"
    assert "avg_score_metric" in [b["id"] for b in tbody["block_specs"]]
    opponent = opponent_of(tbody, "20001")
    assert opponent["blocks"]["avg_score_metric"]["value"] == 50.0
    assert opponent["blocks"]["avg_score_metric"]["n"] == 2

    # 预览不写任何文件（不写 reports.json / 历史 / 备份 / 数据库）
    after = snapshot_tree(env["root"], env["config"])
    assert after == before
    assert not history_path(env["root"]).exists()
    assert backup_files(env["root"]) == []
    # 已发布配置未变
    assert get_config(client)["reports"]["overview"] == get_config(client)["reports"]["overview"]


def test_preview_unknown_source_key_only_warns(report_client):
    client = report_client
    draft = copy.deepcopy(get_config(client)["reports"]["overview"])
    draft["columns"].append(
        {
            "id": "ghost",
            "label": "不存在的字段",
            "kind": "metric",
            "sources": [{"id": "g", "form": "on_field", "key": "no_such_field"}],
            "processor": {"type": "mean"},
        }
    )
    resp = preview(client, "overview", draft)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["preview"] is True
    assert body["warnings"] == ["数据来源 key no_such_field 不在当前表单配置中，报告中将为空"]
    # 未知来源 key 只是 warning：同步也应成功并带 warnings
    synced = sync_report(client, "overview", draft)
    assert synced.status_code == 200, synced.text
    assert synced.json()["changed"] is True
    assert synced.json()["warnings"] == body["warnings"]


# ---------------------------------------------------------------------- 同步
def test_sync_overview_preserves_metadata_and_history(report_env):
    default_doc = read_reports(report_env)
    doc = copy.deepcopy(default_doc)
    doc["_comment"] = "用户注释，必须保留"
    doc["unknown_top"] = {"owner": "captain", "note": "请保留"}
    write_reports(report_env, doc)
    original_bytes = reports_file(report_env).read_bytes()
    forms_bytes = (report_env["config"] / "forms.json").read_bytes()

    with make_client(report_env) as client:
        env = client.report_env
        root = env["root"]
        before_tactic = copy.deepcopy(read_reports(env)["reports"]["tactic"])
        before_state = db_state(root)

        new_overview = copy.deepcopy(doc["reports"]["overview"])
        label_index = next(
            i for i, c in enumerate(new_overview["columns"]) if c["id"] == "avg_teleop_cycles"
        )
        new_overview["columns"][label_index]["label"] = "场均循环（改）"

        resp = sync_report(client, "overview", new_overview)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True
        assert body["changed"] is True
        assert body["report_type"] == "overview"
        assert body["report_ver"] == "1.0.1"
        assert body["item_count"] == 16
        assert body["added_ids"] == []
        assert body["removed_ids"] == []
        assert body["changed_ids"] == ["avg_teleop_cycles"]
        assert body["warnings"] == []
        assert isinstance(body["synced_at"], str) and body["synced_at"]
        assert isinstance(body["history_id"], str) and body["history_id"]

        # 磁盘文件：只换 overview + report_ver，其余原样
        stored = read_reports(env)
        assert stored["_comment"] == "用户注释，必须保留"
        assert stored["unknown_top"] == {"owner": "captain", "note": "请保留"}
        assert stored["report_ver"] == "1.0.1"
        assert stored["reports"]["overview"] == new_overview
        assert stored["reports"]["tactic"] == before_tactic
        # 原子写没有留下临时文件
        leftovers = [p.name for p in env["config"].iterdir() if p.name.endswith(".tmp")]
        assert leftovers == []

        # forms.json 与数据库 schema/config_ver 不受影响
        assert (env["config"] / "forms.json").read_bytes() == forms_bytes
        assert db_state(root) == before_state

        # 历史：snapshot（旧）→ sync（新），落在数据根
        records = read_history_records(root, "overview")
        assert [r["action"] for r in records] == ["snapshot", "sync"]
        snapshot, sync_record = records
        assert snapshot["report"] == doc["reports"]["overview"]
        assert snapshot["report_ver_before"] == "1.0.0"
        assert snapshot["report_ver_after"] == "1.0.0"
        assert snapshot["saved_by"] == "表单编辑"
        assert snapshot["report_type"] == "overview"
        assert snapshot["item_count"] == 16
        assert sync_record["id"] == body["history_id"]
        assert sync_record["report"] == new_overview
        assert sync_record["report_ver_before"] == "1.0.0"
        assert sync_record["report_ver_after"] == "1.0.1"
        assert sync_record["saved_by"] == "表单编辑"
        assert sync_record["saved_at"] == body["synced_at"]

        # 备份：旧 reports.json 原始字节
        backups = backup_files(root)
        assert len(backups) == 1
        assert backups[0].name.startswith("reports-overview-")
        assert backups[0].read_bytes() == original_bytes
        # 另一份报告没有历史/备份
        assert not history_path(root, "tactic").exists()

        # 读接口反映新配置
        config = get_config(client)
        assert config["report_ver"] == "1.0.1"
        assert config["reports"]["overview"]["columns"][label_index]["label"] == "场均循环（改）"
        report = client.get("/api/report/overview").json()
        assert report["report_ver"] == "1.0.1"
        assert report["columns"][label_index] == "场均循环（改）"


def test_sync_same_report_is_noop(report_client):
    client = report_client
    env = client.report_env
    before_bytes = reports_file(env).read_bytes()
    for report_type in ("overview", "tactic"):
        report = get_config(client)["reports"][report_type]
        resp = sync_report(client, report_type, report)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True
        assert body["changed"] is False
        assert body["report_type"] == report_type
        assert body["report_ver"] == "1.0.0"
        assert body["item_count"] == (16 if report_type == "overview" else 6)
        assert (body["added_ids"], body["removed_ids"], body["changed_ids"]) == ([], [], [])
        assert body["warnings"] == []
        assert body["history_id"] is None
        assert isinstance(body["synced_at"], str)
    assert reports_file(env).read_bytes() == before_bytes
    assert not history_path(env["root"]).exists()
    assert backup_files(env["root"]) == []


def test_sync_when_reports_file_missing_writes_with_default_snapshot(report_env):
    reports_file(report_env).unlink()
    with make_client(report_env) as client:
        env = client.report_env
        config = get_config(client)
        assert config["report_ver"] == "1.0.0"
        # 默认配置本身与内置默认一致 → 同配置同步不写文件
        noop = sync_report(client, "overview", config["reports"]["overview"])
        assert noop.status_code == 200 and noop.json()["changed"] is False
        assert not reports_file(env).exists()

        draft = copy.deepcopy(config["reports"]["overview"])
        draft["columns"].append(
            {
                "id": "avg_cycles_x",
                "label": "循环×2",
                "kind": "metric",
                "sources": [{"id": "c", "form": "on_field", "key": "teleop_cycles"}],
                "processor": {"type": "formula", "formula": "mean(c) * 2"},
            }
        )
        resp = sync_report(client, "overview", draft)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["changed"] is True
        assert body["added_ids"] == ["avg_cycles_x"]
        assert body["report_ver"] == "1.0.1"
        # 文件被创建，report_ver 升到 1.0.1，顶层无 _comment（原文件不存在）
        stored = read_reports(env)
        assert stored["report_ver"] == "1.0.1"
        assert stored["reports"]["overview"] == draft
        # 没有旧文件 → 不产生备份；历史仍有 snapshot + sync
        assert backup_files(env["root"]) == []
        records = read_history_records(env["root"], "overview")
        assert [r["action"] for r in records] == ["snapshot", "sync"]
        assert records[0]["report_ver_after"] == "1.0.0"
        assert records[0]["report"] == config["reports"]["overview"]


# ---------------------------------------------------------------------- 校验
def _overview_cases() -> dict[str, dict]:
    from app.core.report_defaults import default_overview_report

    def fresh() -> dict:
        return copy.deepcopy(default_overview_report())

    cases: dict[str, dict] = {}

    c = fresh()
    c["columns"].append(copy.deepcopy(c["columns"][3]))
    cases["duplicate-id"] = c

    c = fresh()
    c["columns"][0]["visible"] = False
    cases["hidden-team-key"] = c

    c = fresh()
    c["columns"] = [col for col in c["columns"] if col["kind"] != "team_key"]
    cases["missing-team-key"] = c

    c = fresh()
    c["columns"] = []
    cases["empty-columns"] = c

    c = fresh()
    c["columns"].append(
        {
            "id": "x",
            "label": "X",
            "kind": "metric",
            "sources": [{"id": "a", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "bogus"},
        }
    )
    cases["unknown-processor"] = c

    c = fresh()
    c["columns"].append(
        {
            "id": "x",
            "label": "X",
            "kind": "metric",
            "sources": [{"id": "a", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "formula", "formula": "mean(other)"},
        }
    )
    cases["formula-unknown-alias"] = c

    c = fresh()
    c["columns"].append(
        {
            "id": "x",
            "label": "X",
            "kind": "metric",
            "sources": [{"id": "a", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "formula", "formula": "__import__('os').system('echo hi')"},
        }
    )
    cases["formula-code-injection"] = c

    c = fresh()
    c["columns"].append(
        {
            "id": "x",
            "label": "X",
            "kind": "metric",
            "sources": [{"id": "a", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "formula", "formula": "mean(a"},
        }
    )
    cases["formula-syntax-error"] = c

    c = fresh()
    c["columns"].append(
        {
            "id": "x",
            "label": "X",
            "kind": "metric",
            "sources": [{"id": "a", "form": "form_bad", "key": "teleop_score"}],
            "processor": {"type": "mean"},
        }
    )
    cases["bad-source-form"] = c

    c = fresh()
    c["columns"].append(
        {
            "id": "x",
            "label": "X",
            "kind": "metric",
            "sources": [
                {"id": f"s{i}", "form": "on_field", "key": "teleop_score"} for i in range(21)
            ],
            "processor": {"type": "mean"},
        }
    )
    cases["too-many-sources"] = c

    c = fresh()
    c["columns"].append(
        {
            "id": "x",
            "label": "X",
            "kind": "metric",
            "sources": [{"id": "a", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "mean", "limit": -1},
        }
    )
    cases["negative-limit"] = c

    c = fresh()
    c["columns"][-1]["mystery"] = 1
    cases["unknown-column-field"] = c

    c = fresh()
    c["unexpected"] = True
    cases["unknown-report-field"] = c

    c = fresh()
    c["columns"].append(
        {
            "id": "x",
            "label": "X",
            "kind": "metric",
            "sources": [],
            "processor": {"type": "formula", "formula": "mean(a)"},
        }
    )
    cases["formula-no-sources"] = c

    return cases


def _tactic_cases() -> dict[str, dict]:
    from app.core.report_defaults import default_tactic_report

    def fresh() -> dict:
        return copy.deepcopy(default_tactic_report())

    cases: dict[str, dict] = {}

    # 固定附加块（总结/冲突/照片/裁决）不可作为可配置块加入
    c = fresh()
    c["blocks"].append(
        {
            "id": "summaries",
            "kind": "summaries",
            "title": "现场总结",
            "sources": [{"id": "s", "form": "on_field", "key": "summary"}],
            "processor": {"type": "all"},
        }
    )
    cases["fixed-block-not-configurable"] = c

    c = fresh()
    c["blocks"][0]["mystery"] = 1
    cases["unknown-block-field"] = c

    c = fresh()
    c["blocks"].append(
        {
            "id": "x",
            "kind": "rate",
            "title": "R",
            "sources": [
                {"id": "a", "form": "on_field", "key": "flower_owned"},
                {"id": "b", "form": "on_field", "key": "flower_owned"},
            ],
            "processor": {"type": "rate"},
        }
    )
    cases["rate-needs-one-source"] = c

    c = fresh()
    c["blocks"].append(
        {
            "id": "x",
            "kind": "tap_dots",
            "title": "T",
            "sources": [],
            "processor": {"type": "merge_dedup"},
        }
    )
    cases["tap-dots-needs-sources"] = c

    c = fresh()
    c["blocks"].append(
        {
            "id": "x",
            "kind": "metric",
            "title": "M",
            "allyOnly": True,
            "sources": [{"id": "a", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "mean"},
        }
    )
    cases["ally-only-not-on-metric"] = c

    c = fresh()
    c["blocks"].append(
        {
            "id": "x",
            "kind": "metric",
            "title": "M",
            "sources": [{"id": "a", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "builtin", "name": "auto_stability"},
        }
    )
    cases["builtin-missing-aliases"] = c

    c = fresh()
    c["blocks"].append(
        {
            "id": "x",
            "kind": "metric",
            "title": "M",
            "sources": [{"id": "a", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "builtin", "name": "no_such_builtin"},
        }
    )
    cases["unknown-builtin"] = c

    c = fresh()
    c["settings"] = {"summaries_limit": 2, "unknown_option": 1}
    cases["unknown-settings-key"] = c

    c = fresh()
    c["settings"] = {"summaries_limit": -1}
    cases["bad-settings-limit"] = c

    c = fresh()
    c["unexpected"] = 1
    cases["unknown-tactic-field"] = c

    return cases


@pytest.mark.parametrize(
    "report_type,case",
    [("overview", name) for name in _overview_cases()] + [("tactic", name) for name in _tactic_cases()],
)
def test_invalid_report_rejected_without_side_effects(report_client, report_type, case):
    client = report_client
    env = client.report_env
    report = (_overview_cases() if report_type == "overview" else _tactic_cases())[case]
    before_bytes = reports_file(env).read_bytes()
    before_config = get_config(client)
    root = env["root"]
    before_state = db_state(root)
    before_tree = snapshot_tree(root, env["config"])

    sync = sync_report(client, report_type, report)
    assert sync.status_code == 400, sync.text
    body = sync.json()
    assert body["error"]["code"] == "REPORT_CONFIG_INVALID", body
    assert body["error"]["message"] == "报告配置校验失败，未写入（当前配置保持不变）"
    assert isinstance(body["errors"], list) and body["errors"]
    assert all(isinstance(message, str) and message for message in body["errors"])

    # 预览同样拒绝（错误码一致，顶层 errors 仍是数组）
    preview_resp = preview(client, report_type, report)
    assert preview_resp.status_code == 400, preview_resp.text
    pbody = preview_resp.json()
    assert pbody["error"]["code"] == "REPORT_CONFIG_INVALID"
    assert isinstance(pbody["errors"], list) and pbody["errors"]

    # 零副作用
    assert reports_file(env).read_bytes() == before_bytes
    assert get_config(client) == before_config
    assert db_state(root) == before_state
    assert snapshot_tree(root, env["config"]) == before_tree
    assert not history_path(root, report_type).exists()
    assert backup_files(root) == []


def test_request_shape_errors(report_client):
    client = report_client
    # 缺少 report / 非对象 report
    for body in ({}, {"report": []}, {"report": "x"}):
        resp = client.post("/api/editor/reports/overview/preview", json=body)
        assert resp.status_code == 400, (body, resp.text)
        assert resp.json()["error"]["code"] == "REPORT_CONFIG_INVALID"
        assert resp.json()["errors"]
    # 非 JSON 对象的请求体（数组）
    resp = client.post("/api/editor/reports/overview/sync", json=["x"])
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "REPORT_CONFIG_INVALID"
    # restore 请求体不是对象
    resp = restore(client, "overview", json=["x"])
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    # history limit 越界 / 非整数
    for bad_limit in ("0", "101", "-1", "abc"):
        resp = history(client, "overview", limit=bad_limit)
        assert resp.status_code == 400, (bad_limit, resp.text)
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    # tactic preview 的 match_label 必须为字符串
    draft = get_config(client)["reports"]["tactic"]
    resp = client.post(
        "/api/editor/reports/tactic/preview", json={"report": draft, "match_label": 123}
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------- 公式单测
def test_formula_whitelist_validation():
    from app.core.report_formula import FormulaError, parse_formula, validate_formula

    # 合法表达式
    for formula in (
        "mean(a) + max(b) * 2",
        "count(a) / count_distinct(b)",
        "if(mean(a) >= 3, round(mean(a), 1), 0)",
        "coalesce(latest(a), 0) - abs(min(b))",
        "1 + 2 * 3 - 4 / 2",
    ):
        assert validate_formula(formula, ["a", "b"]) == [], formula

    # 非法表达式：未知函数 / 未知别名 / 代码注入 / 语法错误 / 属性访问 / 下标
    for formula in (
        "eval('1')",
        "__import__('os').system('echo hi')",
        "open('x')",
        "mean(c)",
        "(lambda: 1)()",
        "a + 1",
        "a[0]",
        "a.__class__",
        "mean(a, b)",
        "mean(1)",
        "mean(a",
        "round(x=1, n=2)",
        "mean(a) ** 2",
        "mean(a) % 2",
        "a := 1",
    ):
        errors = validate_formula(formula, ["a", "b"])
        assert errors, formula
        with pytest.raises(FormulaError):
            parse_formula(formula, ["a", "b"])

    # 长度上限
    assert validate_formula("1+" * 1001 + "1", ["a"]) != []


# ---------------------------------------------------------------------- 公式 / 多来源 / 内置
def test_custom_columns_formula_multi_source_and_builtin(report_client, report_api):
    client = report_client
    seed_sample(report_api)
    config = get_config(client)
    draft = copy.deepcopy(config["reports"]["overview"])
    draft["columns"].extend(
        [
            {
                "id": "formula_sum",
                "label": "均分+最大防守",
                "kind": "metric",
                "sources": [
                    {"id": "s", "form": "on_field", "key": "teleop_score"},
                    {"id": "r", "form": "on_field", "key": "teleop_cycles"},
                ],
                "processor": {"type": "formula", "formula": "mean(s) + max(r)"},
                "show_n": True,
            },
            {
                "id": "first_nonempty",
                "label": "先拿远投再拿总分",
                "kind": "metric",
                "sources": [
                    {"id": "f", "form": "on_field", "key": "far_accuracy"},
                    {"id": "t", "form": "on_field", "key": "total_accuracy"},
                ],
                "processor": {"type": "first_non_empty"},
            },
            {
                "id": "auto_stability_builtin",
                "label": "自动稳定（内置）",
                "kind": "metric",
                "sources": [
                    {"id": "park", "form": "on_field", "key": "auto_park"},
                    {"id": "balls", "form": "on_field", "key": "auto_balls"},
                    {"id": "attempts", "form": "on_field", "key": "auto_shot_attempts"},
                ],
                "processor": {"type": "builtin", "name": "auto_stability"},
            },
            {
                "id": "last60_builtin",
                "label": "末 60 秒开花（内置）",
                "kind": "metric",
                "sources": [{"id": "score_focus", "form": "on_field", "key": "score_focus"}],
                "processor": {"type": "builtin", "name": "last60_flower", "equals": "flower"},
            },
            {
                "id": "collision_builtin",
                "label": "耐撞（内置）",
                "kind": "metric",
                "sources": [
                    {"id": "collision_effect", "form": "on_field", "key": "collision_effect"}
                ],
                "processor": {"type": "builtin", "name": "collision_score"},
            },
            {
                "id": "unique_focus",
                "label": "不同的得分重点",
                "kind": "metric",
                "sources": [{"id": "f", "form": "on_field", "key": "score_focus"}],
                "processor": {"type": "unique_all"},
            },
        ]
    )
    resp = sync_report(client, "overview", draft)
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] is True
    assert resp.json()["added_ids"] == [
        "formula_sum",
        "first_nonempty",
        "auto_stability_builtin",
        "last60_builtin",
        "collision_builtin",
        "unique_focus",
    ]

    report = client.get("/api/report/overview").json()
    row = row_of(report, "20001")
    metrics = row["metrics"]
    # mean(teleop_score 40,60) + max(teleop_cycles 3,5) = 50 + 5
    assert metrics["formula_sum"] == 55.0
    assert row["metric_n"]["formula_sum"] == 2
    # 第一来源（far_accuracy）有样本 → 取最新一条 = 15
    assert metrics["first_nonempty"] == 15
    # 内置自动稳定与旧 auto_stability 同口径
    assert metrics["auto_stability_builtin"] == row["auto_stability"]
    # 任意一条 score_focus == flower → True（n=2，与旧 last60_flower 同口径）
    assert metrics["last60_builtin"] is True
    assert metrics["last60_builtin"] == row["last60_flower"]
    assert row["metric_n"]["last60_builtin"] == 2
    # 内置耐撞与旧 collision_score 同口径
    assert metrics["collision_builtin"] == row["collision_score"]
    assert row["metric_n"]["collision_builtin"] == 2
    assert metrics["unique_focus"] == ["flower", "garden"]
    assert row["metric_n"]["unique_focus"] == 2

    # 旧字段保持不变（新增列只影响 metrics）
    assert report["columns"][:16] == [c["label"] for c in config["reports"]["overview"]["columns"]]
    assert row["avg_teleop_cycles"] == 4.0  # 旧字段口径：teleop_cycles 均值 (3 + 5) / 2


def test_custom_tactic_blocks_multi_source_and_limits(report_client, report_api):
    client = report_client
    seed_sample(report_api)
    # 我方队号 = 19725（赛程红 19725 对蓝 20001）
    assert client.patch("/api/config/settings", json={"my_team_keys": ["19725"]}).status_code == 200
    config = get_config(client)
    draft = copy.deepcopy(config["reports"]["tactic"])
    draft["blocks"].extend(
        [
            {
                "id": "both_dots",
                "kind": "tap_dots",
                "title": "两色点位",
                "sources": [
                    {"id": "p", "form": "on_field", "key": "pollen_zone_dots", "label": "小球", "color": "#111111"},
                    {"id": "n", "form": "on_field", "key": "nectar_zone_dots", "label": "大球", "color": "#222222"},
                ],
                "processor": {"type": "merge_dedup", "limit": 2, "verdictOverride": False},
            },
            {
                "id": "avg_cycles",
                "kind": "metric",
                "title": "场均循环",
                "sources": [{"id": "c", "form": "on_field", "key": "teleop_cycles"}],
                "processor": {"type": "mean"},
                "format": "number",
                "show_n": True,
            },
            {
                "id": "paths_all",
                "kind": "paths",
                "title": "全部路径",
                "allyOnly": True,
                "sources": [
                    {"id": "t", "form": "on_field", "key": "teleop_paths"},
                    {"id": "a", "form": "on_field", "key": "auto_paths"},
                ],
                "processor": {"type": "dedup_all"},
            },
        ]
    )
    resp = sync_report(client, "tactic", draft)
    assert resp.status_code == 200, resp.text
    assert resp.json()["report_ver"] == "1.0.1"

    body = client.get("/api/report/tactic").json()
    assert body["report_ver"] == "1.0.1"
    assert [b["id"] for b in body["block_specs"]][-3:] == ["both_dots", "avg_cycles", "paths_all"]
    opponent = opponent_of(body, "20001")
    blocks = opponent["blocks"]

    # 多来源 tap_dots：分来源叠加（两色各自一层），limit 按层截断
    both = blocks["both_dots"]
    assert [layer["source_id"] for layer in both["layers"]] == ["p", "n"]
    assert both["layers"][0]["label"] == "小球" and both["layers"][0]["color"] == "#111111"
    # 第一层有 3 个不同点（[1,2],[3,4],[7,8]），limit=2 → 2 个；第二层 2 个点截到 2 个
    assert len(both["layers"][0]["points"]) == 2
    assert both["layers"][1]["points"] == [[0.5, 0.6], [0.9, 0.1]]
    assert both["total"] == 4

    # metric 块
    assert blocks["avg_cycles"]["value"] == 4.0
    assert blocks["avg_cycles"]["n"] == 2

    # paths allyOnly：对手 → 空
    assert blocks["paths_all"] == {"kind": "paths", "items": [], "total": 0}
    # 固定项旧字段仍在
    assert opponent["hot_zones"]["pollen"]

    # 另一场有同色盟友 20002（Q-2：红 19725 + 红 20002 对 蓝 20001）：盟队答卷带两条路径
    assert report_api.import_matches(
        [("Q-2", "2", "2099-12-10 10:00", "19725", "20002", "20001", "")]
    ).status_code in (200, 201)
    with submit_as(report_api.client, MEMBER_CODE):
        resp = report_api.on_field(
            "20002",
            "Q-2",
            {
                "teleop_paths": [[[0.6, 0.2], [0.7, 0.3]]],
                "auto_paths": [[[0.8, 0.8], [0.9, 0.9]]],
                "summary": "盟队路径",
            },
        )
        assert resp.status_code in (200, 201), resp.text
    ally_body = client.get("/api/report/tactic", params={"match_label": "Q-2"}).json()
    assert ally_body["next_match"]["match_label"] == "Q-2"
    assert ally_body["next_match"]["relation"]["20002"] == "ally"
    # 同盟队（allies，is_ally=True）：paths_all 拿到盟队 2 条路径（teleop + auto）
    ally = next(item for item in ally_body["allies"] if item["team_key"] == "20002")
    assert ally["is_ally"] is True
    ally_blocks = ally["blocks"]
    assert ally_blocks["paths_all"]["total"] == 2
    assert ally_blocks["paths_all"]["kind"] == "paths"
    # 旧 auto_paths 字段仍保留（仅 allies 有数据）
    assert ally["auto_paths"] == [{"points": [[0.8, 0.8], [0.9, 0.9]]}]


# ---------------------------------------------------------------------- 上限与固定项
def test_tactic_settings_limits_and_fixed_blocks(report_client, report_api):
    client = report_client
    env = client.report_env
    assert report_api.seed_two_teams().status_code in (200, 201)
    assert (
        report_api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "", "20001", "")]).status_code
        in (200, 201)
    )
    # 12 条不同的一句话总结（全部为固定附加块 summaries）；不同提交者，避免同人同场被覆盖
    codes = add_identities(report_api.client, "mate", [f"队员{index}" for index in range(12)])
    for index, code in enumerate(codes):
        with submit_as(report_api.client, code):
            report_api.on_field(
                "20001",
                "Q-1",
                {"teleop_score": 10 + index, "summary": f"现场一句话总结 {index}"},
                submitter=f"队员{index}",
            )

    default_body = client.get("/api/report/tactic").json()
    opponent = opponent_of(default_body, "20001")
    # 默认 summaries_limit=10：只给 10 条，总数如实报告 12
    assert len(opponent["summaries"]) == 10
    assert opponent["summaries_total"] == 12

    base = copy.deepcopy(get_config(client)["reports"]["tactic"])

    # 调小上限
    draft = copy.deepcopy(base)
    draft["settings"] = {"conflicts_limit": 10, "summaries_limit": 2, "photos_limit": 6}
    resp = sync_report(client, "tactic", draft)
    assert resp.status_code == 200, resp.text
    opponent = opponent_of(client.get("/api/report/tactic").json(), "20001")
    assert len(opponent["summaries"]) == 2
    assert opponent["summaries_total"] == 12

    # null = 不限
    draft = copy.deepcopy(base)
    draft["settings"] = {"conflicts_limit": None, "summaries_limit": None, "photos_limit": None}
    resp = sync_report(client, "tactic", draft)
    assert resp.status_code == 200, resp.text
    opponent = opponent_of(client.get("/api/report/tactic").json(), "20001")
    assert len(opponent["summaries"]) == 12
    assert opponent["summaries_total"] == 12

    # 省略 settings → 默认 10/10/6（不是不限）
    draft = {"blocks": copy.deepcopy(base["blocks"])}
    resp = sync_report(client, "tactic", draft)
    assert resp.status_code == 200, resp.text
    stored = get_config(client)["reports"]["tactic"]
    assert "settings" not in stored
    opponent = opponent_of(client.get("/api/report/tactic").json(), "20001")
    assert len(opponent["summaries"]) == 10

    # 固定附加项不可被 blocks 覆盖：历史/配置里没有任何 summaries/conflicts/photos 块
    assert not any(
        b["id"] in ("summaries", "conflicts", "photos", "verdicts")
        for b in get_config(client)["reports"]["tactic"]["blocks"]
    )
    # 固定项旧字段（照片数上限 6、裁决、总结、冲突）仍由 settings/固定逻辑控制
    assert opponent["summaries_total"] == 12
    assert "verdicts" in opponent and "photo" in opponent


def test_overview_column_limits_and_fixed_columns(report_client, report_api):
    client = report_client
    seed_sample(report_api)
    base = copy.deepcopy(get_config(client)["reports"]["overview"])

    # 列表型列：all 保留出现顺序，unique_all 去重（契约 §14.3）
    draft = copy.deepcopy(base)
    draft["columns"].append(
        {
            "id": "all_scores",
            "label": "全部得分",
            "kind": "metric",
            "sources": [{"id": "s", "form": "on_field", "key": "teleop_score"}],
            "processor": {"type": "all"},
        }
    )
    draft["columns"].append(
        {
            "id": "unique_focus",
            "label": "不同的得分重点",
            "kind": "metric",
            "sources": [{"id": "f", "form": "on_field", "key": "score_focus"}],
            "processor": {"type": "unique_all"},
        }
    )
    resp = sync_report(client, "overview", draft)
    assert resp.status_code == 200, resp.text
    row = row_of(client.get("/api/report/overview").json(), "20001")
    assert row["metrics"]["all_scores"] == [40, 60]
    assert row["metric_n"]["all_scores"] == 2
    assert row["metrics"]["unique_focus"] == ["flower", "garden"]
    assert row["metric_n"]["unique_focus"] == 2

    # team_key 列固定：不可删除、不可隐藏、不可换源
    cases = []
    c = copy.deepcopy(base)
    c["columns"][0]["sources"] = [{"id": "x", "form": "on_field", "key": "teleop_score"}]
    cases.append(c)
    c = copy.deepcopy(base)
    c["columns"][0]["processor"] = {"type": "mean"}
    cases.append(c)
    c = copy.deepcopy(base)
    c["columns"][0]["kind"] = "metric"
    cases.append(c)
    for bad in cases:
        resp = sync_report(client, "overview", bad)
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"]["code"] == "REPORT_CONFIG_INVALID"

    # 不存在的 team_key 列 / 隐藏 team_key 已被参数化覆盖；固定列 label 仍可改
    draft = copy.deepcopy(base)
    draft["columns"][0]["label"] = "队号（显示名）"
    assert sync_report(client, "overview", draft).status_code == 200
    body = client.get("/api/report/overview").json()
    assert body["columns"][0] == "队号（显示名）"
    assert row_of(body, "20001")["metrics"]["team_key"] == "20001"


# ---------------------------------------------------------------------- 历史 / 恢复
def test_history_and_restore_roundtrip(report_client):
    client = report_client
    env = client.report_env
    root = env["root"]

    # 没有历史 → 400 NO_PREVIOUS_VERSION
    resp = restore(client, "overview", json={})
    assert resp.status_code == 400, resp.text
    assert resp.json() == {
        "error": {"code": "NO_PREVIOUS_VERSION", "message": "没有可恢复的上一版"}
    }

    base = copy.deepcopy(get_config(client)["reports"]["overview"])
    changed = copy.deepcopy(base)
    changed["columns"][3]["label"] = "改过的列"
    sync_resp = sync_report(client, "overview", changed)
    assert sync_resp.status_code == 200, sync_resp.text
    sync_body = sync_resp.json()
    assert sync_body["report_ver"] == "1.0.1"

    # 历史：新在前，只有摘要字段、不含 report 正文
    hist = history(client, "overview")
    assert hist.status_code == 200, hist.text
    hbody = hist.json()
    assert hbody["report_type"] == "overview"
    assert hbody["current_report_ver"] == "1.0.1"
    assert hbody["previous_available"] is True
    items = hbody["items"]
    assert [item["action"] for item in items] == ["sync", "snapshot"]
    for item in items:
        assert set(item) == {
            "id",
            "saved_at",
            "saved_by",
            "action",
            "report_ver_before",
            "report_ver_after",
            "item_count",
        }
        assert "report" not in item
        assert item["saved_by"] == "表单编辑"
        assert item["item_count"] == 16
    assert items[0]["id"] == sync_body["history_id"]
    assert items[0]["report_ver_before"] == "1.0.0"
    assert items[0]["report_ver_after"] == "1.0.1"
    assert items[1]["report_ver_before"] == "1.0.0"
    assert items[1]["report_ver_after"] == "1.0.0"

    # limit 生效，新的在前
    limited = history(client, "overview", limit=1).json()
    assert [item["action"] for item in limited["items"]] == ["sync"]

    # 恢复：请求体里的 id 被忽略，恢复最近与当前不同的版本（snapshot 的 base）
    resp = restore(client, "overview", json={"id": "bogus-id"})
    assert resp.status_code == 200, resp.text
    rbody = resp.json()
    assert rbody["ok"] is True
    assert rbody["changed"] is True
    assert rbody["report_type"] == "overview"
    assert rbody["report_ver"] == "1.0.2"
    assert rbody["history_id"] != sync_body["history_id"]
    assert rbody["restored_from"] == {
        "id": items[1]["id"],
        "saved_at": items[1]["saved_at"],
        "report_ver_after": items[1]["report_ver_after"],
    }
    assert rbody["item_count"] == 16
    assert rbody["warnings"] == []
    assert get_config(client)["reports"]["overview"] == base
    assert get_config(client)["report_ver"] == "1.0.2"

    # 历史：加了 restore 记录
    records = read_history_records(root, "overview")
    assert [r["action"] for r in records] == ["snapshot", "sync", "restore"]
    assert records[2]["id"] == rbody["history_id"]
    assert records[2]["report"] == base
    assert records[2]["report_ver_before"] == "1.0.1"
    assert records[2]["report_ver_after"] == "1.0.2"
    # 两次写盘 → 两份旧文件备份
    assert len(backup_files(root)) == 2

    # 再次恢复（空请求体）：当前是 base，最近不同的是 sync 的 changed
    resp = restore(client, "overview")
    assert resp.status_code == 200, resp.text
    assert resp.json()["report_ver"] == "1.0.3"
    assert get_config(client)["reports"]["overview"] == changed
    # 另一份报告完全没被动过
    assert read_reports(env)["reports"]["tactic"] == read_reports(client.report_env)["reports"]["tactic"]
    assert not history_path(root, "tactic").exists()


def test_history_corrupt_lines_and_restore_keeps_config_on_invalid_previous(report_client):
    client = report_client
    env = client.report_env
    root = env["root"]
    base = copy.deepcopy(get_config(client)["reports"]["overview"])

    # 直接构造历史文件：坏行 + 一条与当前不同但非法的旧版
    path = history_path(root, "overview")
    path.parent.mkdir(parents=True, exist_ok=True)
    good_line = json.dumps(
        {
            "id": "old-1",
            "saved_at": "2026-12-18T10:00:00+08:00",
            "saved_by": "表单编辑",
            "action": "sync",
            "report_type": "overview",
            "report_ver_before": "1.0.0",
            "report_ver_after": "1.0.0",
            "report": {"columns": []},  # 非法：没有列
            "item_count": 0,
        },
        ensure_ascii=False,
    )
    path.write_text(
        "not a json line\n" + json.dumps({"id": "no-report", "action": "sync"}) + "\n" + good_line + "\n",
        encoding="utf-8",
    )
    before = reports_file(env).read_bytes()
    resp = restore(client, "overview", json={})
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body["error"]["code"] == "REPORT_CONFIG_INVALID"
    assert body["errors"]
    assert reports_file(env).read_bytes() == before
    assert get_config(client)["reports"]["overview"] == base
    # 可读的坏行被跳过，不崩
    hist = history(client, "overview")
    assert hist.status_code == 200, hist.text
    assert [item["id"] for item in hist.json()["items"]] == ["old-1"]
    assert hist.json()["previous_available"] is True
    # 没有历史文件时 previous_available=False
    path.unlink()
    empty = history(client, "overview")
    assert empty.status_code == 200
    assert empty.json()["previous_available"] is False
    assert empty.json()["items"] == []


# ---------------------------------------------------------------------- 并发 / 回滚
def test_concurrent_sync_serialized_last_writer_wins(report_client):
    client = report_client
    env = client.report_env
    root = env["root"]
    base = copy.deepcopy(get_config(client)["reports"]["overview"])

    def make_draft(index: int) -> dict:
        draft = copy.deepcopy(base)
        draft["columns"].append(
            {
                "id": f"extra_{index}",
                "label": f"附加列 {index}",
                "kind": "metric",
                "sources": [{"id": "s", "form": "on_field", "key": "teleop_score"}],
                "processor": {"type": "mean"},
            }
        )
        return draft

    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda i: sync_report(client, "overview", make_draft(i)), range(3)))
    for resp in responses:
        assert resp.status_code == 200, resp.text
        assert resp.json()["changed"] is True

    # 版本号递增 3 次，历史 1 snapshot + 3 sync，备份 3 份
    stored = read_reports(env)
    assert stored["report_ver"] == "1.0.3"
    records = read_history_records(root, "overview")
    assert [r["action"] for r in records] == ["snapshot", "sync", "sync", "sync"]
    assert len(backup_files(root)) == 3
    versions = [r["report_ver_after"] for r in records[1:]]
    assert sorted(versions) == ["1.0.1", "1.0.2", "1.0.3"]
    # 最后写入者胜出：最终配置只含一个成功写入的附加列，且 final report_ver 对应最后一条记录
    extra_ids = [
        c["id"] for c in stored["reports"]["overview"]["columns"] if c["id"].startswith("extra_")
    ]
    assert len(extra_ids) == 1
    assert extra_ids[0] in {"extra_0", "extra_1", "extra_2"}
    assert records[-1]["report"] == stored["reports"]["overview"]
    assert records[-1]["report_ver_after"] == "1.0.3"


def test_write_failure_rolls_back_config_history_and_backup(report_client, monkeypatch):
    from app.core import reports_editor

    client = report_client
    env = client.report_env
    root = env["root"]
    before_bytes = reports_file(env).read_bytes()
    base = copy.deepcopy(get_config(client)["reports"]["overview"])
    draft = copy.deepcopy(base)
    draft["columns"][3]["label"] = "不会落盘的改动"

    real_atomic_write = reports_editor._atomic_write

    def boom(path, data):
        raise OSError("disk full (simulated)")

    monkeypatch.setattr(reports_editor, "_atomic_write", boom)
    resp = sync_report(client, "overview", draft)
    assert resp.status_code == 500, resp.text
    body = resp.json()
    assert body["error"]["code"] == "CONFIG_WRITE_FAILED"
    # 磁盘文件、内存快照、历史、备份全部回到发布前
    assert reports_file(env).read_bytes() == before_bytes
    assert get_config(client)["reports"]["overview"] == base
    assert get_config(client)["report_ver"] == "1.0.0"
    assert not history_path(root, "overview").exists()
    assert backup_files(root) == []

    # 恢复真实写盘后可以正常发布
    monkeypatch.setattr(reports_editor, "_atomic_write", real_atomic_write)
    ok = sync_report(client, "overview", draft)
    assert ok.status_code == 200, ok.text
    assert ok.json()["report_ver"] == "1.0.1"
    assert get_config(client)["reports"]["overview"] == draft
    records = read_history_records(root, "overview")
    assert [r["action"] for r in records] == ["snapshot", "sync"]
    assert len(backup_files(root)) == 1
