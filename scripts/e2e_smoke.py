#!/usr/bin/env python
"""e2e_smoke.py —— SCOUTING_SERVE 端到端联调自证（t3）。

目标（用户原话）：「把表单题目类型测试完成，把数据流跑通。」
本脚本用一条链路证明：**前端能建的 payload，后端全收；后端收的，报告页统计得出。**

覆盖：
  1. 起一个 uvicorn 子进程（默认端口 8010，避开开发用的 8000），等 /api/health 通；
  2. 数据全部落在**临时数据根**（环境变量 SCOUTING_DATA_ROOT），绝不碰正式 data/ uploads/；
  3. direct 表单 10 题全填（8 种题型），逐字段回读比对；
  4. on_field 两队故意留空一半字段，断言空字段没有变成 0 / false / ""；
  5. off_field 同队两次 PATCH，断言是「编辑同一份档案」且 edit_log 有 2 条；
  6. 10×10 PNG 上传，断言缩略图真的落盘、/uploads 拿得回；
  7. 3 位队号被拒（4xx）、999 越界被收下但 flagged=1；
  8. /api/report/overview 的均值/率字段手算核对（null 不进分母）；
  9. CSV 导出：BOM、行数、多行文本往返；
 10. POST /api/admin/backup：快照 scouting.db 真能打开并 count(*)；
 11. 收尾：正式库零写入、上传文件只在临时根内。

用法：
    python scripts/e2e_smoke.py                # 默认 8010
    python scripts/e2e_smoke.py --port 8010 --keep

纪律：
  - 只读/只写本脚本自己的临时目录；不改 backend/、frontend/、docs/；
  - 纯标准库（urllib / sqlite3 / zlib / struct / subprocess），不加依赖；
  - 发现 bug 只记录断言失败并打印「期望 / 实际 / 线索（文件:行）」，不自动修。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import uuid
import zlib
from pathlib import Path
from typing import Any, Iterable, Sequence

# --------------------------------------------------------------------------- 路径
REPO_ROOT = Path(__file__).resolve().parents[1]          # scripts/.. = 仓库根
BACKEND_DIR = REPO_ROOT / "backend"
CONFIG_DIR = BACKEND_DIR / "config"
REAL_DB = REPO_ROOT / "data" / "scouting.db"
REAL_UPLOADS = REPO_ROOT / "uploads"

SUBMITTER_PREFIX = "E2E-"        # 用来证明「正式库没有本脚本写入」

# 队伍（全部走临时库，不依赖正式库里的任何队伍）
DIRECT_TEAM = "10001"
PROBE_TEAM = "10002"
ON_A_TEAM = "20001"
ON_B_TEAM = "20002"
ON_OOR_TEAM = "20003"
OFF_TEAM = "30001"

EXPECTED_TYPES = {
    "single_choice",
    "multi_choice",
    "number",
    "boolean",
    "text",
    "image",
    "path_list",
    "tap_dots",
}

# --------------------------------------------------------------------------- 固定数据
MY_TEAM = "19725"                      # 我方队号：唯一来源是 schema.py:144-146 的建库默认值
OPPONENT_TEAMS = ("21001", "21002", "21003")
# Q-77 排阵：红1=19725(我方) 红2=21001 蓝1=21002 蓝2=21003。
# FTC 2v2 同色为同盟 → 真对手只有蓝方两队，21001 是同盟（D-027 修正）。
EXPECTED_OPPONENTS = ("21002", "21003")
EXPECTED_ALLIES = ("21001",)

DIRECT_SCALARS: dict[str, Any] = {
    "t_single_choice": "opt_a",
    "t_multi_choice": ["opt_a", "opt_c"],
    "t_number": 123,
    "t_number_small": 42,
    "t_boolean": True,
    "t_text": "E2E 直测短文本：蓝色联盟",
    "t_text_long": "长文本测试：第一行\n第二行，带「引号」与逗号。",
}

# 契约（docs/04 §3 示例）与前端 lib/fields.ts 的真实形状
DIRECT_PATHS_CONTRACT = [{"points": [[0.10, 0.20], [0.30, 0.40], [0.50, 0.60]]}]
DIRECT_PATHS_LEGACY = [[[0.10, 0.20], [0.30, 0.40], [0.50, 0.60]]]
DIRECT_TAP_CONTRACT = {"points": [[0.20, 0.20], [0.80, 0.80]]}
DIRECT_TAP_LEGACY = [[0.20, 0.20], [0.80, 0.80]]

ON_FIELD_POINTS = [[0.15, 0.25], [0.35, 0.45], [0.55, 0.65]]
ON_FIELD_PATHS_CONTRACT = [{"points": ON_FIELD_POINTS}]
ON_FIELD_PATHS_LEGACY = [ON_FIELD_POINTS]

ON_FIELD_B = {
    "auto_balls": 20,
    "teleop_score": 50,
    "can_shoot_large": False,
    "defense_rating": 2,
    "ball_jam": True,
}
ON_FIELD_B2 = {"summary": "第二场只记了一句话，数值都没来得及记。"}
ON_FIELD_OOR = {"teleop_score": 999, "auto_balls": 999}

OFF_FIRST = {"launcher_type": "flywheel", "drivetrain": "mecanum", "auto_capable": True}
OFF_PATCH_1 = {"launcher_detail": "双飞轮 3:1，射程约 3m"}
OFF_PATCH_2 = {"vision_capable": True}

TEAM_CSV = """team_number,team_name,city,organization
10001,E2E直测队,测试市,联调
10002,E2E探针队,测试市,联调
20001,蜂巢A队,测试市,联调
20002,蜂巢B队,测试市,联调
20003,越界队,测试市,联调
30001,档案队,测试市,联调
19725,我方本队,测试市,联调
21001,对手甲队,测试市,联调
21002,对手乙队,测试市,联调
21003,对手丙队,测试市,联调
"""

# 赛程：Q-77 含我方 19725（red_1）+ 三个对手；Q-99 故意写一个没导入的队号 99999
MATCH_CSV = """match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2
Q-77,7,2026-12-10 14:00,19725,21001,21002,21003
Q-99,99,2026-12-10 15:00,99999,10001,,
"""

TEAM_ROWS = 10


def on_field_a(paths_value: Any) -> dict[str, Any]:
    """on_field 20001：22 题里只填 8 个，故意留空 14 个。"""
    return {
        "auto_path_id": "left_hive",
        "auto_balls": 10,
        "teleop_score": 100,
        "can_shoot_large": True,
        "defense_rating": 4,
        "shoot_modes": ["ball_pollen"],
        "fault_observed": False,
        "paths": paths_value,
    }


# --------------------------------------------------------------------------- 10×10 PNG（纯标准库）
def make_png(width: int = 10, height: int = 10, rgb: tuple[int, int, int] = (30, 144, 255)) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


# --------------------------------------------------------------------------- 极简 HTTP 客户端
class Resp:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except Exception:
            return None

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def header(self, name: str) -> str | None:
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return None


def multipart(files: Sequence[tuple[str, str, bytes, str]], fields: dict[str, str] | None = None):
    boundary = "----scoutingE2E" + uuid.uuid4().hex
    parts: list[bytes] = []
    for key, value in (fields or {}).items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode("utf-8")
        )
    for field, filename, data, ctype in files:
        parts.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
                f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n'
            ).encode("utf-8")
        )
        parts.append(data)
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")

    def call(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        files: Sequence[tuple[str, str, bytes, str]] | None = None,
        fields: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> Resp:
        data: bytes | None = None
        headers: dict[str, str] = {}
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        elif files is not None:
            data, ctype = multipart(files, fields)
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return Resp(resp.status, dict(resp.headers), resp.read())
        except urllib.error.HTTPError as exc:
            return Resp(exc.code, dict(exc.headers), exc.read())

    # 常用封装 ---------------------------------------------------------------
    def get_json(self, path: str) -> tuple[Resp, Any]:
        resp = self.call("GET", path)
        return resp, resp.json()

    def post_json(self, path: str, body: Any, expect: tuple[int, ...] = (200, 201)) -> tuple[Resp, Any]:
        resp = self.call("POST", path, json_body=body)
        return resp, resp.json()

    def patch_json(self, path: str, body: Any) -> tuple[Resp, Any]:
        resp = self.call("PATCH", path, json_body=body)
        return resp, resp.json()


# --------------------------------------------------------------------------- 检查清单
def show(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except TypeError:
        return repr(value)


def describe(resp: Resp | None, limit: int = 260) -> str:
    if resp is None:
        return "（无响应）"
    text = resp.text.strip().replace("\n", " ")
    return f"HTTP {resp.status} {text[:limit]}"


class Checklist:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.ids: list[str] = []

    def check(
        self,
        cid: str,
        title: str,
        ok: bool,
        expected: Any = "",
        actual: Any = "",
        hint: str = "",
        note: str = "",
    ) -> bool:
        ok = bool(ok)
        if cid in self.ids:
            cid = f"{cid}*"
        self.ids.append(cid)
        self.items.append({"id": cid, "title": title, "ok": ok})
        print(f"[{'PASS' if ok else 'FAIL'}] {cid} {title}")
        if note:
            print(f"        · {note}")
        if not ok:
            print(f"        期望: {show(expected)}")
            print(f"        实际: {show(actual)}")
            if hint:
                print(f"        线索: {hint}")
        return ok

    def note(self, text: str) -> None:
        print(f"        · {text}")

    def section(self, title: str) -> None:
        print(f"\n--- {title} ---")

    @property
    def total(self) -> int:
        return len(self.items)

    @property
    def passed(self) -> int:
        return sum(1 for item in self.items if item["ok"])

    @property
    def failures(self) -> list[dict[str, Any]]:
        return [item for item in self.items if not item["ok"]]


# --------------------------------------------------------------------------- 语义还原工具
def is_point(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and not isinstance(value[0], (list, tuple, dict))
    )


def extract_paths(value: Any) -> list[list[list[float]]] | None:
    """把库里/接口返回的 path_list 还原成 [[[x,y],...],...]（容忍三种历史形状）。"""
    if not isinstance(value, list):
        return None
    try:
        if value and isinstance(value[0], dict):
            out = []
            for item in value:
                points = item.get("points") if isinstance(item, dict) else None
                if not isinstance(points, list):
                    return None
                out.append([[float(p[0]), float(p[1])] for p in points])
            return out
        if value and all(is_point(p) for p in value):
            return [[[float(p[0]), float(p[1])] for p in value]]
        out = []
        for item in value:
            if not isinstance(item, (list, tuple)):
                return None
            out.append([[float(p[0]), float(p[1])] for p in item])
        return out
    except (TypeError, ValueError, IndexError):
        return None


def extract_tap(value: Any) -> list[list[float]] | None:
    if isinstance(value, dict):
        value = value.get("points")
    if not isinstance(value, list):
        return None
    try:
        return [[float(p[0]), float(p[1])] for p in value]
    except (TypeError, ValueError, IndexError):
        return None


# --------------------------------------------------------------------------- DB（只读临时库）
def db_scalar(path: Path, sql: str, params: Sequence[Any] = ()) -> Any:
    conn = sqlite3.connect(str(path), timeout=10)
    try:
        row = conn.execute(sql, params).fetchone()
        return None if row is None else row[0]
    finally:
        conn.close()


def db_rows(path: Path, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(str(path), timeout=10)
    try:
        return [tuple(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def real_db_snapshot() -> dict[str, Any]:
    info: dict[str, Any] = {"exists": REAL_DB.exists(), "count": None, "size": None}
    if REAL_DB.exists():
        try:
            conn = sqlite3.connect(f"file:{REAL_DB.as_posix()}?mode=ro", uri=True, timeout=5)
            try:
                info["count"] = int(conn.execute("SELECT count(*) FROM raw_response").fetchone()[0])
                info["size"] = REAL_DB.stat().st_size
            finally:
                conn.close()
        except sqlite3.Error as exc:  # 正式库被占用/未建表都不影响本脚本
            info["error"] = f"{exc.__class__.__name__}: {exc}"
    return info


# --------------------------------------------------------------------------- 服务进程
def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def tail(path: Path, lines: int = 40) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "（无日志）"
    return "\n".join(text.splitlines()[-lines:])


def start_server(port: int, data_root: Path, log_file: Path):
    env = os.environ.copy()
    env["SCOUTING_DATA_ROOT"] = str(data_root)      # ★ 关键：正式 data/ 不参与
    env["SCOUTING_CONFIG_DIR"] = str(CONFIG_DIR)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [
        sys.executable, "-m", "uvicorn", "app.main:app",
        "--app-dir", str(BACKEND_DIR),
        "--host", "127.0.0.1",
        "--port", str(port),
        "--log-level", "info",
    ]
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    log_handle = open(log_file, "wb")
    proc = subprocess.Popen(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        **kwargs,
    )
    return proc, log_handle, cmd


def wait_health(api: Api, proc: subprocess.Popen, log_file: Path, timeout: float) -> Resp:
    deadline = time.time() + timeout
    last = "（尚无响应）"
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"后端进程启动即退出（exit code {proc.returncode}）\n"
                f"--- uvicorn 日志尾部 ---\n{tail(log_file)}"
            )
        try:
            resp = api.call("GET", "/api/health", timeout=3)
            if resp.status == 200:
                return resp
            last = describe(resp)
        except Exception as exc:  # 端口还没起来
            last = f"{exc.__class__.__name__}: {exc}"
        time.sleep(0.25)
    raise RuntimeError(
        f"等待 /api/health 超时（{timeout:.0f}s，最后状态：{last}）\n"
        f"--- uvicorn 日志尾部 ---\n{tail(log_file)}"
    )


def stop_server(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


# --------------------------------------------------------------------------- 取回读行
def find_response(api: Api, team_key: str, form_type: str, response_id: int) -> tuple[dict[str, Any] | None, Resp]:
    resp = api.call(
        "GET",
        f"/api/responses?mode=all_records&form_type={form_type}&team_key={team_key}&limit=500",
    )
    body = resp.json() or {}
    for item in body.get("items") or []:
        if int(item.get("id") or 0) == int(response_id):
            return item, resp
    return None, resp


def create_response(api: Api, body: dict[str, Any]) -> tuple[Resp, Any]:
    return api.post_json("/api/responses", body)


# =========================================================================== 分段检查
def section_startup(api: Api, ck: Checklist, state: dict[str, Any], health: Resp, data_root: Path) -> None:
    ck.section("1/10 启动与隔离（临时数据根 = 正式库安全）")

    body = health.json() or {}
    ck.check(
        "T01",
        "uvicorn 子进程在 8010 起好，/api/health 返回 200",
        health.status == 200 and body.get("status") == "ok" and body.get("db") == "ok",
        "HTTP 200 {status:'ok', db:'ok'}",
        describe(health),
    )
    ck.check(
        "T02",
        "health 关键字段齐全（schema_ver / config_ver / season / game / env）",
        isinstance(body.get("schema_ver"), int)
        and body.get("config_ver") == "0.1.1"
        and bool(body.get("season"))
        and bool(body.get("game"))
        and "env" in body,
        "schema_ver>=1 & config_ver=='0.1.1' & season/game/env 非空",
        {k: body.get(k) for k in ("schema_ver", "config_ver", "season", "game", "env")},
    )
    ck.check(
        "T03",
        "SQLite 三件能力可用（json1 / WAL / VACUUM INTO）",
        all(bool(body.get(key)) for key in ("json1", "wal", "vacuum_into")),
        "{json1:true, wal:true, vacuum_into:true}",
        {k: body.get(k) for k in ("json1", "wal", "vacuum_into", "sqlite_version")},
    )

    tmp_db = data_root / "data" / "scouting.db"
    under_repo = str(data_root.resolve()).lower().startswith(str(REPO_ROOT.resolve()).lower())
    ck.check(
        "T04",
        "临时数据根在仓库外，且后端真的把库建在那里（正式 data/ 不参与）",
        (not under_repo) and tmp_db.exists() and tmp_db.resolve() != REAL_DB.resolve(),
        "data_root 在仓库外 & <data_root>/data/scouting.db 存在",
        f"under_repo={under_repo} tmp_db_exists={tmp_db.exists()} tmp_db={tmp_db}",
    )

    dirs = ["data", "uploads", "backups", "logs"]
    missing = [name for name in dirs if not (data_root / name).is_dir()]
    ck.check(
        "T05",
        "运行时四目录（data/uploads/backups/logs）都建在临时根下",
        not missing,
        "四个目录都存在",
        f"缺失={missing}",
    )

    home = api.call("GET", "/")
    html = home.text
    ck.check(
        "T06",
        "后端托管前端产物：GET / 返回 index.html（手机打开就是表单页）",
        home.status == 200
        and "text/html" in (home.header("content-type") or "")
        and 'id="root"' in html
        and "/assets/" in html,
        "HTTP 200 text/html & 含 id=\"root\" 与 /assets/",
        describe(home, 200),
    )


def section_config(api: Api, ck: Checklist, state: dict[str, Any]) -> None:
    ck.section("2/10 配置（8 种题型的字段真相源）")
    resp, body = api.get_json("/api/config/forms")
    body = body or {}
    forms = body.get("forms") or {}
    ck.check(
        "T07",
        "GET /api/config/forms 返回 3 张表单 + config_ver",
        resp.status == 200 and sorted(forms) == ["direct", "off_field", "on_field"] and body.get("config_ver") == "0.1.1",
        "HTTP 200 forms={on_field,off_field,direct} config_ver='0.1.1'",
        f"HTTP {resp.status} forms={sorted(forms)} config_ver={body.get('config_ver')!r}",
    )

    counts = {name: len(forms.get(name, {}).get("fields") or []) for name in forms}
    ck.check(
        "T08",
        "三张表单字段数 22 / 12 / 10（on_field / off_field / direct）",
        counts.get("on_field") == 22 and counts.get("off_field") == 12 and counts.get("direct") == 10,
        {"on_field": 22, "off_field": 12, "direct": 10},
        counts,
    )

    types = {field["type"] for field in forms.get("direct", {}).get("fields") or []}
    ck.check(
        "T09",
        "direct 表单正好覆盖 8 种题型（single/multi/number/boolean/text/image/path_list/tap_dots）",
        types == EXPECTED_TYPES,
        sorted(EXPECTED_TYPES),
        sorted(types),
    )
    state["forms"] = forms


def section_teams(api: Api, ck: Checklist, state: dict[str, Any], tmp_db: Path) -> None:
    ck.section("3/10 队伍 + 赛程导入（顺序依赖、重复导入幂等、我方队号反推）")

    def import_teams(label: str) -> tuple[Resp, dict[str, Any]]:
        resp = api.call(
            "POST",
            "/api/teams/import",
            files=[("file", "teams.csv", TEAM_CSV.encode("utf-8"), "text/csv")],
        )
        return resp, resp.json() or {}

    def import_matches() -> tuple[Resp, dict[str, Any]]:
        resp = api.call(
            "POST",
            "/api/matches/import",
            files=[("file", "matches.csv", MATCH_CSV.encode("utf-8"), "text/csv")],
        )
        return resp, resp.json() or {}

    resp, body = import_teams("first")
    ck.check(
        "T10",
        f"POST /api/teams/import 导入 {TEAM_ROWS} 支队伍、无 skipped 行、total_rows 对得上",
        resp.status == 200
        and body.get("imported") == TEAM_ROWS
        and (body.get("skipped") or []) == []
        and body.get("total_rows") == TEAM_ROWS,
        {"imported": TEAM_ROWS, "skipped": [], "total_rows": TEAM_ROWS},
        describe(resp),
    )

    resp2, body2 = api.get_json("/api/teams")
    items = (body2 or {}).get("items") or []
    keys = {str(item.get("team_key")) for item in items}
    ck.check(
        "T11",
        f"GET /api/teams 列出全部 {TEAM_ROWS} 支队伍（含我方 19725 与三个对手）",
        resp2.status == 200
        and {DIRECT_TEAM, PROBE_TEAM, ON_A_TEAM, ON_B_TEAM, ON_OOR_TEAM, OFF_TEAM, MY_TEAM, *OPPONENT_TEAMS}
        <= keys
        and len(keys) == TEAM_ROWS,
        f"{TEAM_ROWS} 个队号都在列表里",
        f"HTTP {resp2.status} keys={sorted(keys)}",
    )

    # --- 重复导入幂等（队伍） ---------------------------------------------
    resp3, body3 = import_teams("second")
    ck.check(
        "T56",
        "同一份队伍 CSV 再导一次 → imported=0 / updated=10（幂等，不会重复插入）",
        resp3.status == 200
        and body3.get("imported") == 0
        and body3.get("updated") == TEAM_ROWS
        and body3.get("total_rows") == TEAM_ROWS,
        {"imported": 0, "updated": TEAM_ROWS, "total_rows": TEAM_ROWS},
        describe(resp3),
    )

    # --- 赛程导入：顺序依赖（队伍库里没有的队号会被置空 + warning） ----------
    resp4, body4 = import_matches()
    warnings4 = body4.get("warnings") or []
    ck.check(
        "T57",
        "POST /api/matches/import 导 2 场；Q-99 的 99999 不在队伍库 → 置空并给 warning",
        resp4.status == 200
        and body4.get("imported") == 2
        and body4.get("total_rows") == 2
        and any("99999" in str(w) for w in warnings4)
        and any("不在队伍库" in str(w) for w in warnings4),
        "HTTP 200 imported=2 total_rows=2 warnings 含「99999 不在队伍库，已置空」",
        describe(resp4),
        note="这是 D-076/外键保护的正确行为：先导队伍、再导赛程；不是 bug",
    )

    resp5, body5 = import_matches()
    ck.check(
        "T58",
        "赛程再导一次 → imported=0 / updated=2（幂等，按 match_label 覆盖）",
        resp5.status == 200 and body5.get("imported") == 0 and body5.get("updated") == 2,
        {"imported": 0, "updated": 2},
        describe(resp5),
    )

    q99_rows = db_rows(tmp_db, "SELECT red_1, red_2, blue_1, blue_2 FROM event_match WHERE match_label = 'Q-99'")
    q99 = q99_rows[0] if q99_rows else None
    ck.check(
        "T59",
        "库里 Q-99 的 red_1 确实是 NULL（缺队伍时置空，而不是 500 / 挂假队号）",
        q99 is not None and q99[0] is None and q99[1] == "10001",
        {"red_1": None, "red_2": "10001"},
        q99,
        hint="backend/app/api/matches.py:90-96 只把不存在的队号置空并 append warning；FK 在 schema.py:51-54",
    )

    # --- 我方队号：只能从建库默认值来（缺 HTTP 写入口） ---------------------
    resp6, body6 = api.get_json("/api/matches?upcoming=1")
    upcoming = (body6 or {}).get("upcoming") or {}
    opponents = [str(item.get("team_key")) for item in upcoming.get("opponents") or []]
    ck.check(
        "T60",
        "GET /api/matches?upcoming=1 → 下一场是 Q-77，对手 = 蓝方两队（21002/21003），"
        "红 2 的 21001 与我方同色属同盟（反推 my_team_keys=[\"19725\"]）",
        resp6.status == 200
        and upcoming.get("match_label") == "Q-77"
        and opponents == list(EXPECTED_OPPONENTS),
        {"match_label": "Q-77", "opponents": list(EXPECTED_OPPONENTS)},
        {"status": resp6.status, "match_label": upcoming.get("match_label"), "opponents": opponents,
         "upcoming_note": (body6 or {}).get("upcoming_note")},
        note="FTC 是 2v2：同色（红红/蓝蓝）是同盟，只有异色才是对手（D-027 修正）",
    )

    raw_keys = db_scalar(tmp_db, "SELECT my_team_keys FROM app_config WHERE id = 1")
    ck.check(
        "T61",
        "临时库里 app_config.my_team_keys = [\"19725\"]（建库默认值即生效，没有 HTTP 写入口）",
        raw_keys == '["19725"]',
        '["19725"]',
        raw_keys,
        note="结论：我方队号目前只能靠建库默认值（backend/app/db/schema.py:144-146 INSERT OR IGNORE）"
             "或直接改库；缺一个 HTTP 写入口（如 PATCH /api/config/settings），已记为待补项",
    )

    # --- 队号驱动的下游：战术板 -------------------------------------------
    resp7, body7 = api.get_json("/api/report/tactic")
    tactic = body7 or {}
    tactic_next = tactic.get("next_match") or {}
    tactic_opp = [str(item.get("team_key")) for item in tactic.get("opponents") or []]
    tactic_ally = [str(item.get("team_key")) for item in tactic.get("allies") or []]
    tactic_rel = (tactic_next.get("relation") or {})
    ck.check(
        "T62",
        "GET /api/report/tactic（战术板）→ 下一场 Q-77 + 蓝方两对手 + 红方一同盟，relation 逐队正确",
        resp7.status == 200
        and tactic_next.get("match_label") == "Q-77"
        and tactic_opp == list(EXPECTED_OPPONENTS)
        and tactic_ally == ["21001"]
        and tactic_rel.get("19725") == "self"
        and tactic_rel.get("21001") == "ally"
        and all(tactic_rel.get(key) == "opponent" for key in EXPECTED_OPPONENTS),
        {"match_label": "Q-77", "opponents": list(EXPECTED_OPPONENTS), "allies": ["21001"],
         "relation": {"19725": "self", "21001": "ally", "21002": "opponent", "21003": "opponent"}},
        {"status": resp7.status, "match_label": tactic_next.get("match_label"), "opponents": tactic_opp,
         "allies": tactic_ally, "relation": tactic_rel, "note": tactic.get("note")},
        note="注意：契约/口头常说的 /api/report/next-match 实际路径叫 /api/report/tactic",
    )

    # --- 我方队号的读写入口（t6 已补，这里钉住它的行为）---------------------
    resp8 = api.call("GET", "/api/config/settings")
    resp9 = api.call("PATCH", "/api/config/settings", json_body={"my_team_keys": ["19725"]})
    resp10 = api.call("POST", "/api/config/settings", json_body={"my_team_keys": ["19725"]})
    body8 = resp8.json() or {}
    ck.check(
        "T63",
        "我方队号有 HTTP 读写入口：GET 200 带 my_team_keys，PATCH 200，POST 仍 404（只开放读写）",
        resp8.status == 200
        and isinstance(body8.get("my_team_keys"), list)
        and resp9.status == 200
        and resp10.status == 404,
        "GET 200 + my_team_keys 数组 & PATCH 200 & POST 404",
        f"GET {describe(resp8, 160)} | PATCH {describe(resp9, 120)} | POST {describe(resp10, 80)}",
    )

    # 非法队号必须被拒（现场手滑打错队号不能静默生效）
    resp11 = api.call("PATCH", "/api/config/settings", json_body={"my_team_keys": ["abc"]})
    ck.check(
        "T64",
        "改队号时非法队号被拒（400 TEAM_KEY_INVALID）",
        resp11.status == 400 and "TEAM_KEY_INVALID" in json.dumps(resp11.json() or {}, ensure_ascii=False),
        "400 且错误码 TEAM_KEY_INVALID",
        describe(resp11, 160),
    )


def section_direct(api: Api, ck: Checklist, state: dict[str, Any], data_root: Path) -> None:
    ck.section("4/10 direct 全题型（10 题、8 种题型，逐字段回读）")

    # --- 4.1 形状探针：契约/前端形状 vs 后端旧形状 ---------------------------
    shapes: dict[str, str] = {}
    probes = [
        ("T12", "t_paths", DIRECT_PATHS_CONTRACT, "path_list 契约形状 [{\"points\":[[x,y],...]}] 被后端接受"),
        ("T13", "t_tap_dots", DIRECT_TAP_CONTRACT, "tap_dots 契约形状 {\"points\":[[x,y],...]} 被后端接受"),
    ]
    probe_fail: dict[str, str] = {}
    for cid, key, contract_value, title in probes:
        resp, _ = create_response(
            api,
            {"form_type": "direct", "team_key": PROBE_TEAM, "submitter": SUBMITTER_PREFIX + "形状探针", "payload": {key: contract_value}},
        )
        ok = resp.status == 201
        shapes[key] = "contract" if ok else "legacy"
        if not ok:
            probe_fail[key] = describe(resp)
        hint = {
            "t_paths": "backend/app/core/validation.py:180-188 _validate_path_list 只接受 [[x,y],...]；"
                       "前端 frontend/src/lib/fields.ts:105-109 与 docs/04 发的是 [{\"points\":[...]}]",
            "t_tap_dots": "backend/app/core/validation.py:219-220 _validate_tap_dots 只接受点数组；"
                          "前端 frontend/src/lib/fields.ts:110-114 与 docs/04 发的是 {\"points\":[...]}",
        }[key]
        ck.check(cid, title, ok, "HTTP 201", describe(resp), hint=hint)
    if probe_fail:
        ck.note(f"形状降级：{ {k: shapes[k] for k in shapes} } —— 用后端旧形状继续验证后面的数据流，"
                f"但上面两项 FAIL 已说明前端真发的 payload 会被 400 拒收")

    direct_payload = dict(DIRECT_SCALARS)
    direct_payload["t_paths"] = DIRECT_PATHS_CONTRACT if shapes["t_paths"] == "contract" else DIRECT_PATHS_LEGACY
    direct_payload["t_tap_dots"] = DIRECT_TAP_CONTRACT if shapes["t_tap_dots"] == "contract" else DIRECT_TAP_LEGACY
    state["direct_payload"] = direct_payload

    # --- 4.2 全填提交 -------------------------------------------------------
    resp, body = create_response(
        api,
        {"form_type": "direct", "team_key": DIRECT_TEAM, "submitter": SUBMITTER_PREFIX + "李同学", "payload": direct_payload},
    )
    body = body or {}
    direct_id = body.get("id")
    state["direct_id"] = direct_id
    ck.check(
        "T14",
        "direct 9 个字段一次提交 → 201、mode=new、saved=true",
        resp.status == 201 and body.get("mode") == "new" and body.get("saved") is True and isinstance(direct_id, int),
        "HTTP 201 {mode:'new', saved:true, id:int}",
        describe(resp),
    )

    if direct_id is None:
        ck.check("T15", "direct 回读（缺 id，跳过）", False, "id", body)
        return

    item, read_resp = find_response(api, DIRECT_TEAM, "direct", direct_id)
    payload = (item or {}).get("payload") or {}

    ck.check(
        "T15",
        "回读：9 个提交字段一个不少、一个不多（图片两阶段，暂不含 t_image）",
        item is not None and set(payload) == set(direct_payload),
        sorted(direct_payload),
        f"HTTP {read_resp.status} keys={sorted(payload)}",
    )

    bad_scalars = {key: (direct_payload[key], payload.get(key)) for key in DIRECT_SCALARS if payload.get(key) != DIRECT_SCALARS[key]}
    ck.check(
        "T16",
        "回读：7 个标量/文本字段值一一相等（含 0 与 false 之外的类型保持）",
        item is not None and not bad_scalars,
        DIRECT_SCALARS,
        bad_scalars or payload,
        note="multi_choice 去重保序；number 保持 int；negtive/空串本就不该出现",
    )

    expected_paths = extract_paths(direct_payload["t_paths"])
    actual_paths = extract_paths(payload.get("t_paths"))
    ck.check(
        "T17",
        "回读：path_list 路径点数与坐标一致（3 个点）",
        actual_paths == expected_paths,
        expected_paths,
        actual_paths,
    )

    expected_tap = extract_tap(direct_payload["t_tap_dots"])
    actual_tap = extract_tap(payload.get("t_tap_dots"))
    ck.check(
        "T18",
        "回读：tap_dots 打点点数与坐标一致（2 个点）",
        actual_tap == expected_tap,
        expected_tap,
        actual_tap,
    )

    # --- 4.3 图片两阶段 -----------------------------------------------------
    png = make_png()
    up_resp = api.call(
        "POST",
        f"/api/responses/{direct_id}/images",
        files=[("files", "e2e_dot.png", png, "image/png")],
    )
    up_body = up_resp.json() or {}
    uploaded = up_body.get("uploaded") or []
    first = uploaded[0] if uploaded else {}
    ck.check(
        "T19",
        "POST /responses/{id}/images 返回 thumb_rel_path（去 EXIF + 缩略图）",
        up_resp.status in (200, 201) and bool(first.get("thumb_rel_path")) and int(up_body.get("total") or 0) >= 1,
        "HTTP 200/201 uploaded[0].thumb_rel_path 非空",
        describe(up_resp),
    )

    thumb_rel = first.get("thumb_rel_path") or ""
    thumb_disk = data_root / thumb_rel if thumb_rel else None
    thumb_get = api.call("GET", first.get("thumb_url") or f"/{thumb_rel}") if thumb_rel else None
    ck.check(
        "T20",
        "缩略图真的落盘（<临时根>/uploads/…/*_thumb.jpg）且 /uploads 能取回 image/jpeg",
        bool(thumb_disk and thumb_disk.exists() and thumb_disk.stat().st_size > 0)
        and thumb_get is not None
        and thumb_get.status == 200
        and "image/jpeg" in (thumb_get.header("content-type") or "")
        and len(thumb_get.body) > 0,
        "缩略图文件存在 & GET 返回 200 image/jpeg",
        f"thumb={thumb_rel} exists={bool(thumb_disk and thumb_disk.exists())} "
        f"get={describe(thumb_get, 120) if thumb_get else '（未请求）'}",
    )

    item2, _ = find_response(api, DIRECT_TEAM, "direct", direct_id)
    payload2 = (item2 or {}).get("payload") or {}
    ck.check(
        "T21",
        "上传后 payload.t_image=[rel_path] 且 pending_media=0（图片与答卷关联）",
        payload2.get("t_image") == [first.get("rel_path")]
        and (item2 or {}).get("pending_media") is False
        and (item2 or {}).get("is_superseded") is False,
        {"t_image": [first.get("rel_path")], "pending_media": False},
        {"t_image": payload2.get("t_image"), "pending_media": (item2 or {}).get("pending_media")},
    )

    # --- 4.4 8 种题型端到端覆盖 --------------------------------------------
    direct_fields = state["forms"]["direct"]["fields"]
    by_type: dict[str, list[str]] = {}
    for field in direct_fields:
        by_type.setdefault(field["type"], []).append(field["key"])
    uncovered = [ftype for ftype, keys in by_type.items() if not any(key in payload2 for key in keys)]
    ck.check(
        "T22",
        "8 种题型在库里都有实际值（单/多选、数字×2、布尔、文本×2、图片、路径、打点）",
        not uncovered and len(payload2) == 10,
        "每种题型至少一个字段有值 & 共 10 个 key",
        f"未覆盖={uncovered} 入库 key 数={len(payload2)} keys={sorted(payload2)}",
    )
    state["direct_upload"] = first


def section_on_field(api: Api, ck: Checklist, state: dict[str, Any], tmp_db: Path) -> None:
    ck.section("5/10 on_field 半空提交（未观察 ≠ 0；越界只标黄不丢数据）")
    shapes = state.get("shapes") or {}
    paths_value = ON_FIELD_PATHS_CONTRACT if shapes.get("t_paths") == "contract" else ON_FIELD_PATHS_LEGACY
    expected_a = on_field_a(paths_value)

    resp, body = create_response(
        api,
        {
            "form_type": "on_field",
            "team_key": ON_A_TEAM,
            "match_label": "Q1",
            "submitter": SUBMITTER_PREFIX + "甲",
            "payload": expected_a,
        },
    )
    body = body or {}
    on_a_id = body.get("id")
    ck.check(
        "T23",
        "20001 / Q1 提交 8/22 题（其余故意留空）→ 201",
        resp.status == 201 and isinstance(on_a_id, int),
        "HTTP 201",
        describe(resp),
    )

    item, read_resp = find_response(api, ON_A_TEAM, "on_field", on_a_id) if on_a_id else (None, None)
    payload = (item or {}).get("payload") or {}
    scalar_expected = {k: v for k, v in expected_a.items() if k != "paths"}
    scalars_ok = all(payload.get(k) == v for k, v in scalar_expected.items())
    absent_keys = [
        field["key"]
        for field in state["forms"]["on_field"]["fields"]
        if field["key"] not in expected_a and payload.get(field["key"]) is not None
    ]
    ck.check(
        "T24",
        "回读：只有提交的那 8 个 key（空字段没有变成 0 / false / \"\"），路径语义一致",
        item is not None
        and scalars_ok
        and set(payload) == set(expected_a)
        and extract_paths(payload.get("paths")) == extract_paths(expected_a["paths"]),
        {"scalars": scalar_expected, "paths_points": ON_FIELD_POINTS, "keys": sorted(expected_a)},
        {"keys": sorted(payload), "payload": payload, "absent_but_present": absent_keys},
        hint="backend/app/api/responses.py:187-195 落库前会剔除 None/空串；若空字段变 0/false，检查 validation.py:84-92",
    )

    # 20002 两场：Q1 有数值、Q2 只有一句话 → 报告分母不能把 Q2 当成 0
    resp_b, body_b = create_response(
        api,
        {
            "form_type": "on_field",
            "team_key": ON_B_TEAM,
            "match_label": "Q1",
            "submitter": SUBMITTER_PREFIX + "乙",
            "payload": ON_FIELD_B,
        },
    )
    ck.check(
        "T25",
        "20002 / Q1 只填 5 个数值/布尔字段 → 201",
        resp_b.status == 201,
        "HTTP 201",
        describe(resp_b),
    )

    resp_b2, body_b2 = create_response(
        api,
        {
            "form_type": "on_field",
            "team_key": ON_B_TEAM,
            "match_label": "Q2",
            "submitter": SUBMITTER_PREFIX + "乙",
            "payload": ON_FIELD_B2,
        },
    )
    body_b2 = body_b2 or {}
    ck.check(
        "T26",
        "20002 / Q2 只留一个 summary（空 payload 被拒 → 至少一题）→ 201",
        resp_b2.status == 201,
        "HTTP 201",
        describe(resp_b2),
    )

    item_b2, _ = find_response(api, ON_B_TEAM, "on_field", body_b2.get("id") or 0)
    payload_b2 = (item_b2 or {}).get("payload") or {}
    ck.check(
        "T27",
        "回读：Q2 行 payload 只有一个 summary（没有 teleop_score / auto_balls 这种假 0）",
        set(payload_b2) == {"summary"},
        {"summary": ON_FIELD_B2["summary"]},
        payload_b2,
    )

    # --- 非法队号 ---------------------------------------------------------
    bad_resp, _ = create_response(
        api,
        {
            "form_type": "on_field",
            "team_key": "123",           # 3 位，不合法
            "match_label": "Q1",
            "submitter": SUBMITTER_PREFIX + "甲",
            "payload": {"auto_balls": 1},
        },
    )
    leaked = db_scalar(tmp_db, "SELECT count(*) FROM raw_response WHERE team_key = ?", ("123",))
    ck.check(
        "T28",
        "3 位队号 123 被拒（4xx）且库里没有这条记录",
        bad_resp.status in (400, 422) and int(leaked or 0) == 0,
        "HTTP 400 TEAM_KEY_INVALID & raw_response count=0",
        f"{describe(bad_resp)} | 库里 count={leaked}",
    )

    # --- 越界数字 ---------------------------------------------------------
    resp_oor, body_oor = create_response(
        api,
        {
            "form_type": "on_field",
            "team_key": ON_OOR_TEAM,
            "match_label": "Q1",
            "submitter": SUBMITTER_PREFIX + "丙",
            "payload": ON_FIELD_OOR,
        },
    )
    body_oor = body_oor or {}
    oor_id = body_oor.get("id")
    ck.check(
        "T29",
        "999 越界数字（teleop_score 上限 500 / auto_balls 上限 200）被收下 → 201",
        resp_oor.status == 201,
        "HTTP 201（D-063：宁可标黄也不丢数据）",
        describe(resp_oor),
    )

    item_oor, _ = find_response(api, ON_OOR_TEAM, "on_field", oor_id or 0)
    ck.check(
        "T30",
        "越界行入库 flagged=1（并且值本身保留 999）",
        (item_oor or {}).get("flagged") is True
        and ((item_oor or {}).get("payload") or {}).get("teleop_score") == 999
        and ((item_oor or {}).get("payload") or {}).get("auto_balls") == 999,
        {"flagged": True, "teleop_score": 999, "auto_balls": 999},
        {k: (item_oor or {}).get(k) for k in ("flagged", "flag_reason", "payload")},
    )
    reason = str((item_oor or {}).get("flag_reason") or "")
    ck.check(
        "T31",
        "flag_reason 能说清是哪两个字段越界（现场排障靠它）",
        "teleop_score" in reason and "auto_balls" in reason and "超出范围" in reason,
        "flag_reason 含 teleop_score、auto_balls 与「超出范围」",
        reason or "（空）",
    )


def section_off_field(api: Api, ck: Checklist, state: dict[str, Any], tmp_db: Path) -> None:
    ck.section("6/10 off_field 档案语义（同队一份档案：两次 PATCH = 编辑同一行 + 2 条 edit_log）")

    resp, body = create_response(
        api,
        {
            "form_type": "off_field",
            "team_key": OFF_TEAM,
            "submitter": SUBMITTER_PREFIX + "甲",
            "payload": OFF_FIRST,
        },
    )
    body = body or {}
    off_id = body.get("id")
    state["off_id"] = off_id
    ck.check(
        "T32",
        "30001 首建档案 → 201 / mode=new（off_field 不走流水）",
        resp.status == 201 and body.get("mode") == "new" and isinstance(off_id, int),
        "HTTP 201 {mode:'new', id:int}",
        describe(resp),
    )
    if off_id is None:
        ck.check("T33", "PATCH 环节（缺 id，跳过）", False, "id", body)
        return

    p1, b1 = api.patch_json(
        f"/api/responses/{off_id}",
        {"payload": OFF_PATCH_1, "edited_by": SUBMITTER_PREFIX + "乙"},
    )
    ck.check(
        "T33",
        "PATCH#1 launcher_detail → 同一个 id，updated 只含该字段",
        p1.status == 200
        and (b1 or {}).get("id") == off_id
        and (b1 or {}).get("updated") == ["launcher_detail"],
        {"id": off_id, "updated": ["launcher_detail"]},
        describe(p1),
    )

    p2, b2 = api.patch_json(
        f"/api/responses/{off_id}",
        {"payload": OFF_PATCH_2, "edited_by": SUBMITTER_PREFIX + "乙"},
    )
    ck.check(
        "T34",
        "PATCH#2 vision_capable → 仍是同一个 id（没有新开一条流水）",
        p2.status == 200
        and (b2 or {}).get("id") == off_id
        and (b2 or {}).get("updated") == ["vision_capable"],
        {"id": off_id, "updated": ["vision_capable"]},
        describe(p2),
    )

    row_count = db_scalar(
        tmp_db,
        "SELECT count(*) FROM raw_response WHERE team_key = ? AND form_type = 'off_field'",
        (OFF_TEAM,),
    )
    ck.check(
        "T35",
        "库里 30001 的 off_field 行数 = 1（两次编辑没有变成两条流水）",
        int(row_count or 0) == 1,
        1,
        row_count,
        hint="backend/app/api/responses.py:127-173（off_field 已有档案 → UPDATE 同一行）",
    )

    edit_rows = db_rows(
        tmp_db,
        "SELECT field_key, edited_by FROM edit_log WHERE response_id = ? ORDER BY id",
        (off_id,),
    )
    keys = [row[0] for row in edit_rows]
    editors = [row[1] for row in edit_rows]
    ck.check(
        "T36",
        "edit_log 恰好 2 条（launcher_detail / vision_capable），改动人=乙",
        len(edit_rows) == 2
        and keys == ["launcher_detail", "vision_capable"]
        and editors == [SUBMITTER_PREFIX + "乙", SUBMITTER_PREFIX + "乙"],
        {"field_keys": ["launcher_detail", "vision_capable"], "edited_by": SUBMITTER_PREFIX + "乙"},
        {"field_keys": keys, "edited_by": editors},
    )

    resp_cp, body_cp = api.get_json(f"/api/responses?mode=current_profile&form_type=off_field&team_key={OFF_TEAM}")
    items = (body_cp or {}).get("items") or []
    merged_expected = {**OFF_FIRST, **OFF_PATCH_1, **OFF_PATCH_2}
    got = items[0] if items else {}
    ck.check(
        "T37",
        "current_profile 回读：一份档案、合并后 5 个字段、edited_by=乙",
        resp_cp.status == 200
        and len(items) == 1
        and got.get("id") == off_id
        and got.get("payload") == merged_expected
        and got.get("edited_by") == SUBMITTER_PREFIX + "乙",
        {"id": off_id, "payload": merged_expected, "edited_by": SUBMITTER_PREFIX + "乙"},
        {"items": len(items), "id": got.get("id"), "payload": got.get("payload"), "edited_by": got.get("edited_by")},
    )
    state["off_expected"] = merged_expected


def section_reports(api: Api, ck: Checklist, state: dict[str, Any], tmp_db: Path) -> None:
    ck.section("7/10 报告聚合（均值分母 = 填了该字段的行；null 不进分母）")

    resp, body = api.get_json("/api/report/overview")
    body = body or {}
    columns = body.get("columns") or []
    rows = {str(row.get("team_key")): row for row in body.get("rows") or []}
    expected_columns = ["队号", "队名", "得分均值", "自动球数均值", "能否投大球", "防守评分", "记录数"]
    team_total = int(db_scalar(tmp_db, "SELECT count(*) FROM team") or 0)
    ck.check(
        "T38",
        f"GET /api/report/overview 返回契约 7 列 + 每支队伍一行（{team_total} 行）",
        resp.status == 200 and columns == expected_columns and len(rows) == team_total,
        {"columns": expected_columns, "rows": team_total},
        f"HTTP {resp.status} columns={columns} rows={len(rows)}",
    )

    def pick(team: str, keys: Sequence[str]) -> dict[str, Any]:
        row = rows.get(team) or {}
        return {key: row.get(key) for key in keys}

    expect_20001 = {
        "avg_score": 100.0, "avg_score_n": 1,
        "avg_auto_balls": 10.0, "avg_auto_balls_n": 1,
        "can_shoot_large": 1.0, "can_shoot_large_sample_n": 1,
        "avg_defense": 4.0, "avg_defense_n": 1,
        "record_count": 1,
    }
    ck.check(
        "T39",
        "20001 手算核对：得分均值 100(n=1)、自动球 10(n=1)、大球率 1.0、防守 4.0、记录 1",
        resp.status == 200 and pick(ON_A_TEAM, expect_20001) == expect_20001,
        expect_20001,
        pick(ON_A_TEAM, expect_20001),
    )

    expect_20002 = {
        "avg_score": 50.0, "avg_score_n": 1,
        "avg_auto_balls": 20.0, "avg_auto_balls_n": 1,
        "can_shoot_large": 0.0, "can_shoot_large_sample_n": 1,
        "avg_defense": 2.0, "avg_defense_n": 1,
        "record_count": 2,
    }
    ck.check(
        "T40",
        "20002 手算核对：2 条记录但均值分母 n=1（Q2 只写了 summary，没被当成 0）",
        resp.status == 200 and pick(ON_B_TEAM, expect_20002) == expect_20002,
        expect_20002,
        pick(ON_B_TEAM, expect_20002),
        hint="backend/app/api/reports.py:42-53 _numbers 先看 key 是否存在；缺字段的行不进分母",
    )

    # 越界值（999 分 / 999 球）超出 forms.json 的 max，**不进均值**：
    # 一条 9999 分能把场均从 311 抬到 1387，所以 bounds 之外的值必须剔除。
    # 但记录本身照常入库（契约 §3：越界不拒绝，只 flagged），所以 record_count 仍是 1。
    expect_20003 = {
        "avg_score": None, "avg_score_n": 0,
        "avg_auto_balls": None, "avg_auto_balls_n": 0,
        "can_shoot_large": None, "can_shoot_large_sample_n": 0,
        "avg_defense": None, "avg_defense_n": 0,
        "record_count": 1,
    }
    ck.check(
        "T41",
        "20003 越界样本不进均值（999 超 max 被剔除，record_count 仍为 1）",
        resp.status == 200 and pick(ON_OOR_TEAM, expect_20003) == expect_20003,
        expect_20003,
        pick(ON_OOR_TEAM, expect_20003),
        hint="backend/app/api/reports.py:60-73 _numbers 按 forms.json 的 min/max 剔除越界值",
    )

    empty_teams = [DIRECT_TEAM, PROBE_TEAM, OFF_TEAM]
    bad_empty = {
        team: pick(team, ["avg_score", "avg_auto_balls", "can_shoot_large", "avg_defense", "record_count"])
        for team in empty_teams
        if pick(team, ["avg_score", "avg_auto_balls", "can_shoot_large", "avg_defense", "record_count"])
        != {"avg_score": None, "avg_auto_balls": None, "can_shoot_large": None, "avg_defense": None, "record_count": 0}
    }
    ck.check(
        "T42",
        "没有 on_field 记录的队伍全给 null（不是 0），记录数 0",
        not bad_empty,
        {"avg_score": None, "avg_auto_balls": None, "can_shoot_large": None, "avg_defense": None, "record_count": 0},
        bad_empty,
    )

    resp_team, team = api.get_json(f"/api/report/team/{ON_B_TEAM}")
    team = team or {}
    matches = team.get("matches") or []
    aggregate = team.get("aggregate") or {}
    expect_agg = {
        "matches_seen": 2,
        "avg_score": 50.0,
        "avg_score_n": 1,
        "can_shoot_large_rate": 0.0,
        "can_shoot_large_sample_n": 1,
        "superseded_count": 0,
    }
    ck.check(
        "T43",
        "单队情报 20002：2 场（Q1/Q2）、聚合均值 50(n=1)、大球率 0.0(n=1)、无作废",
        resp_team.status == 200
        and len(matches) == 2
        and {key: aggregate.get(key) for key in expect_agg} == expect_agg,
        {"matches": 2, **expect_agg},
        {"matches": [m.get("match_label") for m in matches], "aggregate": aggregate},
    )

    resp_a, team_a = api.get_json(f"/api/report/team/{ON_A_TEAM}")
    team_a = team_a or {}
    entries = [p for match in team_a.get("matches") or [] for p in match.get("paths") or []]
    points = [pt for entry in entries for pt in (entry.get("points") or [])]
    normalized = [[float(pt[0]), float(pt[1])] for pt in points if isinstance(pt, (list, tuple)) and len(pt) == 2]
    ck.check(
        "T44",
        "单队情报 20001：路径图能取回（3 个点，报告/战术板能画）",
        resp_a.status == 200 and normalized == ON_FIELD_POINTS,
        {"paths_points": ON_FIELD_POINTS, "path_entries": 1},
        {"path_entries": len(entries), "points": normalized, "raw_paths": [m.get("paths") for m in team_a.get("matches") or []]},
        hint="backend/app/api/reports.py:194-198 只把裸点数组当路径（isinstance(path, list)）；"
             "若后端把契约形状原样存库，这里会取空——修 validation.py 时要同步改这里",
    )

    resp_off, team_off = api.get_json(f"/api/report/team/{OFF_TEAM}")
    team_off = team_off or {}
    ck.check(
        "T45",
        "单队情报 30001：profile = 合并后的 5 字段（档案页能显示）",
        resp_off.status == 200
        and team_off.get("profile") == state.get("off_expected")
        and team_off.get("profile_id") == state.get("off_id")
        and team_off.get("profile_edited_by") == SUBMITTER_PREFIX + "乙",
        {"profile": state.get("off_expected"), "profile_id": state.get("off_id")},
        {
            "profile": team_off.get("profile"),
            "profile_id": team_off.get("profile_id"),
            "profile_edited_by": team_off.get("profile_edited_by"),
        },
    )


def section_export(api: Api, ck: Checklist, state: dict[str, Any], tmp_db: Path) -> None:
    ck.section("8/10 CSV 导出（Excel 能打开：BOM + 行数 + 多行文本往返）")
    resp = api.call("GET", "/api/export/responses.csv")
    body = resp.body
    raw_count = int(db_scalar(tmp_db, "SELECT count(*) FROM raw_response") or 0)
    row_count_header = resp.header("x-row-count")

    ck.check(
        "T46",
        "GET /api/export/responses.csv → 200 且带 UTF-8 BOM",
        resp.status == 200 and body[:3] == b"\xef\xbb\xbf",
        "HTTP 200 body[0:3] == EF BB BF",
        f"HTTP {resp.status} 首三字节={body[:3]!r}",
    )

    text = body.decode("utf-8-sig")
    parsed = list(csv.reader(io.StringIO(text)))
    data_rows = parsed[1:] if parsed else []
    ck.check(
        "T47",
        "CSV 行数对得上：X-Row-Count = 库内 raw_response 行数 = CSV 数据行数",
        str(raw_count) == (row_count_header or "") and len(data_rows) == raw_count,
        {"X-Row-Count": raw_count, "csv_rows": raw_count},
        {"X-Row-Count": row_count_header, "csv_rows": len(data_rows), "db_rows": raw_count},
    )

    headers = parsed[0] if parsed else []
    required = [
        "记录ID", "表单类型", "队号", "队名", "场次", "提交者", "提交时间", "是否作废",
        "t_single_choice", "t_multi_choice", "t_number", "t_number_small", "t_boolean",
        "t_text", "t_text_long", "t_image", "t_paths", "t_tap_dots",
        "teleop_score", "paths", "summary", "launcher_detail", "oral_note",
    ]
    missing = [name for name in required if name not in headers]
    ck.check(
        "T48",
        "表头 = 元数据 8 列 + 三张表单字段并集（抽查 23 列都在）",
        not missing,
        required,
        f"缺失={missing} 实际列数={len(headers)}",
    )

    direct_id = state.get("direct_id")
    cell_text = None
    if direct_id is not None and "记录ID" in headers and "t_text_long" in headers:
        id_idx = headers.index("记录ID")
        text_idx = headers.index("t_text_long")
        for row in data_rows:
            if len(row) > max(id_idx, text_idx) and row[id_idx] == str(direct_id):
                cell_text = row[text_idx]
                break
    ck.check(
        "T49",
        "direct 那条记录的 t_text_long 原样往返（换行 / 引号 / 中文都没被吃掉）",
        direct_id is not None and cell_text == DIRECT_SCALARS["t_text_long"],
        DIRECT_SCALARS["t_text_long"],
        f"记录ID={direct_id} 单元格={cell_text!r}",
    )


def section_backup(api: Api, ck: Checklist, state: dict[str, Any], data_root: Path, tmp_db: Path) -> None:
    ck.section("9/10 备份（比赛前点一下：VACUUM INTO 快照 + uploads.tar）")
    resp = api.call("POST", "/api/admin/backup")
    body = resp.json() or {}
    snapshot = Path(str(body.get("db_path") or ""))
    tar = Path(str(body.get("uploads_tar") or ""))
    raw_count = int(db_scalar(tmp_db, "SELECT count(*) FROM raw_response") or 0)

    ck.check(
        "T50",
        "POST /api/admin/backup → ok / verified / response_count=库内行数",
        resp.status == 200
        and body.get("ok") is True
        and body.get("verified") is True
        and int(body.get("response_count") or -1) == raw_count,
        {"ok": True, "verified": True, "response_count": raw_count},
        describe(resp),
    )

    snap_count = None
    snap_ok = False
    snap_under_root = False
    if snapshot.exists():
        try:
            snap_count = int(db_scalar(snapshot, "SELECT count(*) FROM raw_response") or 0)
            snap_ok = snap_count == raw_count
            snap_under_root = snapshot.resolve().is_relative_to(data_root.resolve())
        except (sqlite3.Error, OSError) as exc:
            snap_count = f"{exc.__class__.__name__}: {exc}"
    ck.check(
        "T51",
        "快照 <临时根>/backups/<时间戳>/scouting.db 存在，且能打开并 count(*) = 主库行数",
        snapshot.exists() and snap_under_root and snap_ok,
        {"exists": True, "count": raw_count, "under_data_root": True},
        {"path": str(snapshot), "exists": snapshot.exists(), "count": snap_count, "under_data_root": snap_under_root},
    )

    ck.check(
        "T52",
        "uploads.tar 存在且非空（照片也进了备份包）",
        tar.exists() and tar.stat().st_size > 0,
        "uploads.tar 存在 size>0",
        f"path={tar} exists={tar.exists()} size={tar.stat().st_size if tar.exists() else 0}",
    )


def section_final_health(api: Api, ck: Checklist) -> None:
    resp, body = api.get_json("/api/health")
    ck.check(
        "T53",
        "跑完整套流程后后端仍健康（没有 500 把进程打挂）",
        resp.status == 200 and (body or {}).get("status") == "ok",
        "HTTP 200 status=ok",
        describe(resp),
    )


def section_hygiene(ck: Checklist, state: dict[str, Any], data_root: Path, baseline: dict[str, Any]) -> None:
    ck.section("10/10 收尾（正式 data/ 和 uploads/ 没被碰过）")

    leaked = None
    if REAL_DB.exists():
        try:
            leaked = db_scalar(
                REAL_DB,
                "SELECT count(*) FROM raw_response WHERE submitter LIKE ?",
                (SUBMITTER_PREFIX + "%",),
            )
        except sqlite3.Error as exc:
            leaked = f"{exc.__class__.__name__}: {exc}"
    ck.check(
        "T54",
        "正式 data/scouting.db 里没有本脚本写入的行（submitter 前缀 E2E- 计数 = 0）",
        leaked == 0 or leaked is None,
        "count(submitter LIKE 'E2E-%') = 0",
        {"正式库基线": baseline.get("count"), "命中": leaked},
        note="本脚本全程用临时数据根（SCOUTING_DATA_ROOT）；正式库只读",
    )

    uploaded = state.get("direct_upload") or {}
    rel_paths = [path for path in (uploaded.get("rel_path"), uploaded.get("thumb_rel_path")) if path]
    files = [data_root / path for path in rel_paths]
    in_tmp = bool(files) and all(path.exists() and str(path).startswith(str(data_root)) for path in files)
    real_copies = [REAL_UPLOADS / Path(path).name for path in rel_paths if REAL_UPLOADS.exists()]
    no_real_copy = not any(path.exists() for path in real_copies)
    ck.check(
        "T55",
        "上传的原图/缩略图都落在临时根内，正式 uploads/ 没有同名文件",
        in_tmp and no_real_copy,
        {"in_temp_root": True, "real_uploads_clean": True},
        {
            "rel_paths": rel_paths,
            "in_temp_root": in_tmp,
            "real_copies": [str(path) for path in real_copies if path.exists()],
        },
    )


# =========================================================================== 主流程
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SCOUTING_SERVE 端到端联调自证（t3）")
    parser.add_argument("--port", type=int, default=int(os.environ.get("E2E_PORT", "8010")))
    parser.add_argument("--keep", action="store_true", help="跑成功后也保留临时数据根（排查用）")
    parser.add_argument("--timeout", type=float, default=90.0, help="等 /api/health 的超时秒数")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    ck = Checklist()
    data_root = Path(tempfile.mkdtemp(prefix="scouting-e2e-"))
    log_file = data_root / "uvicorn.out.log"
    tmp_db = data_root / "data" / "scouting.db"
    state: dict[str, Any] = {}

    baseline = real_db_snapshot()
    print("=== SCOUTING_SERVE 端到端联调自证（e2e_smoke.py）===")
    print(f"仓库根      : {REPO_ROOT}")
    print(f"后端命令    : {sys.executable} -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port {args.port}")
    print(f"临时数据根  : {data_root}   （SCOUTING_DATA_ROOT，正式 data/ 不参与）")
    print(f"正式库基线  : {REAL_DB} raw_response={baseline.get('count')}（只读，不写）")

    if port_in_use(args.port):
        print(f"\n[致命] 端口 {args.port} 已被占用：换 --port 或先停掉占用进程。", file=sys.stderr)
        return 2

    proc = None
    log_handle = None
    api = Api(f"http://127.0.0.1:{args.port}")
    health: Resp | None = None
    try:
        proc, log_handle, _cmd = start_server(args.port, data_root, log_file)
        health = wait_health(api, proc, log_file, args.timeout)
        print(f"后端就绪    : pid={proc.pid}，/api/health 已通\n")

        sections = [
            ("启动与隔离", lambda: section_startup(api, ck, state, health, data_root)),
            ("配置", lambda: section_config(api, ck, state)),
            ("队伍导入", lambda: section_teams(api, ck, state, tmp_db)),
            ("direct 全题型", lambda: section_direct(api, ck, state, data_root)),
            ("on_field", lambda: section_on_field(api, ck, state, tmp_db)),
            ("off_field", lambda: section_off_field(api, ck, state, tmp_db)),
            ("报告", lambda: section_reports(api, ck, state, tmp_db)),
            ("CSV 导出", lambda: section_export(api, ck, state, tmp_db)),
            ("备份", lambda: section_backup(api, ck, state, data_root, tmp_db)),
            ("收尾健康", lambda: section_final_health(api, ck)),
        ]
        for index, (name, runner) in enumerate(sections, start=1):
            try:
                runner()
            except Exception as exc:  # 单段异常不吞掉后面的段，但直接记 FAIL
                ck.check(
                    f"X{index:02d}",
                    f"「{name}」段未预期异常：{exc.__class__.__name__}: {exc}",
                    False,
                    "该段全部检查通过",
                    "见上方 traceback",
                )
                traceback.print_exc()
    except Exception as exc:
        ck.check(
            "X00",
            "后端启动 / 健康检查（后续全部依赖它）",
            False,
            f"http://127.0.0.1:{args.port}/api/health 返回 200",
            f"{exc.__class__.__name__}: {exc}",
        )
    finally:
        stop_server(proc)
        if log_handle is not None:
            try:
                log_handle.close()
            except Exception:
                pass
        if health is not None:
            try:
                section_hygiene(ck, state, data_root, baseline)
            except Exception as exc:
                ck.check(
                    "X99",
                    f"收尾卫生检查异常：{exc.__class__.__name__}: {exc}",
                    False,
                    "正式库/正式 uploads 未被写入",
                    "见上方 traceback",
                )
                traceback.print_exc()

    # 进程已停；把后端日志尾部留给排障
    ok_all = ck.total > 0 and ck.passed == ck.total
    if not ok_all:
        print("\n--- uvicorn 日志尾部（定位启动/500 用） ---")
        print(tail(log_file, 40))

    print("\n=== 汇总 ===")
    print(f"通过 {ck.passed}/{ck.total}")
    if ck.failures:
        for item in ck.failures:
            print(f"  FAIL {item['id']} {item['title']}")
    if ok_all:
        if args.keep:
            print(f"临时数据根已保留：{data_root}")
        else:
            print(f"（日志：{log_file}）")
        print(f"E2E RESULT: PASS {ck.passed}/{ck.total}")
        return 0

    print(f"临时数据根已保留（排查用）：{data_root}")
    print(f"E2E RESULT: FAIL {ck.passed}/{ck.total}（失败 {ck.total - ck.passed} 项）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
