#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""test_matchday_fill.py — 比赛日模拟填报器（t2 / filler agent）。

只做一件事：**40 场 × 每场 4 队 = 160 条 on_field 答卷，按赛程逐场自动填**。

时间表（2026-12-12，data/captain_schedule.csv）：

- Q1 20:02 开始，每场 150 秒（2.5 分钟）；
- Qn 的结束时刻 = 20:02 + n*150s，也就是 Qn+1 的开始时刻；
- 每场比赛**结束后**才为该场 4 队生成并提交 on_field；
- 末场 Q40 21:39:30–21:42，最后填报截止 21:47。

遵循的硬约束：

- payload 一律按 ``backend/config/forms.json``（config_ver 0.2.0）的 33 个字段生成，
  不写表单里没有的 key（否则 400 PAYLOAD_UNKNOWN_FIELD）；
- **不写 null、不写未观察字段**（D-009）：字段要么出现且是「观察到」的值，要么整条不出现；
- 形状：``path_list`` = ``[{"points": [[x,y], ...]}]``（auto_paths 只 1 条 ≤20 点；
  teleop_paths 可多条、每条 ≤5 点、最多 5 条）；``tap_dots`` = ``{"points": [[x,y], ...]}``（≤10 点）；
- 坐标 0–1 归一化（D-088）；
- **该场该队已有任何记录就跳过**（别人填过/自己填过都不重复写）；
- 失败重试 3 次并记录；401 自动重新登录。

能力表：``data/test_abilities.json``（本脚本 ``--build-abilities`` 生成，种子固定、可复现）。
每队一组能力（自动得分/命中/路线偏好、手动得分/循环/近远命中、防守 1–5、速度 1–5、
稳定性、犯规倾向、是否大球、底盘），19725 中上，其余分层（强/中/弱）。逐场结果以
``(team_key, match_label)`` 作种子加小噪声 —— 同一支队多场之间大致稳定，但不会一模一样。

用法::

    python scripts/test_matchday_fill.py --build-abilities
    python scripts/test_matchday_fill.py --dry-run --samples 4
    python scripts/test_matchday_fill.py --dry-run --samples 4 --post
    python scripts/test_matchday_fill.py --loop          # 常驻到 21:47
    python scripts/test_matchday_fill.py --once          # 只跑一轮（补历史场次）
    python scripts/test_matchday_fill.py --audit         # 只核对 160 条

产物：

- ``data/test_abilities.json`` —— 40 队能力表
- ``data/test_fill_progress.json`` —— 每 5 分钟更新的进度（场次/已填/待填/失败）
- ``data/test_fill_log.jsonl`` —— 逐条提交流水（成功/跳过/失败原因）
- ``data/test_fill_AUDIT.md`` —— 收尾核对报告（``--audit`` 写）

边界：只填 on_field；不碰 off_field / team_pick；不改 backend/frontend；不 git commit。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = REPO_ROOT / "data"
LOGS_DIR = REPO_ROOT / "logs"

ABILITIES_FILE = DATA_DIR / "test_abilities.json"
PROGRESS_FILE = DATA_DIR / "test_fill_progress.json"
LOG_FILE = DATA_DIR / "test_fill_log.jsonl"
AUDIT_FILE = DATA_DIR / "test_fill_AUDIT.md"
FORM_CONFIG_FILE = REPO_ROOT / "backend" / "config" / "forms.json"

DEFAULT_BASE = "http://127.0.0.1:8000"
LOGIN_PASSWORD = "test19725"
SUBMITTER = "测试人"

MATCH_COUNT = 40
MATCH_SLOT_SECONDS = 150
MATCH_DURATION_SECONDS = 150
BASE_START = datetime(2026, 12, 12, 20, 2, 0)
FILL_DEADLINE = datetime(2026, 12, 12, 21, 47, 0)

ABILITY_SEED = 20261212
REQUEST_TIMEOUT = 60.0
RETRY_TIMES = 3
POLL_SECONDS = 10
PROGRESS_EVERY_SECONDS = 300

MY_TEAM_KEY = "19725"


# ===================================================================== 时间表
def match_label_of(index: int) -> str:
    """第 index 场（1 起）的场次名：Q1..Q40。"""
    return f"Q{index}"


def match_start(index: int) -> datetime:
    return BASE_START + timedelta(seconds=MATCH_SLOT_SECONDS * (index - 1))


def match_end(index: int) -> datetime:
    """这场比赛打完的时刻 = 下一场开始 = 生成的填报时刻。"""
    return match_start(index) + timedelta(seconds=MATCH_DURATION_SECONDS)


def _parse_scheduled_at(raw: Any) -> datetime | None:
    """把服务端 scheduled_at 解析成本地 datetime；认不出来返回 None。"""
    if not raw:
        return None
    text = str(raw).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(text[:26] if "%f" in fmt else text[:19], fmt)
        except ValueError:
            continue
    return None


def schedule_rows(server: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """40 场时间表。

    场次名和开始时刻**优先取服务端赛程**（captain 口径：以服务器为准），
    服务端缺这场时才退回内置时间表（Q1 20:02 起每 150 秒一场）。
    结束时刻 = 开始 + 150 秒；填报在结束时刻之后进行。
    """
    server = server or {}
    rows: list[dict[str, Any]] = []
    for index in range(1, MATCH_COUNT + 1):
        label = match_label_of(index)
        item = server.get(label) or {}
        start = _parse_scheduled_at(item.get("scheduled_at")) or match_start(index)
        rows.append(
            {
                "index": index,
                "match_label": label,
                "start": start,
                "end": start + timedelta(seconds=MATCH_DURATION_SECONDS),
                "from_server": bool(_parse_scheduled_at(item.get("scheduled_at"))),
            }
        )
    return rows


# ================================================================ HTTP 客户端
class Api:
    """最小 HTTP 客户端：Bearer 令牌、401 自动重登、结构化错误。"""

    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.token: str | None = None
        self.relogin_count = 0

    def _request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        url = f"{self.base}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                raw = resp.read().decode("utf-8", "replace")
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            status = exc.code
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return 0, {"error": {"code": "NETWORK", "message": f"{exc}"}}
        try:
            parsed = json.loads(raw) if raw.strip() else None
        except json.JSONDecodeError:
            parsed = {"raw": raw[:500]}
        return status, parsed

    def login(self) -> bool:
        status, body = self._request("POST", "/api/auth/login", {"password": LOGIN_PASSWORD})
        if status == 200 and isinstance(body, dict) and body.get("token"):
            self.token = body["token"]
            if self.relogin_count:
                self.relogin_count += 1
            log_line("login_ok", member=body.get("member"), expires_in=body.get("expires_in"))
            return True
        log_line("login_failed", status=status, body=body)
        return False

    def ensure_login(self) -> bool:
        return bool(self.token) or self.login()

    def call(self, method: str, path: str, body: Any = None, *, retries: int = 0) -> tuple[int, Any]:
        """发请求；401 → 重新登录一次重试；可选网络重试。"""
        if not self.ensure_login():
            return 0, {"error": {"code": "AUTH", "message": "无法登录"}}
        status, resp = self._request(method, path, body)
        if status == 401:
            self.token = None
            self.relogin_count += 1
            log_line("token_expired_relogin")
            if self.login():
                status, resp = self._request(method, path, body)
        attempt = 0
        while status == 0 and attempt < retries:
            attempt += 1
            time.sleep(1.5 * attempt)
            status, resp = self._request(method, path, body)
        return status, resp

    def get(self, path: str, *, retries: int = 2) -> tuple[int, Any]:
        return self.call("GET", path, None, retries=retries)

    def post(self, path: str, body: dict) -> tuple[int, Any]:
        return self.call("POST", path, body, retries=RETRY_TIMES)


# ===================================================================== 日志/文件
def now_local() -> datetime:
    return datetime.now()


def log_line(event: str, **fields: Any) -> None:
    """追加一行 JSONL 流水（data/test_fill_log.jsonl），同时打印一行给人看。"""
    record = {"ts": now_local().isoformat(timespec="seconds"), "event": event, **fields}
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass
    brief = {k: v for k, v in fields.items() if k in ("match_label", "team_key", "status", "id", "reason")}
    print(f"[{record['ts']}] {event} {json.dumps(brief, ensure_ascii=False)}", flush=True)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


# ================================================================ 能力表（t2 §2）
#: 场地归一化坐标（0–1，D-088）。BIOBUZZ：4 个 FLOWER、2 个 HIVE（中间窄缝可穿）、
#: 两侧 GARDEN + LOADING ZONE。红方从 x≈0.08 侧出发，蓝方 x≈0.92。
FIELD = {
    "start_red": (0.08, 0.50),
    "start_blue": (0.92, 0.50),
    "hive_gap": (0.50, 0.50),
    "hive_red": (0.34, 0.50),
    "hive_blue": (0.66, 0.50),
    "flowers": [(0.20, 0.18), (0.20, 0.82), (0.80, 0.18), (0.80, 0.82)],
    "loading_top": (0.50, 0.07),
    "loading_bottom": (0.50, 0.93),
    "garden_lanes": [(0.50, 0.30), (0.50, 0.70)],
}

#: 分层能力带（强/中/弱）。区间是「这一档队伍的合理范围」，逐队在其中取点。
TIER_BANDS: dict[str, dict[str, tuple[float, float]]] = {
    "strong": {
        "auto_hit": (0.52, 0.85),
        "teleop_hit": (0.52, 0.80),
        "near_hit": (0.60, 0.92),
        "far_hit": (0.28, 0.62),
        "cycles": (8, 14),
        "auto_score": (24, 55),
        "teleop_score": (80, 160),
        "defense": (3, 5),
        "speed": (3, 5),
        "stability": (0.80, 0.97),
        "foul": (0.02, 0.14),
    },
    "mid": {
        "auto_hit": (0.24, 0.60),
        "teleop_hit": (0.24, 0.58),
        "near_hit": (0.32, 0.72),
        "far_hit": (0.10, 0.40),
        "cycles": (4, 9),
        "auto_score": (8, 30),
        "teleop_score": (30, 90),
        "defense": (2, 4),
        "speed": (2, 4),
        "stability": (0.55, 0.88),
        "foul": (0.08, 0.28),
    },
    "weak": {
        "auto_hit": (0.00, 0.30),
        "teleop_hit": (0.02, 0.30),
        "near_hit": (0.08, 0.40),
        "far_hit": (0.00, 0.18),
        "cycles": (1, 5),
        "auto_score": (0, 12),
        "teleop_score": (4, 35),
        "defense": (1, 3),
        "speed": (1, 3),
        "stability": (0.30, 0.65),
        "foul": (0.15, 0.45),
    },
}

AUTO_ROUTES = ["hive_first", "flower_first", "garden_sweep", "straight"]
TELEOP_ROUTES = ["through_hive", "side_path", "both"]
DRIVETRAINS = ["mecanum", "swerve", "x_drive", "tank"]


def _rand_in(rng: random.Random, band: tuple[float, float]) -> float:
    return rng.uniform(band[0], band[1])


def build_abilities(team_keys: list[str]) -> dict[str, Any]:
    """生成 40 队能力表：分层 + 固定种子，可复现。

    - 19725 单独走「中上」档：各项比中档均值高一截，但明显不是最强（真实感）；
    - 其余 39 队按 10 强 / 19 中 / 10 弱分层，分层用固定种子洗牌，不按队号顺序摊。
    """
    rng = random.Random(ABILITY_SEED)
    others = [k for k in team_keys if k != MY_TEAM_KEY]
    shuffled = others[:]
    rng.shuffle(shuffled)
    tiers: dict[str, str] = {}
    for idx, key in enumerate(shuffled):
        tiers[key] = "strong" if idx < 10 else ("mid" if idx < 29 else "weak")

    teams: dict[str, Any] = {}
    for key in team_keys:
        if key == MY_TEAM_KEY:
            teams[key] = {
                "tier": "mid_upper",
                "auto_score": 34,
                "auto_hit": 0.58,
                "auto_route": "flower_first",
                "teleop_score": 96,
                "teleop_hit": 0.55,
                "near_hit": 0.68,
                "far_hit": 0.38,
                "cycles": 9,
                "defense": 3,
                "speed": 4,
                "stability": 0.88,
                "foul": 0.10,
                "large_ball": True,
                "drivetrain": "swerve",
                "note": "我方：自动做球稳、手动穿篮循环快，远端一般，耐撞中等偏上",
            }
            continue

        tier = tiers[key]
        band = TIER_BANDS[tier]
        auto_hit = round(_rand_in(rng, band["auto_hit"]), 3)
        teleop_hit = round(_rand_in(rng, band["teleop_hit"]), 3)
        near_hit = round(min(0.98, _rand_in(rng, band["near_hit"])), 3)
        far_hit = round(max(0.0, _rand_in(rng, band["far_hit"])), 3)
        cycles = int(round(_rand_in(rng, band["cycles"])))
        auto_score = int(round(_rand_in(rng, band["auto_score"])))
        teleop_score = int(round(_rand_in(rng, band["teleop_score"])))
        defense = int(round(_rand_in(rng, band["defense"])))
        speed = int(round(_rand_in(rng, band["speed"])))
        stability = round(_rand_in(rng, band["stability"]), 3)
        foul = round(_rand_in(rng, band["foul"]), 3)
        large_p = {"strong": 0.55, "mid": 0.35, "weak": 0.15}[tier]
        large_ball = rng.random() < large_p
        # 强队更爱走穿篮窄缝；弱队多是走旁
        route_p = {"strong": [0.60, 0.22, 0.18], "mid": [0.38, 0.34, 0.28], "weak": [0.12, 0.55, 0.33]}[tier]
        teleop_route = rng.choices(TELEOP_ROUTES, weights=route_p, k=1)[0]
        teams[key] = {
            "tier": tier,
            "auto_score": auto_score,
            "auto_hit": auto_hit,
            "auto_route": rng.choices(AUTO_ROUTES, weights=[0.42, 0.28, 0.18, 0.12], k=1)[0],
            "teleop_score": teleop_score,
            "teleop_hit": teleop_hit,
            "near_hit": near_hit,
            "far_hit": far_hit,
            "cycles": cycles,
            "defense": defense,
            "speed": speed,
            "stability": stability,
            "foul": foul,
            "large_ball": large_ball,
            "drivetrain": rng.choices(DRIVETRAINS, weights=[0.52, 0.28, 0.10, 0.10], k=1)[0],
        }

    return {
        "_meta": {
            "purpose": "比赛日模拟填报用的 40 队能力表（t2 / filler）。非真实队伍情报，纯模拟数据。",
            "generated_by": "scripts/test_matchday_fill.py --build-abilities",
            "seed": ABILITY_SEED,
            "ability_seed": {"formula": "sha256(team_key + '|' + match_label) → random.Random", "noise": "+-8% 乘性抖动"},
            "my_team_key": MY_TEAM_KEY,
            "tier_counts": {
                "strong": sum(1 for t in teams.values() if t["tier"] == "strong"),
                "mid": sum(1 for t in teams.values() if t["tier"] == "mid"),
                "weak": sum(1 for t in teams.values() if t["tier"] == "weak"),
                "mid_upper": sum(1 for t in teams.values() if t["tier"] == "mid_upper"),
            },
            "fields": {
                "tier": "strong / mid / weak / mid_upper(19725)",
                "auto_score": "自动阶段估计得分（0–500，与 forms teleop_score 同单位口径的数字感）",
                "auto_hit": "自动命中率 0–1",
                "auto_route": "自动路线偏好：flower_first / hive_first / garden_sweep / straight",
                "teleop_score": "手动阶段估计得分（0–500）",
                "teleop_hit": "手动总命中率 0–1",
                "near_hit": "近端命中率 0–1",
                "far_hit": "远端命中率 0–1",
                "cycles": "手动循环数 0–20",
                "defense": "防守强度 1–5",
                "speed": "速度 1–5",
                "stability": "稳定性 0–1（越高越少故障/卡球/掉球）",
                "foul": "犯规倾向 0–1",
                "large_ball": "是否做/投大球（NECTAR）",
                "drivetrain": "底盘：mecanum / swerve / x_drive / tank",
            },
            "field_geometry": {
                "desc": "坐标一律 0–1 归一化（D-088）；红方 x≈0.08 侧出发，蓝方 x≈0.92 侧出发",
                "start_red": FIELD["start_red"],
                "start_blue": FIELD["start_blue"],
                "hive_gap": FIELD["hive_gap"],
                "hive_red": FIELD["hive_red"],
                "hive_blue": FIELD["hive_blue"],
                "flowers": FIELD["flowers"],
                "loading_top": FIELD["loading_top"],
                "loading_bottom": FIELD["loading_bottom"],
                "garden_lanes": FIELD["garden_lanes"],
            },
        },
        "teams": teams,
    }


def ability_for(abilities: dict[str, Any], team_key: str) -> dict[str, Any]:
    teams = abilities.get("teams") or {}
    if team_key in teams:
        return teams[team_key]
    # 兜底：赛程里出现能力表没有的队号时，给一个「中档」临时画像，不让填报卡死
    return {
        "tier": "mid",
        "auto_score": 16,
        "auto_hit": 0.40,
        "auto_route": "hive_first",
        "teleop_score": 55,
        "teleop_hit": 0.38,
        "near_hit": 0.50,
        "far_hit": 0.22,
        "cycles": 6,
        "defense": 3,
        "speed": 3,
        "stability": 0.70,
        "foul": 0.15,
        "large_ball": False,
        "drivetrain": "mecanum",
    }


# =============================================================== payload 生成
def match_rng(team_key: str, match_label: str) -> random.Random:
    """(team_key, match_label) 作种子：同一队同一场永远生成同一份答卷，跨场只变一点点。"""
    import hashlib

    digest = hashlib.sha256(f"{team_key}|{match_label}".encode("utf-8")).hexdigest()
    return random.Random(int(digest[:16], 16))


def _jitter(rng: random.Random, value: float, pct: float = 0.08, lo: float = 0.0, hi: float = 1.0) -> float:
    spread = value * pct
    return max(lo, min(hi, value + rng.uniform(-spread, spread)))


def _round5(value: float) -> int:
    """命中率/得分按 5 的步长（forms.json step=5/5）。"""
    return int(max(0, min(100, round(value / 5.0) * 5)))


def _pt(point: tuple[float, float], rng: random.Random, spread: float = 0.02) -> list[float]:
    x = max(0.0, min(1.0, point[0] + rng.uniform(-spread, spread)))
    y = max(0.0, min(1.0, point[1] + rng.uniform(-spread, spread)))
    return [round(x, 3), round(y, 3)]


def _home(slot: str) -> tuple[float, float]:
    return FIELD["start_red"] if slot.startswith("红") else FIELD["start_blue"]


def _hive_near(slot: str) -> tuple[float, float]:
    return FIELD["hive_red"] if slot.startswith("红") else FIELD["hive_blue"]


def _path_list(points: list[tuple[float, float]]) -> list[dict[str, list[list[float]]]]:
    """path_list 契约形状：[{"points": [[x,y], ...]}]（每条路径一个对象）。"""
    return [{"points": [[float(x), float(y)] for x, y in points]}]


def _tap_dots(points: list[tuple[float, float]]) -> dict[str, list[list[float]]]:
    """tap_dots 契约形状：{"points": [[x,y], ...]}。"""
    return {"points": [[float(x), float(y)] for x, y in points]}


def auto_route_points(route: str, slot: str, rng: random.Random) -> list[list[float]]:
    """自动路线：出发点 → HIVE 前 → 花朵 → HIVE 后 → 起始区；一条 ≤20 点。"""
    home = _home(slot)
    hive = _hive_near(slot)
    flowers = FIELD["flowers"]
    # 挑离本侧近的两朵花
    near_flowers = sorted(flowers, key=lambda p: abs(p[0] - home[0]))[:2]
    if route == "flower_first":
        waypoints = [home, near_flowers[0], hive, near_flowers[1], home]
    elif route == "hive_first":
        waypoints = [home, hive, near_flowers[0], hive, home]
    elif route == "garden_sweep":
        waypoints = [home, FIELD["garden_lanes"][0], hive, near_flowers[1], home]
    else:  # straight：直上直下
        waypoints = [home, hive, home]

    pts: list[list[float]] = []
    for idx, wp in enumerate(waypoints):
        if idx and idx < len(waypoints) - 1:
            prev = waypoints[idx - 1]
            # 免费插一个中间点，让路线看起来是「一路上经过的点」
            mid = ((prev[0] + wp[0]) / 2, (prev[1] + wp[1]) / 2)
            pts.append(_pt(mid, rng, spread=0.03))
        pts.append(_pt(wp, rng, spread=0.025))
    if len(pts) > 20:
        pts = pts[:20]
    return pts


def teleop_paths(ability: dict[str, Any], slot: str, rng: random.Random) -> list[dict[str, list[list[float]]]]:
    """手动路径：最多 5 条、每条 ≤5 点。"""
    home = _home(slot)
    hive = _hive_near(slot)
    flowers = FIELD["flowers"]
    near_flowers = sorted(flowers, key=lambda p: abs(p[0] - home[0]))[:2]
    route = ability.get("_match_route") or "through_hive"

    loops: list[list[tuple[float, float]]] = []
    if route in ("through_hive", "both"):
        loops.append([home, FIELD["hive_gap"], near_flowers[0], FIELD["hive_gap"], home])
    if route in ("side_path", "both"):
        lane = FIELD["garden_lanes"][0] if slot.startswith("红") else FIELD["garden_lanes"][1]
        loops.append([home, lane, near_flowers[1], lane, home])
    if not loops:
        loops.append([home, hive, near_flowers[0], home])

    count = min(len(loops) + (1 if rng.random() < 0.25 else 0), 3)
    out: list[dict[str, list[list[float]]]] = []
    for points in loops:
        pts = [_pt(p, rng, spread=0.03) for p in points][:5]
        out.append({"points": [[float(x), float(y)] for x, y in pts]})
        if len(out) >= count:
            break
    return out


def zone_dots(ability: dict[str, Any], rng: random.Random, *, kind: str) -> dict[str, list[list[float]]]:
    """热区打点：小球贴花、大球贴 HIVE、防守贴中场。"""
    if kind == "pollen":
        base_pool = FIELD["flowers"]
        count = max(1, min(10, 2 + int(round(ability["cycles"] / 4)) + rng.choice([0, 1, 2])))
    elif kind == "nectar":
        base_pool = [_hive_near("红1"), _hive_near("蓝1"), FIELD["hive_gap"]]
        count = max(1, min(10, 1 + int(round(ability["cycles"] / 6)) + rng.choice([0, 1])))
    else:  # defense
        base_pool = [FIELD["hive_gap"], FIELD["garden_lanes"][0], FIELD["garden_lanes"][1]]
        count = max(1, min(10, 1 + int(round(ability["defense"] / 2)) + rng.choice([0, 1, 2])))

    pts: list[tuple[float, float]] = []
    for _ in range(count):
        anchor = rng.choice(base_pool)
        pts.append((anchor[0] + rng.uniform(-0.09, 0.09), anchor[1] + rng.uniform(-0.09, 0.09)))
    clamped = [(max(0.0, min(1.0, x)), max(0.0, min(1.0, y))) for x, y in pts]
    return _tap_dots([(round(x, 3), round(y, 3)) for x, y in clamped])


def pick_collision_effect(ability: dict[str, Any], rng: random.Random) -> list[str]:
    """耐撞性多选。稳定性低 → 偏航/掉球/翻车；防守高的队被撞也「没事」。"""
    stability = ability["stability"]
    foul = ability["foul"]
    roll = rng.random()
    if stability > 0.84:
        return ["fine"]
    if stability < 0.45:
        return ["yaw", "drop"] if roll < 0.6 else ["yaw", "drop", "tip_over"]
    if stability < 0.62:
        return ["yaw"] if roll < 0.55 else ["drop"]
    if foul > 0.28:
        return ["not_hit"] if roll < 0.5 else ["fine"]
    return ["fine"] if roll < 0.62 else ["yaw"]


def pick_score_focus(ability: dict[str, Any], rng: random.Random) -> str:
    if ability["large_ball"] and rng.random() < 0.45:
        return "hive_tip"
    if ability["cycles"] >= 8 and ability["teleop_hit"] >= 0.5:
        return "flower"
    if ability["defense"] >= 4 and rng.random() < 0.5:
        return "garden"
    return "balanced"


def pick_summary(ability: dict[str, Any], rng: random.Random, *, ball_types: str) -> str:
    """自由备注 ≤300 字：按能力画像说人话，不写空话。"""
    parts: list[str] = []
    if ability["auto_hit"] >= 0.55:
        parts.append("自动两球起步、能 PARK")
    elif ability["auto_hit"] >= 0.30:
        parts.append("自动能中一球，PARK 看情况")
    else:
        parts.append("自动基本只有 PARK 或走位")

    route_text = {
        "through_hive": "手动主循环穿篮缝",
        "side_path": "手动主循环走旁，绕开 HIVE",
        "both": "手动两种路线都走",
        "unclear": "路线看不清",
    }.get(ability.get("_match_route") or "", "手动路线一般")
    parts.append(f"{route_text}，约 {ability['cycles']} 圈")

    if ability["far_hit"] >= 0.42:
        parts.append("远端也能打")
    elif ability["far_hit"] >= 0.20:
        parts.append("远端命中一般")
    else:
        parts.append("远端基本不敢投")

    if ball_types in ("large", "both"):
        parts.append("大球敢上手")
    else:
        parts.append("只做小球")

    if ability["stability"] < 0.5:
        parts.append("中途卡过一次球")
    if ability["foul"] > 0.3:
        parts.append("对抗时动作偏大")
    if ability["defense"] >= 4:
        parts.append("防守确实硬，会贴人")
    if ability["speed"] >= 4:
        parts.append("速度看着快")

    text = "；".join(parts) + "。"
    return text[:300]


def build_payload(
    ability: dict[str, Any],
    *,
    team_key: str,
    match_label: str,
    slot: str,
    all_fields: bool = False,
) -> dict[str, Any]:
    """按 forms.json（config_ver 0.2.0）的 33 个字段生成一份完整 on_field payload。

    - 逐场噪声由 (team_key, match_label) 决定，同队多场结果大致稳定；
    - hidden_when 联动（ball_types → 小球/大球那几题）按前端同样的规则省略，
      ``all_fields=True`` 时强制 33 个字段全部出现（压测用）；
    - 绝不写 null、绝不写「未观察」字段（D-009）。
    """
    rng = match_rng(team_key, match_label)
    slot_factor = 1.0
    ability = dict(ability)
    ability["_match_route"] = ability.get("_match_route") or rng.choices(
        TELEOP_ROUTES, weights=[0.45, 0.30, 0.25], k=1
    )[0]
    if ability.get("tier") in ("strong", "mid_upper"):
        slot_factor = 1.06
    elif ability.get("tier") == "weak":
        slot_factor = 0.94

    # ---- 本场实际表现（能力 + 小噪声 + 稳定性影响）
    auto_hit = _jitter(rng, ability["auto_hit"], 0.10, 0.0, 0.97)
    teleop_hit = _jitter(rng, ability["teleop_hit"], 0.10, 0.0, 0.97) * slot_factor
    teleop_hit = min(0.97, teleop_hit)
    near_hit = _jitter(rng, ability["near_hit"], 0.09, 0.0, 0.98)
    far_hit = _jitter(rng, ability["far_hit"], 0.14, 0.0, 0.95)
    cycles = ability["cycles"]
    if rng.random() > ability["stability"] * 0.92:
        cycles = max(0, cycles - rng.randint(1, 3))  # 稳定性差的队这一场少跑几圈
    teleop_score = int(round(_jitter(rng, ability["teleop_score"], 0.12, 0, 500)))
    teleop_score = int(min(500, round(teleop_score / 5.0) * 5))

    payload: dict[str, Any] = {}

    # ---- 自动阶段
    payload["auto_paths"] = _path_list(
        [(p[0], p[1]) for p in auto_route_points(ability["auto_route"], slot, rng)]
    )
    payload["auto_park"] = bool(rng.random() < (0.35 + ability["stability"] * 0.6))
    auto_attempts = max(0, min(30, int(round(2 + auto_hit * 8 + rng.gauss(0, 1.1)))))
    payload["auto_shot_attempts"] = auto_attempts
    auto_balls = max(0, min(auto_attempts, int(round(auto_attempts * auto_hit))))
    payload["auto_balls"] = auto_balls
    payload["auto_tips"] = 0 if rng.random() < 0.72 else min(20, rng.choice([1, 1, 2]))

    # ---- 手动阶段（HIVE TIP / PARK）
    tips_p = 0.18 + ability["stability"] * 0.32
    payload["teleop_tips"] = 0
    if rng.random() < tips_p:
        payload["teleop_tips"] = min(20, rng.choice([1, 1, 1, 2, 2, 3]))
    payload["teleop_park"] = bool(rng.random() < (0.42 + ability["stability"] * 0.55))

    # ---- 做球种类（决定小球/大球那几题是否出现）
    can_large = bool(ability["large_ball"] and rng.random() < 0.82)
    payload["can_shoot_large"] = can_large
    if ability["large_ball"]:
        ball_types = "both" if rng.random() < 0.45 else "large"
    else:
        ball_types = "small"
    payload["ball_types"] = ball_types

    if all_fields or ball_types in ("small", "both"):
        payload["pollen_zone_dots"] = zone_dots(ability, rng, kind="pollen")
    if all_fields or ball_types in ("large", "both"):
        payload["nectar_zone_dots"] = zone_dots(ability, rng, kind="nectar")

    if all_fields or ball_types in ("small", "both"):
        payload["pollen_accuracy"] = _round5(min(100.0, teleop_hit * 100 * rng.uniform(0.92, 1.10)))
    if all_fields or ball_types in ("large", "both"):
        payload["nectar_accuracy"] = _round5(min(100.0, near_hit * 100 * rng.uniform(0.80, 1.0)))
    payload["total_accuracy"] = _round5(teleop_hit * 100)

    payload["score_focus"] = pick_score_focus(ability, rng)
    payload["collision_effect"] = pick_collision_effect(ability, rng)
    payload["interference_score"] = max(
        1, min(5, int(round(1 + ability["stability"] * 3.2 + rng.uniform(-0.7, 0.7))))
    )
    payload["defense_points"] = zone_dots(ability, rng, kind="defense")
    payload["teleop_score"] = teleop_score
    payload["defense_rating"] = max(1, min(5, ability["defense"] + rng.choice([-1, 0, 0, 0, 1])))
    payload["speed_rating"] = max(1, min(5, ability["speed"] + rng.choice([-1, 0, 0, 0, 1])))
    payload["ball_jam"] = bool(rng.random() < (1 - ability["stability"]) * 0.55)
    payload["fault_observed"] = bool(rng.random() < (1 - ability["stability"]) * 0.42)
    payload["flower_owned"] = bool(
        rng.random() < 0.28 + ability["cycles"] / 26.0 + (0.1 if ability["teleop_hit"] > 0.5 else 0)
    )
    payload["can_push_garden"] = bool(
        rng.random() < 0.20 + ability["defense"] / 12.0 + ability["foul"] * 0.35
    )

    # ---- 更多（可选）
    payload["teleop_route"] = ability["_match_route"]
    payload["teleop_paths"] = teleop_paths(ability, slot, rng)
    payload["teleop_cycles"] = max(0, min(20, cycles))
    payload["last_minute_flowers"] = max(0, min(4, int(round(ability["cycles"] / 4.5 + rng.uniform(-0.7, 0.7)))))
    payload["near_accuracy"] = _round5(near_hit * 100)
    payload["far_accuracy"] = _round5(far_hit * 100)
    payload["drivetrain"] = ability["drivetrain"]
    payload["summary"] = pick_summary(ability, rng, ball_types=ball_types)
    return payload


# ============================================================ payload 本地自检
#: forms.json 里 on_field 的 33 个字段（离线镜像，仅用于 dry-run 自检；权威仍是 backend/config/forms.json）
def load_form_fields() -> dict[str, dict[str, Any]]:
    raw = json.loads(FORM_CONFIG_FILE.read_text(encoding="utf-8"))
    form = (raw.get("forms") or {}).get("on_field") or {}
    return {f["key"]: f for f in form.get("fields") or []}


def self_check_payload(payload: dict[str, Any], fields: dict[str, dict[str, Any]]) -> list[str]:
    """按 forms.json 逐字段核对 key/类型/范围/选项/几何上限。返回问题列表（空 = 通过）。"""
    problems: list[str] = []
    unknown = [k for k in payload if k not in fields]
    if unknown:
        problems.append(f"未知字段：{unknown}")
    if len(fields) and len(payload) > len(fields):
        problems.append("字段数超过表单字段数")

    for key, value in payload.items():
        fdef = fields.get(key)
        if fdef is None:
            continue
        ftype = fdef["type"]
        if value is None:
            problems.append(f"{key}: 不允许 null（D-009）")
            continue
        if ftype == "boolean":
            if not isinstance(value, bool):
                problems.append(f"{key}: 需要 bool，得到 {type(value).__name__}")
        elif ftype == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                problems.append(f"{key}: 需要数字")
                continue
            lo, hi = fdef.get("min"), fdef.get("max")
            if value < 0:
                problems.append(f"{key}: 负数")
            if hi is not None and value > hi:
                problems.append(f"{key}: {value} > max {hi}")
            if lo is not None and value < lo:
                problems.append(f"{key}: {value} < min {lo}")
        elif ftype == "single_choice":
            allowed = {o["key"] for o in fdef.get("options") or []}
            if value not in allowed:
                problems.append(f"{key}: {value!r} 不在 {sorted(allowed)}")
        elif ftype == "multi_choice":
            allowed = {o["key"] for o in fdef.get("options") or []}
            if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
                problems.append(f"{key}: 需要选项 key 数组")
            else:
                bad = [i for i in value if i not in allowed]
                if bad:
                    problems.append(f"{key}: 有非法选项 {bad}")
                if len(set(value)) != len(value):
                    problems.append(f"{key}: 选项重复")
        elif ftype == "text":
            if not isinstance(value, str):
                problems.append(f"{key}: 需要文本")
            elif fdef.get("max_length") and len(value) > fdef["max_length"]:
                problems.append(f"{key}: 文本 {len(value)} 字超过 {fdef['max_length']}")
        elif ftype == "path_list":
            problems += _check_path_list(key, value, fdef)
        elif ftype == "tap_dots":
            problems += _check_tap_dots(key, value, fdef)
    return problems


def _check_point(key: str, point: Any) -> str | None:
    if not (isinstance(point, (list, tuple)) and len(point) == 2):
        return f"{key}: 坐标不是 [x,y]：{point!r}"
    for comp in point:
        if isinstance(comp, bool) or not isinstance(comp, (int, float)):
            return f"{key}: 坐标分量不是数字：{point!r}"
        if not (0.0 <= float(comp) <= 1.0):
            return f"{key}: 坐标出 0–1：{point!r}"
    return None


def _check_path_list(key: str, value: Any, fdef: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if not isinstance(value, list):
        return [f"{key}: 需要路径数组"]
    if not value:
        return [f"{key}: 空路径数组（不该出现，未观察应整条省略）"]
    allow_multi = bool(fdef.get("allow_multiple_paths", False))
    max_paths = fdef.get("max_paths")
    max_points = fdef.get("max_points_per_path")
    if not allow_multi and len(value) > 1:
        problems.append(f"{key}: 只允许 1 条路径，得到 {len(value)} 条")
    if max_paths and len(value) > max_paths:
        problems.append(f"{key}: 路径数 {len(value)} > {max_paths}")
    for idx, entry in enumerate(value, 1):
        if not isinstance(entry, dict) or "points" not in entry:
            problems.append(f"{key} 第 {idx} 条：需要 {{\"points\": [[x,y],...]}}")
            continue
        points = entry["points"]
        if not isinstance(points, list) or not points:
            problems.append(f"{key} 第 {idx} 条：points 必须是非空数组")
            continue
        if max_points and len(points) > max_points:
            problems.append(f"{key} 第 {idx} 条：{len(points)} 点 > {max_points}")
        for point in points:
            err = _check_point(key, point)
            if err:
                problems.append(err)
                break
    return problems


def _check_tap_dots(key: str, value: Any, fdef: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if not isinstance(value, dict) or "points" not in value:
        return [f"{key}: 需要 {{\"points\": [[x,y],...]}}"]
    points = value["points"]
    if not isinstance(points, list) or not points:
        return [f"{key}: points 必须是非空数组"]
    max_points = fdef.get("max_points")
    if max_points and len(points) > max_points:
        problems.append(f"{key}: {len(points)} 点 > {max_points}")
    for point in points:
        err = _check_point(key, point)
        if err:
            problems.append(err)
            break
    return problems


# ============================================================ 赛程 / 记录查询
def fetch_schedule(api: Api) -> dict[str, dict[str, Any]]:
    """从服务端读赛程：{match_label: {red_1, red_2, blue_1, blue_2, scheduled_at, status}}。"""
    status, body = api.get("/api/matches?limit=500")
    if status != 200 or not isinstance(body, dict):
        log_line("schedule_fetch_failed", status=status, body=str(body)[:300])
        return {}
    out: dict[str, dict[str, Any]] = {}
    for item in body.get("items") or []:
        label = item.get("match_label")
        if not label:
            continue
        out[str(label)] = item
    return out


def slots_of(match: dict[str, Any]) -> list[tuple[str, str]]:
    """这场比赛的四个位置 → [(位置, 队号)]，空位跳过。"""
    pairs = (("红1", "red_1"), ("红2", "red_2"), ("蓝1", "blue_1"), ("蓝2", "blue_2"))
    return [(slot, match[key]) for slot, key in pairs if match.get(key)]


def existing_keys(api: Api, match_label: str) -> set[str]:
    """该场已有哪些队号的 on_field 记录（含已作废行——有过记录就不再写，避免抢别人的）。"""
    path = "/api/responses?" + urllib.parse.urlencode(
        {"mode": "all_records", "form_type": "on_field", "match_label": match_label, "limit": 500}
    )
    status, body = api.get(path)
    if status != 200 or not isinstance(body, dict):
        log_line("existing_fetch_failed", match_label=match_label, status=status)
        return set()
    return {str(item.get("team_key")) for item in body.get("items") or [] if item.get("team_key")}


# ================================================================ 填报主逻辑
def submit_one(
    api: Api,
    *,
    match_label: str,
    team_key: str,
    slot: str,
    abilities: dict[str, Any],
    fields: dict[str, dict[str, Any]],
    all_fields: bool,
    dry: bool,
) -> dict[str, Any]:
    """生成 + 提交一条 on_field。返回 {ok, status, id, skipped, problems}。"""
    ability = ability_for(abilities, team_key)
    payload = build_payload(ability, team_key=team_key, match_label=match_label, slot=slot, all_fields=all_fields)
    problems = self_check_payload(payload, fields)
    if problems:
        log_line("payload_self_check_failed", match_label=match_label, team_key=team_key, problems=problems)
        return {"ok": False, "stage": "self_check", "problems": problems, "payload": payload}

    body = {
        "form_type": "on_field",
        "team_key": team_key,
        "match_label": match_label,
        "submitter": SUBMITTER,
        "payload": payload,
    }
    if dry:
        return {"ok": True, "stage": "dry", "status": 0, "payload": payload, "problems": []}

    status, resp = api.post("/api/responses", body)
    ok = status in (200, 201)
    if not ok:
        log_line(
            "submit_failed",
            match_label=match_label,
            team_key=team_key,
            status=status,
            body=json.dumps(resp, ensure_ascii=False)[:400],
        )
        return {"ok": False, "stage": "post", "status": status, "resp": resp, "payload": payload}

    resp_id = (resp or {}).get("id")
    log_line(
        "submit_ok",
        match_label=match_label,
        team_key=team_key,
        status=status,
        id=resp_id,
        mode=(resp or {}).get("mode"),
        flagged=(resp or {}).get("flagged"),
        fields=len(payload),
    )
    return {"ok": True, "stage": "post", "status": status, "id": resp_id, "resp": resp, "payload": payload}


def run_pass(
    api: Api,
    *,
    abilities: dict[str, Any],
    fields: dict[str, dict[str, Any]],
    now: datetime,
    dry: bool,
    all_fields: bool,
    schedule: dict[str, dict[str, Any]],
    state: dict[str, Any],
) -> None:
    """跑一轮：把所有「已结束且未超截止」的场次里缺的队补上。"""
    for row in schedule_rows(schedule):
        label = row["match_label"]
        if now < row["end"]:
            continue  # 还没打完，不填
        if now > FILL_DEADLINE:
            continue
        if state["matches"].get(label, {}).get("done") and not dry:
            continue
        match = schedule.get(label)
        if not match:
            state["matches"].setdefault(label, {})["note"] = "赛程里没有这场"
            continue
        slots = slots_of(match)
        if not slots:
            state["matches"].setdefault(label, {})["note"] = "这场四个位置都空"
            continue
        have = existing_keys(api, label)
        record = state["matches"].setdefault(label, {"filled": [], "skipped": [], "failed": []})
        for slot, team_key in slots:
            if team_key in have:
                if team_key not in record["skipped"]:
                    record["skipped"].append(team_key)
                    log_line("skip_existing", match_label=label, team_key=team_key, reason="该场该队已有记录")
                continue
            if team_key in record["filled"]:
                continue
            result = submit_one(
                api,
                match_label=label,
                team_key=team_key,
                slot=slot,
                abilities=abilities,
                fields=fields,
                all_fields=all_fields,
                dry=dry,
            )
            if result["ok"]:
                record["filled"].append(team_key)
                have.add(team_key)
            else:
                if team_key not in record["failed"]:
                    record["failed"].append(team_key)
                state["failures"].append(
                    {
                        "match_label": label,
                        "team_key": team_key,
                        "stage": result.get("stage"),
                        "status": result.get("status"),
                        "problems": result.get("problems"),
                        "at": now_local().isoformat(timespec="seconds"),
                    }
                )
        expected = {tk for _, tk in slots}
        got = set(record["filled"]) | set(record["skipped"])
        record["done"] = expected <= got and not record["failed"]
        record["expected"] = sorted(expected)


def progress_snapshot(
    state: dict[str, Any],
    *,
    now: datetime,
    schedule: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """进度：场次/已填/待填/失败。"""
    rows = schedule_rows(schedule)
    filled = sum(len(v.get("filled") or []) for v in state["matches"].values())
    skipped = sum(len(v.get("skipped") or []) for v in state["matches"].values())
    failed = sum(len(v.get("failed") or []) for v in state["matches"].values())
    matches_done = sum(1 for v in state["matches"].values() if v.get("done"))
    started = [r for r in rows if now >= r["end"]]
    total_expected = sum(4 for r in started) if started else 0
    pending_rows = []
    for row in rows:
        if now < row["end"]:
            continue
        rec = state["matches"].get(row["match_label"]) or {}
        if rec.get("done"):
            continue
        match = schedule.get(row["match_label"]) or {}
        expected = {tk for _, tk in slots_of(match)} if match else set()
        got = set(rec.get("filled") or []) | set(rec.get("skipped") or [])
        pending_rows.append(
            {
                "match_label": row["match_label"],
                "ended_at": row["end"].strftime("%H:%M:%S"),
                "missing": sorted(expected - got) or ["(赛程缺这场，无法判断)"],
            }
        )
    return {
        "updated_at": now_local().isoformat(timespec="seconds"),
        "now": now.strftime("%H:%M:%S"),
        "deadline": FILL_DEADLINE.strftime("%Y-%m-%d %H:%M:%S"),
        "schedule_source": "GET /api/matches（服务端赛程为准）",
        "submitter": SUBMITTER,
        "my_team_key": MY_TEAM_KEY,
        "summary": {
            "matches_total": MATCH_COUNT,
            "matches_ended": len(started),
            "matches_done": matches_done,
            "records_filled": filled,
            "records_skipped_existing": skipped,
            "records_failed": failed,
            "records_expected_so_far": total_expected,
            "records_target": MATCH_COUNT * 4,
        },
        "pending": pending_rows[:20],
        "pending_count": len(pending_rows),
        "failures": state["failures"][-30:],
        "relogin_count": state.get("relogin_count", 0),
        "matches": state["matches"],
    }


# ===================================================================== 审计
def run_audit(api: Api) -> dict[str, Any]:
    """核对 160 条、每场 4 队、19725 四场齐全；写 data/test_fill_AUDIT.md。"""
    # 全量拉 on_field（分页）
    items: list[dict[str, Any]] = []
    offset = 0
    while True:
        path = "/api/responses?" + urllib.parse.urlencode(
            {"mode": "all_records", "form_type": "on_field", "limit": 500, "offset": offset}
        )
        status, body = api.get(path)
        if status != 200 or not isinstance(body, dict):
            return {"ok": False, "error": f"GET /api/responses 失败 status={status}"}
        page = body.get("items") or []
        items.extend(page)
        total = int(body.get("total") or 0)
        offset += len(page)
        if not page or offset >= total:
            break

    schedule = fetch_schedule(api)
    rows = schedule_rows(schedule)
    by_match: dict[str, set[str]] = {}
    live: set[tuple[str, str]] = set()
    for item in items:
        label = str(item.get("match_label"))
        team = str(item.get("team_key"))
        by_match.setdefault(label, set()).add(team)
        if not item.get("is_superseded"):
            live.add((label, team))

    per_match = []
    missing_total = 0
    for row in rows:
        label = row["match_label"]
        match = schedule.get(label) or {}
        expected = sorted({tk for _, tk in slots_of(match)}) if match else []
        have = sorted(by_match.get(label, set()))
        missing = sorted(set(expected) - set(have))
        missing_total += len(missing)
        per_match.append(
            {
                "match_label": label,
                "ended_at": row["end"].strftime("%H:%M:%S"),
                "expected": expected,
                "have": have,
                "missing": missing,
                "ok": len(missing) == 0 and len(have) >= 4,
            }
        )

    # 本提交人（测试人）自己的记录：160 条的计数口径以 submitter 为准，
    # 其他 agent/真人的合法记录不计入我方目标，也不参与下面的 payload 自检。
    mine = [it for it in items if str(it.get("submitter")) == SUBMITTER]
    mine_live = [it for it in mine if not it.get("is_superseded")]
    mine_by_match: dict[str, set[str]] = {}
    for item in mine_live:
        mine_by_match.setdefault(str(item.get("match_label")), set()).add(str(item.get("team_key")))
    mine_missing_total = 0
    for row in rows:
        label = row["match_label"]
        match = schedule.get(label) or {}
        expected = {tk for _, tk in slots_of(match)} if match else set()
        mine_missing_total += len(expected - mine_by_match.get(label, set()))

    # 时效（验收：每场结束后 5 分钟内完成）：用**服务端** created_at - 该场结束时刻
    end_by_label = {r["match_label"]: r["end"] for r in rows}
    sla_all: list[tuple[float, str, str]] = []
    for item in mine_live:
        created = _parse_scheduled_at(item.get("created_at"))
        ended = end_by_label.get(str(item.get("match_label")))
        if created and ended:
            sla_all.append(
                ((created - ended).total_seconds(), str(item.get("match_label")), str(item.get("team_key")))
            )
    sla_all.sort()
    sla = {
        "records_timed": len(sla_all),
        "min_seconds": round(sla_all[0][0], 1) if sla_all else None,
        "max_seconds": round(sla_all[-1][0], 1) if sla_all else None,
        "avg_seconds": round(sum(d for d, _, _ in sla_all) / len(sla_all), 1) if sla_all else None,
        "over_window": [f"{lab}/{tk} +{d:.0f}s" for d, lab, tk in sla_all if d > 300],
        "early": [f"{lab}/{tk} {d:.0f}s" for d, lab, tk in sla_all if d < 0],
        "worst5": [f"{lab}/{tk} +{d:.1f}s" for d, lab, tk in sla_all[-5:]][::-1],
    }

    my_rows = [(label, team) for (label, team) in sorted(live) if team == MY_TEAM_KEY]
    my_expected = [r["match_label"] for r in rows if MY_TEAM_KEY in {tk for _, tk in slots_of(schedule.get(r["match_label"]) or {})}]
    my_missing = [label for label in my_expected if (label, MY_TEAM_KEY) not in live]
    problems: list[str] = []
    total_records = len(items)
    mine_count = len(mine_live)
    if missing_total:
        problems.append(f"{missing_total} 条（场次, 队伍）组合没有记录")
    if mine_missing_total:
        problems.append(f"本提交人（{SUBMITTER}）缺 {mine_missing_total} 条（场次, 队伍）组合")
    if mine_count < MATCH_COUNT * 4:
        problems.append(f"本提交人（{SUBMITTER}）记录 {mine_count} < {MATCH_COUNT * 4}")
    if my_missing:
        problems.append(f"我方 19725 缺场次：{my_missing}")
    if sla["over_window"]:
        problems.append(f"{len(sla['over_window'])} 条超过「赛后 5 分钟」窗口：{sla['over_window'][:5]}")
    if sla["early"]:
        problems.append(f"{len(sla['early'])} 条在开赛结束前就填报了：{sla['early'][:5]}")
    if total_records < MATCH_COUNT * 4:
        problems.append(f"on_field 总记录 {total_records} < 160")

    report = {
        "ok": not problems,
        "checked_at": now_local().isoformat(timespec="seconds"),
        "total_on_field_records": total_records,
        "mine_records": mine_count,
        "foreign_records": total_records - len(mine),
        "target_records": MATCH_COUNT * 4,
        "matches": MATCH_COUNT,
        "per_match": per_match,
        "my_team": {"team_key": MY_TEAM_KEY, "expected": my_expected, "live": [l for l, _ in my_rows], "missing": my_missing},
        "sla": sla,
        "problems": problems,
        "flags": {},
    }

    # flagged 统计
    path = "/api/responses?" + urllib.parse.urlencode(
        {"mode": "all_records", "form_type": "on_field", "flagged": "true", "limit": 500}
    )
    status, body = api.get(path)
    if status == 200 and isinstance(body, dict):
        report["flags"]["flagged_count"] = int(body.get("total") or 0)

    # payload 自检（只查本提交人自己写的记录；别人的合法记录不应让本任务判负）
    fields = load_form_fields()
    bad: list[str] = []
    for item in mine:
        pl = item.get("payload") or {}
        probs = self_check_payload(pl, fields)
        if probs:
            bad.append(f"{item.get('match_label')}/{item.get('team_key')}: {'; '.join(probs[:3])}")
    report["payload_problems"] = bad[:20]
    report["payload_problem_count"] = len(bad)
    if bad:
        problems.append(f"{len(bad)} 条 payload 字段不合法（见 payload_problems）")
        report["ok"] = False

    write_audit_md(report)
    return report


def write_audit_md(report: dict[str, Any]) -> None:
    lines: list[str] = []
    lines.append("# 比赛日模拟填报 · 收尾核对（t2 / filler）")
    lines.append("")
    lines.append(f"- 核对时刻：{report['checked_at']}")
    lines.append(f"- 提交人：`{SUBMITTER}`（公共口令登录，服务端不绑定队员身份）")
    lines.append(f"- 时间表：Q1 20:02 起每 150 秒一场，共 {report['matches']} 场；末场 Q40 21:39:30–21:42；填报截止 21:47")
    lines.append(f"- 目标：{report['matches']} 场 × 4 队 = {report['target_records']} 条 on_field")
    lines.append("")
    lines.append("## 结论")
    lines.append("")
    lines.append(f"- 本提交人（`{SUBMITTER}`）记录：**{report.get('mine_records', 0)} / {report['target_records']}**")
    lines.append(f"- on_field 全库记录数：{report['total_on_field_records']}（其中他人记录 {report.get('foreign_records', 0)} 条，合法共存）")
    if report["flags"].get("flagged_count") is not None:
        lines.append(f"- 被标黄（flagged）的记录：{report['flags']['flagged_count']} 条（越界只标黄不拒绝，D-063）")
    lines.append(f"- payload 字段自检不合法：{report['payload_problem_count']} 条")
    if report["ok"]:
        lines.append("- **核对通过**：每场 4 队齐全，我方 19725 四场齐全，字段全部合法。")
    else:
        lines.append("- **核对未通过**：")
        for problem in report["problems"]:
            lines.append(f"  - {problem}")
    lines.append("")
    lines.append("## 时效（验收：每场结束后 5 分钟内）")
    lines.append("")
    sla = report.get("sla") or {}
    if sla.get("records_timed"):
        lines.append(f"- 统计口径：服务端 `created_at` 减去该场结束时刻（结束时刻 = 下一场开始）")
        lines.append(f"- 覆盖 {sla['records_timed']} 条：最快 **{sla['min_seconds']}s**、最慢 **{sla['max_seconds']}s**、平均 **{sla['avg_seconds']}s**")
        lines.append(f"- 超过 300s 的：{len(sla['over_window'])} 条" + (f"（{', '.join(sla['over_window'][:5])}）" if sla["over_window"] else ""))
        lines.append(f"- 在比赛结束前抢填的：{len(sla['early'])} 条" + (f"（{', '.join(sla['early'][:5])}）" if sla["early"] else ""))
        if sla.get("worst5"):
            lines.append(f"- 最慢 5 条：{'; '.join(sla['worst5'])}")
    else:
        lines.append("- 无法统计（记录里没有可解析的 `created_at`）")
    lines.append("")
    lines.append("## 我方（19725）")
    lines.append("")
    my = report["my_team"]
    lines.append(f"- 应打：{', '.join(my['expected']) or '(无)'}")
    lines.append(f"- 已有：{', '.join(my['live']) or '(无)'}")
    lines.append(f"- 缺：{', '.join(my['missing']) or '无'}")
    lines.append("")
    lines.append("## 逐场核对")
    lines.append("")
    lines.append("| 场次 | 结束 | 应有队号 | 已有 | 缺 | 判定 |")
    lines.append("|---|---|---|---|---|---|")
    for row in report["per_match"]:
        verdict = "OK" if row["ok"] else "缺"
        lines.append(
            f"| {row['match_label']} | {row['ended_at']} | {', '.join(row['expected']) or '—'} | "
            f"{', '.join(row['have']) or '—'} | {', '.join(row['missing']) or '—'} | {verdict} |"
        )
    lines.append("")
    if report.get("payload_problems"):
        lines.append("## payload 问题（前 20 条）")
        lines.append("")
        for problem in report["payload_problems"]:
            lines.append(f"- {problem}")
        lines.append("")
    lines.append("## 边界自查")
    lines.append("")
    lines.append("- 只提交 `form_type=on_field`；未写 off_field、未写 team_pick。")
    lines.append("- payload 不写 null、不写未观察字段（D-009）；形状按契约：path_list=`[{\"points\":[[x,y]...]}]`、tap_dots=`{\"points\":[[x,y]...]}`。")
    lines.append("- 未改 backend/frontend；未 git commit。")
    AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
    AUDIT_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[audit] wrote {AUDIT_FILE}")


# ===================================================================== 命令行
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="比赛日 on_field 模拟填报器（t2）")
    parser.add_argument("--base", default=DEFAULT_BASE, help="后端地址")
    parser.add_argument("--build-abilities", action="store_true", help="生成 data/test_abilities.json 后退出")
    parser.add_argument("--dry-run", action="store_true", help="只做本地自检，不发 POST")
    parser.add_argument("--post", action="store_true", help="与 --dry-run 连用：自检后仍真发")
    parser.add_argument("--samples", type=int, default=4, help="--dry-run 自检几条")
    parser.add_argument("--match", default="Q1", help="--dry-run 用哪一场（默认 Q1）")
    parser.add_argument("--once", action="store_true", help="只跑一轮（补所有已结束的场次）")
    parser.add_argument("--loop", action="store_true", help="常驻循环直到 21:47")
    parser.add_argument("--audit", action="store_true", help="只做收尾核对并写 AUDIT.md")
    parser.add_argument("--all-fields", action="store_true", help="强制 33 字段全出（压测用）")
    parser.add_argument("--until", default=None, help="--loop 的结束时刻，默认 2026-12-12 21:47:00")
    args = parser.parse_args(argv)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fields = load_form_fields()
    if not fields:
        print("FATAL: 读不到 backend/config/forms.json 的 on_field 字段", file=sys.stderr)
        return 2
    print(f"[init] on_field 字段数 = {len(fields)}（backend/config/forms.json）", flush=True)

    api = Api(args.base)
    if not api.login():
        print(f"FATAL: 无法登录 {args.base}（口令 {LOGIN_PASSWORD}）", file=sys.stderr)
        return 2

    # ---- 能力表
    if args.build_abilities:
        status, body = api.get("/api/teams?limit=500")
        if status != 200 or not isinstance(body, dict):
            print(f"FATAL: GET /api/teams 失败 status={status}", file=sys.stderr)
            return 2
        keys = sorted({str(t["team_key"]) for t in body.get("items") or []})
        abilities = build_abilities(keys)
        write_json(ABILITIES_FILE, abilities)
        counts = abilities["_meta"]["tier_counts"]
        print(f"[abilities] wrote {ABILITIES_FILE} teams={len(keys)} tiers={counts}", flush=True)
        return 0

    if not ABILITIES_FILE.exists():
        print(f"FATAL: {ABILITIES_FILE} 不存在，先跑 --build-abilities", file=sys.stderr)
        return 2
    abilities = json.loads(ABILITIES_FILE.read_text(encoding="utf-8"))
    print(f"[init] 能力表 {len(abilities.get('teams') or {})} 队", flush=True)

    # ---- 审计模式
    if args.audit:
        report = run_audit(api)
        print(json.dumps({k: v for k, v in report.items() if k != "per_match"}, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

    # ---- dry-run：本地自检 N 条（可选真发）
    if args.dry_run:
        schedule = fetch_schedule(api)
        match = schedule.get(args.match)
        if match:
            slots = slots_of(match)
            source = f"服务端赛程 {args.match}"
        else:
            slots = [("红1", MY_TEAM_KEY), ("红2", "10009"), ("蓝1", "10019"), ("蓝2", "10029")]
            source = f"赛程里没有 {args.match}，用兜底队号"
        print(f"[dry-run] 样例来源：{source}，共 {len(slots)} 队；真发={args.post}", flush=True)
        ok_count = 0
        have = existing_keys(api, args.match) if args.post else set()
        if have:
            print(f"[dry-run] {args.match} 已有记录的队号：{sorted(have)}（这些会跳过）", flush=True)
        for idx, (slot, team_key) in enumerate(slots[: args.samples]):
            if team_key in have:
                print(f"  [{idx + 1}] {args.match} {slot} {team_key}: SKIP（已有记录）", flush=True)
                ok_count += 1
                continue
            result = submit_one(
                api,
                match_label=args.match,
                team_key=team_key,
                slot=slot,
                abilities=abilities,
                fields=fields,
                all_fields=args.all_fields,
                dry=not args.post,
            )
            status_text = "SELF_CHECK_FAIL" if not result["ok"] else f"OK({len(result['payload'])} 字段) status={result['status']}"
            print(f"  [{idx + 1}] {args.match} {slot} {team_key}: {status_text}", flush=True)
            if result["ok"]:
                ok_count += 1
                if idx == 0:
                    print("  样例 payload（第 1 条）:", flush=True)
                    print(json.dumps(result["payload"], ensure_ascii=False, indent=2), flush=True)
            else:
                print(json.dumps(result.get("problems"), ensure_ascii=False, indent=2), flush=True)
        print(f"[dry-run] 通过 {ok_count}/{min(len(slots), args.samples)}", flush=True)
        return 0 if ok_count == min(len(slots), args.samples) else 1

    # ---- 正常填报
    until = FILL_DEADLINE
    if args.until:
        until = datetime.strptime(args.until, "%Y-%m-%d %H:%M:%S")

    state: dict[str, Any] = {"matches": {}, "failures": [], "relogin_count": 0}
    if PROGRESS_FILE.exists():
        try:
            previous = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
            state["matches"] = previous.get("matches") or {}
            state["failures"] = previous.get("failures") or []
        except (json.JSONDecodeError, OSError):
            pass

    last_progress = 0.0
    print(f"[run] 开始：now={now_local():%H:%M:%S} until={until:%H:%M:%S} loop={args.loop}", flush=True)
    try:
        while True:
            now = now_local()
            schedule = fetch_schedule(api)
            run_pass(
                api,
                abilities=abilities,
                fields=fields,
                now=now,
                dry=False,
                all_fields=args.all_fields,
                schedule=schedule,
                state=state,
            )
            state["relogin_count"] = api.relogin_count
            monotonic = time.monotonic()
            if monotonic - last_progress >= PROGRESS_EVERY_SECONDS or last_progress == 0.0:
                write_json(PROGRESS_FILE, progress_snapshot(state, now=now, schedule=schedule))
                last_progress = monotonic
                snap = progress_snapshot(state, now=now, schedule=schedule)["summary"]
                print(f"[progress] {now:%H:%M:%S} {json.dumps(snap, ensure_ascii=False)}", flush=True)

            if not args.loop:
                break
            now = now_local()
            if now >= until:
                print(f"[run] 到达结束时刻 {until:%H:%M:%S}，退出循环", flush=True)
                break
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        print("[run] 收到中断，写最终进度后退出", flush=True)

    final_now = now_local()
    schedule = fetch_schedule(api)
    final = progress_snapshot(state, now=final_now, schedule=schedule)
    write_json(PROGRESS_FILE, final)
    print(f"[done] {json.dumps(final['summary'], ensure_ascii=False)}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 — 常驻循环不能因为单个异常整个死掉
        traceback.print_exc()
        sys.exit(1)
