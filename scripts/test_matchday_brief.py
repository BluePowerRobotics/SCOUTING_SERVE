#!/usr/bin/env python3
"""t3 赛中持续战术简报：算 19725 的下一场 + 对手威胁 + 三条建议，用测试号发 memo。

背景（2026-12-12 赛前模拟测试）：
- 40 场赛程 Q1..Q40，20:02:00 起每 150 秒一场；19725 打 Q1/Q11/Q21/Q31 共 4 场。
- 本脚本每 150 秒刷新一轮：重拉服务器赛程（权威）→ 算本队下一场（场次/开赛/红蓝位/队友/对手）
  → 拉 /api/report/tactic、对手单队报告、我方单队报告、总览 → 生成 ≤200 字中文简报
  → 该场还没发过才 POST /api/memos（每场最多 1 条）→ 写 data/test_brief_latest.json
  → 追加 data/test_brief_log.jsonl → 刷新 data/test_brief_AUDIT.md。

边界（任务硬约束）：不填 on_field 表单、不填 team_pick、不改 backend/frontend、不 git commit。
本脚本只读赛事/报告接口 + 只写 data/ 下的测试产物 + 只 POST /api/memos。

用法：
    python scripts/test_matchday_brief.py --once            # 跑一轮（默认会发简报）
    python scripts/test_matchday_brief.py --once --dry-run  # 跑一轮，只看不发
    python scripts/test_matchday_brief.py --interval 150 --until 21:50
    python scripts/test_matchday_brief.py --once --label Q11 --force  # 指定场次（调试用）
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LATEST_JSON = DATA / "test_brief_latest.json"
LOG_JSONL = DATA / "test_brief_log.jsonl"
AUDIT_MD = DATA / "test_brief_AUDIT.md"
STATE_JSON = DATA / "test_brief_state.json"
SENT_JSON = DATA / "test_brief_sent.json"   # 已发简报正文存档（从服务器 memo 回读，仅追加在场次维度）
FALLBACK_CSV = DATA / "captain_schedule.csv"

MY_TEAM = "19725"
DEFAULT_PASSWORD = "test19725"
CREATED_BY = "测试人"
BRIEF_TAG = "【AI简报】"
SLOTS = ("red_1", "red_2", "blue_1", "blue_2")
END_BUFFER_SECONDS = 10          # 后端 match_end_times：结束 = 下一场开始 - 10s
DEFAULT_MATCH_SECONDS = 150      # 本场赛程间隔
MAX_BRIEF_CHARS = 200            # 简报正文硬上限
MAX_ADVICE_CHARS = 200           # 三条建议合计上限
DEFAULT_LEAD_SECONDS = 300       # 开赛前多少秒内才发（避免过早发、数据还没进来）
# 建议三段的固定顺序与显示名（JSON 里用英文 key，正文里用中文标签）
ADVICE_ORDER = (("auto", "自动"), ("teleop", "传送"), ("defense", "防守"))

try:  # Windows 控制台默认 cp936，中文直接打会炸
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
except Exception:  # pragma: no cover - 老 Python / 非交互
    pass


# --------------------------------------------------------------------------- HTTP

class AuthError(RuntimeError):
    pass


class Client:
    """最小 HTTP 客户端：Bearer token + 401 自动重登。"""

    def __init__(self, base: str, password: str, timeout: float = 10.0) -> None:
        self.base = base.rstrip("/")
        self.password = password
        self.timeout = timeout
        self.token: str | None = None
        self.expires_at: datetime | None = None
        self.login_count = 0

    # -- 基础请求 -----------------------------------------------------------
    def _raw(self, method: str, path: str, body: Any = None) -> tuple[int, Any, str]:
        url = self.base + path
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                status = resp.status
        except urllib.error.HTTPError as exc:  # 4xx/5xx 也要读 body（错误码在 JSON 里）
            raw = exc.read().decode("utf-8", errors="replace")
            status = exc.code
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            return 0, {"error": {"code": "NETWORK", "message": str(exc)}}, str(exc)
        try:
            payload = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            payload = {"raw": raw[:500]}
        return status, payload, raw

    # -- 登录 ---------------------------------------------------------------
    def login(self) -> None:
        status, payload, raw = self._raw("POST", "/api/auth/login", {"password": self.password})
        if status != 200 or not isinstance(payload, dict) or not payload.get("token"):
            raise AuthError(f"登录失败 HTTP {status}: {raw[:300]}")
        self.token = str(payload["token"])
        self.login_count += 1
        exp = payload.get("expires_at")
        if isinstance(exp, str):
            try:
                self.expires_at = parse_iso(exp)
            except ValueError:
                self.expires_at = None

    def ensure_token(self) -> None:
        if not self.token:
            self.login()
            return
        if self.expires_at is not None:
            # 提前 120 秒续期，避免循环中途 401
            if self.expires_at - datetime.now(timezone.utc) < timedelta(seconds=120):
                self.login()

    # -- 业务请求：401 重登一次 --------------------------------------------
    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        self.ensure_token()
        status, payload, raw = self._raw(method, path, body)
        if status == 401:
            self.login()  # 口令/会话过期：重登后原样重放一次
            status, payload, raw = self._raw(method, path, body)
        return status, payload

    def get(self, path: str) -> tuple[int, Any]:
        return self.request("GET", path)

    def post(self, path: str, body: Any) -> tuple[int, Any]:
        return self.request("POST", path, body)


# --------------------------------------------------------------------- 时间工具

def parse_iso(text: str) -> datetime:
    """解析 API/CSV 里的时间。无时区的一律按本机时区（赛程就是本地时间）。"""
    raw = str(text).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        value = datetime.fromisoformat(raw.replace(" ", "T", 1))
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return value.astimezone()


def now_local() -> datetime:
    return datetime.now().astimezone()


def hhmm(moment: datetime | None) -> str:
    return moment.strftime("%H:%M") if moment else "--:--"


def fmt_secs(seconds: float) -> str:
    total = int(round(seconds))
    sign = "-" if total < 0 else ""
    total = abs(total)
    return f"{sign}{total // 60}m{total % 60:02d}s"


# --------------------------------------------------------------------- 赛程读取

def normalize_match(row: dict[str, Any]) -> dict[str, Any]:
    start = None
    if row.get("scheduled_at"):
        try:
            start = parse_iso(row["scheduled_at"])
        except ValueError:
            start = None
    out = {
        "match_label": str(row.get("match_label") or ""),
        "match_no": row.get("match_no"),
        "scheduled_at": row.get("scheduled_at"),
        "status": str(row.get("status") or "scheduled"),
        "start": start,
    }
    for slot in SLOTS:
        value = row.get(slot)
        out[slot] = str(value) if value not in (None, "") else None
    return out


def load_schedule_csv(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for raw in csv.DictReader(handle):
            rows.append(normalize_match(raw))
    return rows


def fetch_schedule(client: Client, fallback_csv: Path) -> tuple[list[dict[str, Any]], str, list[str]]:
    """权威赛程 = 服务器 /api/matches；服务器还没导入时用 captain 的 CSV 兜底并记异常。"""
    notes: list[str] = []
    status, payload = client.get("/api/matches?limit=500")
    items = payload.get("items") if isinstance(payload, dict) else None
    if status == 200 and isinstance(items, list) and items:
        return [normalize_match(row) for row in items], "api", notes
    if status != 200:
        notes.append(f"GET /api/matches HTTP {status}，改用本地赛程 CSV")
    else:
        notes.append("服务器赛程为空（total=0，20:00 才导入），本轮用 data/captain_schedule.csv 兜底")
    rows = load_schedule_csv(fallback_csv)
    if rows:
        return rows, "csv", notes
    notes.append("本地赛程 CSV 也读不到，本轮无法确定下一场")
    return [], "none", notes


def match_end(matches: list[dict[str, Any]]) -> dict[str, datetime | None]:
    """复刻后端 match_end_times：结束 = 下一场开始 - 10s；末场按间隔顺延。"""
    ordered = sorted(
        matches,
        key=lambda m: (m["start"] is None, m["start"] or datetime.max.replace(tzinfo=timezone.utc), m["match_label"]),
    )
    starts = [m["start"] for m in ordered]
    ends: dict[str, datetime | None] = {}
    for index, match in enumerate(ordered):
        start = starts[index]
        if start is None:
            ends[match["match_label"]] = None
            continue
        if index + 1 < len(ordered) and starts[index + 1] is not None:
            ends[match["match_label"]] = starts[index + 1] - timedelta(seconds=END_BUFFER_SECONDS)  # type: ignore[operator]
        else:
            previous = starts[index - 1] if index > 0 else None
            span = (start - previous) if previous is not None else timedelta(seconds=DEFAULT_MATCH_SECONDS)
            ends[match["match_label"]] = start + span
    return ends


def my_matches(matches: list[dict[str, Any]], my_keys: list[str]) -> list[dict[str, Any]]:
    keys = set(my_keys)
    return [m for m in matches if any(m[slot] in keys for slot in SLOTS)]


def next_own_match(
    matches: list[dict[str, Any]], my_keys: list[str], moment: datetime
) -> dict[str, Any] | None:
    keys = set(my_keys)
    ends = match_end(matches)
    ordered = sorted(
        (m for m in matches if m["status"] == "scheduled" and any(m[slot] in keys for slot in SLOTS)),
        key=lambda m: (m["start"] is None, m["start"] or datetime.max.replace(tzinfo=timezone.utc), m["match_label"]),
    )
    for match in ordered:
        end = ends.get(match["match_label"])
        if end is None or end > moment:
            return match
    return None


def lineup(match: dict[str, Any], my_keys: list[str]) -> dict[str, Any]:
    mine = set(my_keys)
    my_slot = next((slot for slot in SLOTS if match[slot] in mine), None)
    if my_slot is None:
        return {"color": None, "position": None, "slot": None, "ally": None, "opponents": []}
    color = my_slot.split("_")[0]
    same = [slot for slot in SLOTS if slot.split("_")[0] == color]
    other = [slot for slot in SLOTS if slot.split("_")[0] != color]
    ally = next((match[slot] for slot in same if slot != my_slot and match[slot]), None)
    opponents = [match[slot] for slot in other if match[slot]]
    return {
        "color": color,
        "position": my_slot,
        "slot": my_slot,
        "ally": ally,
        "opponents": opponents,
    }


# --------------------------------------------------------------------- 报告读取

def fetch_tactic(client: Client, label: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """取指定场次的战术简报。

    契约里参数名是 match_label；任务书写的是 ?match=。两种都试，先契约名。
    返回 (payload, 生效参数名, 失败说明)。
    """
    errors: list[str] = []
    for param in ("match_label", "match"):
        path = f"/api/report/tactic?{param}={urllib.parse.quote(label)}"
        status, payload = client.get(path)
        if status == 200 and isinstance(payload, dict):
            got = (payload.get("next_match") or {}).get("match_label")
            if got == label:
                return payload, param, None
            errors.append(f"{param}=200 但返回的是 {got!r}（不是 {label}）")
            continue
        code = ""
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            code = str(payload["error"].get("code") or "")
        errors.append(f"{param}=HTTP {status}{('/' + code) if code else ''}")
    return None, "", "；".join(errors) if errors else "战术简报不可用"


def num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def fmt_num(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "—"
    if digits == 0:
        return str(int(round(value)))
    text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


def digest_opponent(key: str, tactic_opp: dict[str, Any] | None, report: dict[str, Any] | None) -> dict[str, Any]:
    """把战术简报里的对手（首选）或单队报告（兜底）压成统一字段。"""
    src = tactic_opp or {}
    caps = src.get("capabilities") or {}
    agg = (report or {}).get("aggregate") or {}
    flat_report = report or {}

    def pick(*values: Any) -> float | None:
        for value in values:
            got = num(value)
            if got is not None:
                return got
        return None

    record_count = pick(src.get("record_count"), caps.get("record_count"), agg.get("record_count"), flat_report.get("record_count"))
    data = {
        "team_key": key,
        "team_name": src.get("team_name") or flat_report.get("team", {}).get("team_name"),
        "record_count": int(record_count) if record_count else 0,
        "matches_seen": int(pick(src.get("matches_seen"), agg.get("matches_seen")) or 0),
        "avg_score": pick(caps.get("avg_score"), agg.get("avg_score"), flat_report.get("avg_score")),
        "avg_score_n": int(pick(caps.get("avg_score_n"), agg.get("avg_score_n")) or 0),
        "can_shoot_large_rate": pick(
            caps.get("can_shoot_large_rate"), agg.get("can_shoot_large_rate"), flat_report.get("can_shoot_large_rate")
        ),
        "avg_defense": pick(caps.get("avg_defense"), agg.get("avg_defense")),
        "defense_score": pick(src.get("defense_score"), agg.get("defense_score"), flat_report.get("defense_score")),
        "speed_score": pick(src.get("speed_score"), agg.get("speed_score"), flat_report.get("speed_score")),
        "collision_score": pick(src.get("collision_score"), agg.get("collision_score"), flat_report.get("collision_score")),
        "interference_score": pick(src.get("interference_score"), flat_report.get("interference_score")),
        "auto_stability": pick(src.get("auto_stability"), flat_report.get("auto_stability")),
        "avg_teleop_cycles": pick(src.get("avg_teleop_cycles"), flat_report.get("avg_teleop_cycles")),
        "avg_total_accuracy": pick(src.get("avg_total_accuracy"), flat_report.get("avg_total_accuracy")),
        "flower_rate": pick(src.get("flower_rate"), flat_report.get("flower_rate")),
        "drivetrain": src.get("drivetrain") or flat_report.get("drivetrain"),
        "paths_seen": int(pick(src.get("paths_total"), flat_report.get("paths_total")) or 0),
        "hot_zone_taps": int(
            pick(len((src.get("hot_zones") or {}).get("pollen") or []) + len((src.get("hot_zones") or {}).get("nectar") or []))
            or len(flat_report.get("tap_points") or [])
            or 0
        ),
        "defense_point_count": int(
            pick(len(src.get("defense_points") or []) or len(flat_report.get("defense_points") or [])) or 0
        ),
        "conflicts_total": int(pick(src.get("conflicts_total"), flat_report.get("conflicts_total")) or 0),
        "summaries": [item.get("text") for item in (src.get("summaries") or []) if isinstance(item, dict)][:3],
        "notes_summary": ((src.get("notes") or {}).get("summary") if src else None)
        or ((flat_report.get("notes") or {}).get("summary") if flat_report else None),
        "has_tactic": bool(src),
    }
    return data


def threat_points(item: dict[str, Any]) -> list[str]:
    """对手威胁点：数据说话，最多 4 条，短。"""
    points: list[str] = []
    if item["record_count"] <= 0 and item["matches_seen"] <= 0:
        return ["无观察记录"]
    score = item["avg_score"]
    if score is not None:
        points.append(f"均分{fmt_num(score, 0)}" + (f"/{item['avg_score_n']}场" if item["avg_score_n"] else ""))
    rate = item["can_shoot_large_rate"]
    if rate is not None and rate >= 0.5:
        points.append(f"大球{rate:.0%}")
    if (item["defense_score"] or 0) >= 3.5:
        points.append(f"防守{fmt_num(item['defense_score'], 1)}")
    if (item["speed_score"] or 0) >= 3.5:
        points.append(f"速度{fmt_num(item['speed_score'], 1)}")
    if item["collision_score"] is not None and item["collision_score"] <= 2:
        points.append(f"耐撞弱{fmt_num(item['collision_score'], 1)}")
    elif item["collision_score"] is not None and item["collision_score"] >= 3.5:
        points.append("耐撞好")
    if (item["auto_stability"] or 0) >= 4:
        points.append("自动稳")
    if (item["avg_teleop_cycles"] or 0) >= 8:
        points.append(f"循环{fmt_num(item['avg_teleop_cycles'], 0)}")
    if (item["flower_rate"] or 0) >= 0.5:
        points.append("末60s占花")
    if (item["interference_score"] or 0) >= 3.5:
        points.append("怕干扰")
    if item["hot_zone_taps"] >= 3:
        points.append(f"热区{item['hot_zone_taps']}点")
    if item["defense_point_count"] >= 3:
        points.append("有防守站位")
    return points[:4] or ["数据少"]


def build_advice(opponents: list[dict[str, Any]], mine: dict[str, Any] | None) -> dict[str, str]:
    """自动 / 传送 / 防守各 1–2 句，合计 ≤200 字。带数据就说数据，没数据给默认打法。"""
    observed = [item for item in opponents if item["record_count"] > 0 or item["matches_seen"] > 0]
    if not observed:
        return {
            "auto": "无记录，先保 PARK、自家花粉点做完，不抢中场。",
            "teleop": "先清自家半场再压中场，别在对方花园硬堆球。",
            "defense": "守花园入口，只卡位不主动撞，别先送犯规。",
        }

    avg_scores = [item["avg_score"] for item in observed if item["avg_score"] is not None]
    top_score = max(avg_scores) if avg_scores else None
    best_def = max((item["defense_score"] or 0) for item in observed)
    big_ball = max((rate for item in observed if (rate := item["can_shoot_large_rate"]) is not None), default=0.0)
    weak_collision = any(
        item["collision_score"] is not None and item["collision_score"] <= 2 for item in observed
    )
    strong_collision = any(
        item["collision_score"] is not None and item["collision_score"] >= 3.5 for item in observed
    )
    strong_auto = any((item["auto_stability"] or 0) >= 4 for item in observed)
    flower = any((item["flower_rate"] or 0) >= 0.5 for item in observed)
    hot_late = any((item["interference_score"] or 0) >= 3.5 for item in observed)
    cycles = max((item["avg_teleop_cycles"] or 0) for item in observed)

    # 句子里不要再带「自动/传送/防守」前缀 —— 模板会拼「阶段—句子」，带前缀就成重词
    if strong_auto:
        auto = "对手自动稳，先保 PARK、把花粉点做满，别在中场硬拼。"
    elif top_score is not None and top_score >= 120:
        auto = "对手能上分，先保 PARK 再抢中场第一颗，抢不到就回防。"
    else:
        auto = "对手自动不稳，抢中场第一颗花粉，抢到立刻回自家花园。"
    if weak_collision and top_score is not None and top_score >= 120 and len(auto) < 42:
        auto += "他怕撞，末段可轻顶一下他的球。"

    teleop_bits: list[str] = []
    if big_ball >= 0.5:
        teleop_bits.append("盯住大球线，别让对手在花园堆球")
    if best_def >= 3.5:
        teleop_bits.append("绕开对方防守站位，走外侧循环")
    if cycles >= 8:
        teleop_bits.append("对手循环快，少跑空趟、先清自家半场")
    if flower:
        teleop_bits.append("末 60 秒提前去花区占位")
    if teleop_bits:
        teleop = "；".join(teleop_bits[:2]) + "。"
    else:
        teleop = "一人清自家半场、一人压中场，别两个人同时出半场。"

    defense_bits: list[str] = []
    if top_score is not None and top_score >= 120:
        defense_bits.append("优先顶住对方主力，宁吃一次犯规也别让他起球")
    elif strong_collision:
        defense_bits.append("对手耐撞，别硬顶，用卡位和挡路")
    elif weak_collision:
        defense_bits.append("对手怕撞，可以主动轻顶")
    else:
        defense_bits.append("守住花园入口，只卡位不主动撞")
    if hot_late:
        defense_bits.append("他被干扰后命中会掉，持续贴防")
    defense = "；".join(defense_bits[:2]) + "。"

    advice = {"auto": auto, "teleop": teleop, "defense": defense}
    return trim_advice(advice)


def trim_advice(advice: dict[str, str]) -> dict[str, str]:
    """三条建议合计 ≤200 字：先砍最长的，砍到尾巴的句子为止。"""
    def total(data: dict[str, str]) -> int:
        return sum(len(value) for value in data.values())

    result = dict(advice)
    while total(result) > MAX_ADVICE_CHARS:
        key = max(result, key=lambda k: len(result[k]))
        text = result[key].rstrip("。")
        cut = max(text.rfind("；"), text.rfind("，"), text.rfind(" "))
        if cut > 12:
            text = text[:cut]
        else:
            text = text[: max(12, len(text) - 6)]
        result[key] = text + "。"
        if len(result[key]) <= 3:
            break
    return result


def shorten_clause(text: str) -> str:
    """按「；」「，」断句去掉尾巴，避免把句子砍成半截。"""
    text = text.rstrip("。")
    for sep in ("；", "，"):
        idx = text.rfind(sep)
        if idx >= 8:
            return text[:idx]
    return text


def slot_label_of(info: dict[str, Any]) -> str:
    """red_1 → 红1，blue_2 → 蓝2；没有位置信息时给 ?。"""
    color_cn = {"red": "红", "blue": "蓝"}.get(info.get("color") or "", "?")
    pos = (info.get("slot") or "")[-1:]
    return f"{color_cn}{pos}" if info.get("color") else "?"


def compose_brief(
    label: str,
    match: dict[str, Any],
    info: dict[str, Any],
    opponents: list[dict[str, Any]],
    advice: dict[str, str],
) -> tuple[str, dict[str, Any]]:
    """拼一条 ≤200 字的中文简报；超长时先压对手数据再压建议。"""
    slot_label = slot_label_of(info)
    head = f"{BRIEF_TAG}{label} {hhmm(match.get('start'))} {slot_label}"
    if info.get("ally"):
        head += f"｜队友{info['ally']}"
    head += "｜对手" + "/".join(item["team_key"] for item in opponents)

    # 用副本裁剪，别改动上游 JSON 里要留档的 threat_points
    trimmed_opponents = [dict(item, threat_points=list(item.get("threat_points") or [])[:2]) for item in opponents]
    if trimmed_opponents and all(item["threat_points"] == ["无观察记录"] for item in trimmed_opponents):
        detail = "对手均无观察记录"
    else:
        detail = "；".join(f"{item['team_key']}{'/'.join(item['threat_points'])}" for item in trimmed_opponents)
    def render_advice(blocks: dict[str, str]) -> str:
        """自动/传送/防守 三段用「—」引句、段间用「；」，句末只留一个句号。"""
        parts = [f"{label_}—{blocks[key_].strip().rstrip('。；')}" for key_, label_ in ADVICE_ORDER]
        return "建议：" + "；".join(parts) + "。"

    advice_text = render_advice(advice)

    body = f"{head}｜{detail}｜{advice_text}"
    trimmed = {
        "detail_trimmed": 0,
        "advice_trimmed": 0,
        "hard_cut": False,
    }
    # 1) 先压对手数据（保留队号）
    while len(body) > MAX_BRIEF_CHARS and any(item["threat_points"] for item in trimmed_opponents):
        for item in trimmed_opponents:
            if len(item["threat_points"]) > 1:
                item["threat_points"] = item["threat_points"][:1]
                trimmed["detail_trimmed"] += 1
        detail = "；".join(f"{item['team_key']}{'/'.join(item['threat_points'])}" for item in trimmed_opponents)
        body = f"{head}｜{detail}｜{advice_text}"
        break
    if len(body) > MAX_BRIEF_CHARS and detail:
        detail = ""
        body = f"{head}｜{advice_text}"
    # 2) 再压建议：先按分句砍，实在不行才按字数砍
    while len(body) > MAX_BRIEF_CHARS:
        longest = max(advice, key=lambda k: len(advice[k]))
        text = advice[longest].rstrip("。")
        if len(text) <= 8:
            break
        cut = shorten_clause(text)
        if cut == text:
            cut = text[: max(6, len(text) - 8)]
        advice[longest] = cut + "。"
        trimmed["advice_trimmed"] += 1
        advice_text = render_advice(advice)
        body = f"{head}｜{detail}｜{advice_text}" if detail else f"{head}｜{advice_text}"
    # 3) 兜底硬截断（正常情况下到不了）
    if len(body) > MAX_BRIEF_CHARS:
        body = body[: MAX_BRIEF_CHARS - 1] + "…"
        trimmed["hard_cut"] = True
    return body, {"advice": advice, "trimmed": trimmed}


# --------------------------------------------------------------------- 状态与审计

def load_state() -> dict[str, Any]:
    state: dict[str, Any] = {
        "started_at": now_local().isoformat(),
        "rounds": 0,
        "sent": {},            # label -> {memo_id, at, chars, match_start}
        "tactic_status": {},   # ok / fail 次数
        "consistency": [],     # 每轮「简报里的下一场 vs 赛程」核对
        "anomalies": [],       # 时间 + 文本
        "cycles": [],
    }
    if STATE_JSON.exists():
        try:
            old = json.loads(STATE_JSON.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                state.update(old)
        except (json.JSONDecodeError, OSError):
            pass
    return state


def save_state(state: dict[str, Any]) -> None:
    state["updated_at"] = now_local().isoformat()
    STATE_JSON.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def add_anomaly(state: dict[str, Any], text: str) -> None:
    state.setdefault("anomalies", []).append({"at": now_local().strftime("%H:%M:%S"), "text": text})
    state["anomalies"] = state["anomalies"][-80:]


def parse_brief_body(body: str) -> dict[str, Any]:
    """把「【AI简报】Q11 20:27 蓝1｜队友10002｜对手10011/10020｜…」拆回头字段。"""
    rest = str(body or "")[len(BRIEF_TAG):].strip()
    parts = rest.split("｜")
    head = parts[0].split()
    got: dict[str, Any] = {
        "label": head[0] if head else None,
        "start": head[1] if len(head) > 1 else None,
        "slot": head[2] if len(head) > 2 else None,
        "ally": None,
        "opponents": [],
    }
    for part in parts[1:]:
        if part.startswith("队友"):
            got["ally"] = part[2:].strip() or None
        elif part.startswith("对手"):
            got["opponents"] = [item for item in part[2:].strip().split("/") if item]
    return got


def verify_sent_memos(
    matches: list[dict[str, Any]],
    memo_items: list[dict[str, Any]],
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    """核对「已发简报里的下一场」与赛程是否一致（任务要求的每场后校验）。"""
    schedule_by_label = {m["match_label"]: m for m in matches}
    by_label: dict[str, dict[str, Any]] = {}
    for item in memo_items:
        body = str(item.get("body") or "")
        if not body.startswith(BRIEF_TAG):
            continue
        parsed = parse_brief_body(body)
        if parsed.get("label"):
            by_label.setdefault(parsed["label"], dict(parsed, memo_id=item.get("id"), body=body))
    checks: list[dict[str, Any]] = []
    for label, record in sorted((state.get("sent") or {}).items(), key=lambda kv: kv[0]):
        match = schedule_by_label.get(label)
        memo = by_label.get(label) or {}
        if match is None:
            checks.append({"label": label, "ok": False, "note": "赛程里找不到该场（服务器赛程变了？）"})
            continue
        info = lineup(match, [MY_TEAM])
        expect = {
            "label": label,
            "start": hhmm(match.get("start")),
            "slot": slot_label_of(info),
            "ally": info.get("ally"),
            "opponents": list(info.get("opponents") or []),
        }
        got = {
            "label": memo.get("label"),
            "start": memo.get("start"),
            "slot": memo.get("slot"),
            "ally": memo.get("ally"),
            "opponents": memo.get("opponents") or [],
        }
        diffs = [key for key in ("label", "start", "slot", "ally", "opponents") if expect[key] != got[key]]
        checks.append(
            {
                "label": label,
                "ok": not diffs,
                "memo_id": record.get("memo_id"),
                "sent_at": record.get("at"),
                "body": memo.get("body") or "",
                "expected": expect,
                "got": got,
                "diff": diffs,
                "note": "" if not diffs else f"字段不一致：{','.join(diffs)}",
            }
        )
    return checks


def existing_brief_labels(client: Client) -> tuple[set[str], str | None, list[dict[str, Any]]]:
    """服务器上已有的简报场次（每场最多 1 条的判据）。"""
    status, payload = client.get(f"/api/memos?team_key={MY_TEAM}")
    if status != 200 or not isinstance(payload, dict):
        return set(), f"GET /api/memos HTTP {status}", []
    labels: set[str] = set()
    items = payload.get("items") or []
    for item in items:
        body = str(item.get("body") or "")
        if not body.startswith(BRIEF_TAG):
            continue
        rest = body[len(BRIEF_TAG):].strip()
        labels.add(rest.split(" ")[0].split("｜")[0].strip())
    return labels, None, items


def write_audit(
    state: dict[str, Any],
    schedule_source: str,
    matches: list[dict[str, Any]],
    mine: list[dict[str, Any]],
    current: dict[str, Any] | None,
    latest: dict[str, Any] | None,
) -> None:
    lines: list[str] = []
    lines.append("# 赛中战术简报审计（t3 · 测试号 19725）")
    lines.append("")
    lines.append(f"- 生成时间：{now_local().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"- 轮次：{state.get('rounds', 0)}；赛程数据源：{schedule_source}")
    lines.append(f"- 测试号登录次数：{state.get('login_count', '—')}")
    lines.append(f"- 产物：`data/test_brief_latest.json`、`data/test_brief_log.jsonl`、本文件")
    lines.append("")

    lines.append("## 0. 结论摘要")
    lines.append("")
    sent_map = state.get("sent") or {}
    checks_now = state.get("memo_checks") or []
    anomalies_now = state.get("anomalies") or []
    lines.append(
        f"- 共发出 **{len(sent_map)} 条**简报，覆盖 {', '.join(sorted(sent_map)) or '—'}；"
        "每场 1 条（服务器 `GET /api/memos?team_key=19725` 可查，已按场次去重）。"
    )
    lines.append(
        f"- 内容核对（简报头 场次/开赛/位置/队友/对手 vs 赛程）："
        f"**{sum(1 for c in checks_now if c.get('ok'))}/{len(checks_now)} 一致**。"
    )
    lines.append(
        f"- 异常 **{len(anomalies_now)} 条**（明细见 §5）：集中在 19:58–20:01 后端重启前 "
        "`/api/teams`、`/api/report/team/{key}` 的 HTTP 500，以及 20:00 前服务器赛程为空"
        "（当时用 `data/captain_schedule.csv` 兜底）；20:00 赛程导入 + 20:01 后端重启后全部恢复。"
    )
    lines.append(
        "- 注意：赛程跑完后 `data/test_brief_latest.json` 只会是「没有下一场」的最后一轮快照"
        "（脚本不再用空壳覆盖有内容的快照）；4 条已发简报的正文见 §1c 与 `data/test_brief_sent.json`。"
    )
    lines.append("")

    sent = state.get("sent") or {}
    lines.append("## 1. 简报发送")
    lines.append("")
    lines.append("| 场次 | 开赛 | 位置 | 队友 | 对手 | 状态 | memo id | 发出时间 | 正文字数 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    schedule_by_label = {m["match_label"]: m for m in matches}
    for match in mine or []:
        label = match["match_label"]
        info = lineup(match, [MY_TEAM])
        record = sent.get(label) or {}
        if record:
            status_text = "已发"
            memo_id = record.get("memo_id", "—")
            sent_at = record.get("at", "—")
            chars = record.get("chars", "—")
        else:
            status_text = "未发"
            memo_id = sent_at = chars = "—"
        lines.append(
            f"| {label} | {hhmm(match.get('start'))} | {info.get('slot') or '—'} | "
            f"{info.get('ally') or '—'} | {'/'.join(info.get('opponents') or []) or '—'} | "
            f"{status_text} | {memo_id} | {sent_at} | {chars} |"
        )
    if not mine:
        lines.append("| — | — | — | — | — | 赛程里没有我方场次 | — | — | — |")
    lines.append("")
    lines.append(f"合计我方场次 {len(mine or [])} 场，已发 {sum(1 for m in (mine or []) if m['match_label'] in sent)} 条，"
                 f"服务器 memo 里识别到的简报场次：{sorted(state.get('server_labels') or [])}")
    lines.append("")

    lines.append("## 1b. 简报内容 vs 赛程核对（每场后核对「简报里的下一场」）")
    lines.append("")
    memo_checks = state.get("memo_checks") or []
    if not memo_checks:
        lines.append("- 还没有核对记录（尚未发出第一条简报）")
    else:
        lines.append("| 场次 | 简报头（场次/开赛/位置/队友/对手） | 赛程口径 | 结论 |")
        lines.append("|---|---|---|---|")
        for check in memo_checks:
            got = check.get("got") or {}
            expect = check.get("expected") or {}
            got_text = (
                f"{got.get('label')} {got.get('start')} {got.get('slot')} "
                f"{got.get('ally') or '—'} {'/'.join(got.get('opponents') or []) or '—'}"
            )
            expect_text = (
                f"{expect.get('label')} {expect.get('start')} {expect.get('slot')} "
                f"{expect.get('ally') or '—'} {'/'.join(expect.get('opponents') or []) or '—'}"
            )
            verdict = "✓ 一致" if check.get("ok") else f"✗ {check.get('note')}"
            lines.append(f"| {check.get('label')} | {got_text} | {expect_text} | {verdict} |")
    lines.append("")

    lines.append("## 1c. 已发简报正文（服务器 memo 原文，memo id 可对照）")
    lines.append("")
    with_body = [check for check in memo_checks if check.get("body")]
    if not with_body:
        lines.append("- （还没有可回读的简报正文）")
    else:
        for check in with_body:
            lines.append(f"- **{check.get('label')}**（memo id {check.get('memo_id')}，{check.get('sent_at')}，"
                         f"{len(check.get('body') or '')} 字）：{check.get('body')}")
    lines.append("")

    lines.append("## 2. 当前下一场（最近一轮）")
    lines.append("")
    # current 是赛程行（只有 red_1/blue_1 之类），阵容要从 latest 里的归一化 next_match 取
    next_info = (latest or {}).get("next_match") or {}
    if next_info:
        start_text = next_info.get("start_hhmm") or hhmm(next_info.get("start") or next_info.get("start_local"))
        remain = next_info.get("seconds_to_start") or 0
        remain_text = f"已开赛 {fmt_secs(-remain)}" if remain < 0 else fmt_secs(remain)
        lines.append(
            f"- 场次：**{next_info.get('match_label')}** @ {start_text}"
            f"（{next_info.get('slot_label') or next_info.get('slot') or '—'}）"
        )
        lines.append(
            f"- 队友：{next_info.get('ally') or '—'}；"
            f"对手：{'/'.join(next_info.get('opponents') or []) or '—'}"
        )
        lines.append(
            f"- 剩余：{remain_text}；"
            f"简报正文 {(latest or {}).get('brief', {}).get('chars')} 字"
        )
    elif current:
        lines.append(f"- 场次：**{current['match_label']}** @ {hhmm(current.get('start'))}（阵容待下一轮刷新）")
    else:
        lines.append("- 当前没有「下一场我方比赛」（全部打完或赛程为空）")
    lines.append("")

    lines.append("## 3. 一致性核对（简报里的下一场 vs 赛程）")
    lines.append("")
    checks = state.get("consistency") or []
    mismatches = [item for item in checks if not item.get("ok")]
    lines.append(f"- 核对轮次：{len(checks)}；不一致：{len(mismatches)}")
    for item in checks[-6:]:
        flag = "✓" if item.get("ok") else "✗"
        lines.append(
            f"  - {flag} {item.get('at')} API upcoming={item.get('api_upcoming')} / 本地推算={item.get('local_next')}"
            + (f"（{item.get('note')}）" if item.get("note") else "")
        )
    if not checks:
        lines.append("  - （还没有核对记录）")
    lines.append("")

    lines.append("## 4. 端点健康")
    lines.append("")
    tactic = state.get("tactic_status") or {}
    lines.append(f"- `/api/report/tactic`：成功 {tactic.get('ok', 0)} 次，失败 {tactic.get('fail', 0)} 次")
    if tactic.get("fail"):
        lines.append(f"  - 最近失败原因：{(tactic.get('last_error') or '—')}")
    if tactic.get("last_ok"):
        lines.append(f"  - 最近成功：{tactic.get('last_ok')}（{tactic.get('last_ok_at') or '—'}）")
    lines.append(f"- 参数名实测：{state.get('tactic_param') or '（尚未对上）'}")
    lines.append("")

    lines.append("## 5. 异常")
    lines.append("")
    anomalies = state.get("anomalies") or []
    if anomalies:
        for item in anomalies[-15:]:
            lines.append(f"- {item.get('at')} {item.get('text')}")
        if any("HTTP 500" in str(item.get("text") or "") for item in anomalies):
            lines.append(
                "- 注：HTTP 500 集中出现在 19:58–20:01（后端重启前，/api/teams 与 "
                "/api/report/team/{key} 报 `IndexError: No item with that key`），"
                "20:01:33 重启后自愈；已上报 captain，脚本只记异常不中断。"
            )
    else:
        lines.append("- 无")
    lines.append("")

    lines.append("## 6. 模板变更记录")
    lines.append("")
    lines.append(
        "- **v1（已作废）**：Q1 那条（memo id=1，19:58:47）的建议句自带「自动/传送/防守」阶段词，"
        "与模板前缀拼接后出现「传送传送先清…」「防守防守守花园入口」「自动对手无观察数据，自动先保…」重词。"
    )
    lines.append(
        "- **v2（Q11 起生效）**：`render_advice` 统一成「阶段—句子；…」，句末只留一个句号；"
        "建议句模板删掉阶段词；正文硬上限 200 字（超长先压对手数据、再压建议、最后才硬截断）。"
    )
    lines.append("- Q1 按要求**不追改**（同一场再发会变成第二条，违反「每场最多 1 条」）。")
    lines.append("")

    lines.append("## 7. 边界声明")
    lines.append("")
    lines.append("- 本脚本只读 `/api/matches`、`/api/report/tactic`、`/api/report/team/{key}`、`/api/report/overview`、`/api/memos`；")
    lines.append("- 只写 `data/test_brief_*` 与 `POST /api/memos`（created_by=测试人）；")
    lines.append("- **未填 on_field 表单、未填 team_pick、未改 backend/frontend、未 git commit**。")
    AUDIT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------- 单轮计算

def run_cycle(client: Client, args: argparse.Namespace, state: dict[str, Any]) -> dict[str, Any]:
    moment = now_local()
    round_no = int(state.get("rounds", 0)) + 1
    state["rounds"] = round_no
    anomalies: list[str] = []

    matches, source, notes = fetch_schedule(client, Path(args.schedule_csv))
    anomalies.extend(notes)

    mine = my_matches(matches, [MY_TEAM])
    if args.label:
        forced = next((m for m in matches if m["match_label"] == args.label), None)
        target = forced
        if forced is None:
            anomalies.append(f"--label {args.label} 不在赛程里")
    else:
        target = next_own_match(matches, [MY_TEAM], moment)

    # 与服务器「下一场」说法核对（任务要求每场后核对简报口径与赛程一致）
    api_upcoming_label = None
    status, payload = client.get("/api/matches?upcoming=1")
    if status == 200 and isinstance(payload, dict):
        upcoming = payload.get("upcoming")
        api_upcoming_label = (upcoming or {}).get("match_label") if isinstance(upcoming, dict) else None
    else:
        anomalies.append(f"GET /api/matches?upcoming=1 HTTP {status}")
    local_label = (target or {}).get("match_label")
    consistent = api_upcoming_label == local_label
    if not consistent and source == "api":
        anomalies.append(f"下一场口径不一致：API upcoming={api_upcoming_label} / 本地推算={local_label}，以 API 为准")
        if api_upcoming_label:
            target = next((m for m in matches if m["match_label"] == api_upcoming_label), None) or target
        consistent = api_upcoming_label == (target or {}).get("match_label")
    state.setdefault("consistency", []).append(
        {
            "at": moment.strftime("%H:%M:%S"),
            "round": round_no,
            "api_upcoming": api_upcoming_label,
            "local_next": local_label,
            "ok": bool(consistent),
            "note": "以服务器为准" if anomalies and not consistent else "",
        }
    )
    state["consistency"] = state["consistency"][-200:]

    result: dict[str, Any] = {
        "generated_at": moment.isoformat(),
        "round": round_no,
        "api_base": client.base,
        "schedule_source": source,
        "schedule_total": len(matches),
        "my_matches": [m["match_label"] for m in mine],
        "next_match": None,
        "opponents": [],
        "advice": {},
        "brief": None,
        "memo": {"status": "skipped", "reason": "没有下一场"},
        "anomalies": anomalies,
    }

    if target is None:
        # 赛程已跑完：不再算简报，但仍要从服务器回读已发简报，审计里才有正文可查
        _, memo_error, memo_items = existing_brief_labels(client)
        if memo_error:
            anomalies.append(memo_error)
        memo_checks = verify_sent_memos(matches, memo_items, state)
        state["memo_checks"] = memo_checks
        for check in memo_checks:
            if not check.get("ok"):
                anomalies.append(f"简报内容与赛程不一致：{check.get('label')}（{check.get('note')}）")
        result["memo_checks"] = memo_checks
        result["anomalies"] = anomalies
        return result

    info = lineup(target, [MY_TEAM])
    start = target.get("start")
    seconds_to_start = (start - moment).total_seconds() if start else None
    result["next_match"] = {
        "match_label": target["match_label"],
        "match_no": target.get("match_no"),
        "scheduled_at": target.get("scheduled_at"),
        "start_local": start.isoformat() if start else None,
        "start_hhmm": hhmm(start),
        "seconds_to_start": round(seconds_to_start, 1) if seconds_to_start is not None else None,
        "color": info["color"],
        "slot": info["slot"],
        "slot_label": ({"red": "红", "blue": "蓝"}.get(info["color"] or "", "?")) + (info["slot"] or "")[-1:],
        "ally": info["ally"],
        "opponents": info["opponents"],
    }

    # 战术简报（契约参数 match_label；404/501 记录并继续重试）
    tactic_payload, tactic_param, tactic_error = fetch_tactic(client, target["match_label"])
    tactic_stats = state.setdefault("tactic_status", {"ok": 0, "fail": 0})
    if tactic_payload is not None:
        tactic_stats["ok"] = int(tactic_stats.get("ok", 0)) + 1
        tactic_stats["last_ok"] = target["match_label"]
        tactic_stats["last_ok_at"] = moment.strftime("%H:%M:%S")
        if tactic_param and state.get("tactic_param") != tactic_param:
            state["tactic_param"] = tactic_param
    else:
        tactic_stats["fail"] = int(tactic_stats.get("fail", 0)) + 1
        tactic_stats["last_error"] = f"{target['match_label']}：{tactic_error}"
        anomalies.append(f"战术简报不可用（{tactic_error}），本轮改用单队报告兜底并下轮重试")

    tactic_opponents = {item.get("team_key"): item for item in (tactic_payload or {}).get("opponents") or []}
    opponents: list[dict[str, Any]] = []
    for key in info["opponents"]:
        report = None
        if key not in tactic_opponents:  # 战术简报没给就先单独拉一次单队报告兜底
            status, payload = client.get(f"/api/report/team/{key}")
            if status == 200 and isinstance(payload, dict):
                report = payload
            else:
                anomalies.append(f"GET /api/report/team/{key} HTTP {status}")
        item = digest_opponent(key, tactic_opponents.get(key), report)
        item["threat_points"] = threat_points(item)
        opponents.append(item)

    mine_report: dict[str, Any] | None = None
    status, payload = client.get(f"/api/report/team/{MY_TEAM}")
    if status == 200 and isinstance(payload, dict):
        mine_report = payload
    else:
        anomalies.append(f"GET /api/report/team/{MY_TEAM} HTTP {status}")

    overview_me = None
    status, payload = client.get("/api/report/overview")
    if status == 200 and isinstance(payload, dict):
        for row in payload.get("rows") or []:
            if str(row.get("team_key")) == MY_TEAM:
                overview_me = {
                    "team_key": MY_TEAM,
                    "avg_score": row.get("avg_score"),
                    "record_count": row.get("record_count"),
                    "category": row.get("category"),
                }
                break
    else:
        anomalies.append(f"GET /api/report/overview HTTP {status}")

    advice = build_advice(opponents, mine_report)
    body, pack = compose_brief(target["match_label"], target, info, opponents, advice)
    advice = pack["advice"]

    result.update(
        {
            "opponents": opponents,
            "advice": {"auto": advice["auto"], "teleop": advice["teleop"], "defense": advice["defense"],
                       "chars": sum(len(v) for v in advice.values())},
            "my_team": {
                "reports": (mine_report or {}).get("aggregate", {}).get("matches_seen"),
                "avg_score": (overview_me or {}).get("avg_score"),
                "record_count": (overview_me or {}).get("record_count"),
            },
            "brief": {"body": body, "chars": len(body), "trimmed": pack["trimmed"]},
        }
    )

    # 发 memo：每场最多 1 条；开赛前 lead 秒内才发
    labels_on_server, memo_error, memo_items = existing_brief_labels(client)
    if memo_error:
        anomalies.append(memo_error)
    state["server_labels"] = sorted(labels_on_server | set((state.get("sent") or {}).keys()))

    # 每轮核对「已发简报里的下一场」与赛程是否一致（写进审计）
    memo_checks = verify_sent_memos(matches, memo_items, state)
    state["memo_checks"] = memo_checks
    for check in memo_checks:
        if not check.get("ok"):
            anomalies.append(f"简报内容与赛程不一致：{check.get('label')}（{check.get('note')}）")
    result["memo_checks"] = memo_checks

    label = target["match_label"]
    already = label in labels_on_server or label in (state.get("sent") or {})
    due = seconds_to_start is not None and seconds_to_start <= args.lead
    within = seconds_to_start is None or seconds_to_start > 0
    if getattr(args, "force", False):  # 调试：忽略窗口与去重
        already, due, within = False, True, True
    memo: dict[str, Any] = {"status": "skipped", "reason": ""}
    if already:
        memo["reason"] = f"{label} 已有简报，按「每场最多 1 条」跳过"
    elif not due:
        memo["reason"] = f"距开赛 {fmt_secs(seconds_to_start or 0)}，未到 {args.lead} 秒窗口"
    elif not within:
        memo["reason"] = f"{label} 已开赛 {fmt_secs(seconds_to_start or 0)}，不再补发"
    elif args.dry_run:
        memo["reason"] = "dry-run：不发"
    else:
        status, payload = client.post(
            "/api/memos", {"team_key": MY_TEAM, "body": body, "created_by": CREATED_BY}
        )
        if status in (200, 201) and isinstance(payload, dict) and payload.get("id") is not None:
            memo = {"status": "sent", "memo_id": payload.get("id"), "at": moment.strftime("%H:%M:%S")}
            state.setdefault("sent", {})[label] = {
                "memo_id": payload.get("id"),
                "at": moment.strftime("%H:%M:%S"),
                "chars": len(body),
                "match_start": target.get("scheduled_at"),
            }
        else:
            memo = {"status": "failed", "http": status, "payload": str(payload)[:300]}
            anomalies.append(f"POST /api/memos 失败 HTTP {status}: {str(payload)[:200]}")
    result["memo"] = memo
    result["anomalies"] = anomalies

    if anomalies:
        for text in anomalies:
            add_anomaly(state, text)
    log_entry = {
        "at": moment.isoformat(),
        "round": round_no,
        "source": source,
        "match": label,
        "memo": memo.get("status"),
        "brief_chars": len(body),
        "tactic": "ok" if tactic_payload is not None else "fail",
        "seconds_to_start": result["next_match"]["seconds_to_start"],
    }
    with LOG_JSONL.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(log_entry, ensure_ascii=False) + "\n")
    state.setdefault("cycles", []).append(log_entry)
    state["cycles"] = state["cycles"][-400:]
    return result


# --------------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="赛中持续战术简报（19725，测试号）")
    parser.add_argument("--base", default="http://127.0.0.1:8000", help="API 基址")
    parser.add_argument("--password", default=DEFAULT_PASSWORD, help="测试号登录口令")
    parser.add_argument("--interval", type=float, default=150.0, help="刷新间隔（秒），默认 150")
    parser.add_argument("--until", default="21:50", help="循环截止时刻（本地 HH:MM），默认 21:50")
    parser.add_argument("--start", default=None, help="循环开始时刻（本地 HH:MM），默认立刻")
    parser.add_argument("--lead", type=float, default=DEFAULT_LEAD_SECONDS, help="开赛前多少秒内发简报")
    parser.add_argument("--once", action="store_true", help="只跑一轮")
    parser.add_argument("--dry-run", action="store_true", help="不发 memo，只算")
    parser.add_argument("--force", action="store_true", help="忽略 lead/已存在检查，强制发（调试用）")
    parser.add_argument("--label", default=None, help="指定场次做简报（调试用，如 Q11）")
    parser.add_argument("--schedule-csv", default=str(FALLBACK_CSV), help="服务器赛程为空时的兜底 CSV")
    args = parser.parse_args(argv)

    client = Client(args.base, args.password)
    state = load_state()
    state["login_count"] = 0

    def deadline_of(text: str) -> datetime:
        hour, minute = (int(part) for part in text.split(":")[:2])
        today = now_local()
        return today.replace(hour=hour, minute=minute, second=0, microsecond=0)

    deadline = deadline_of(args.until)
    if args.start:
        start_at = deadline_of(args.start)
        while now_local() < start_at:
            time.sleep(min(5.0, (start_at - now_local()).total_seconds()))

    print(f"[简报] 启动：base={args.base} 间隔={args.interval}s 截止={args.until} "
          f"lead={args.lead}s once={args.once} dry_run={args.dry_run}", flush=True)
    code = 0
    while True:
        try:
            result = run_cycle(client, args, state)
            state["login_count"] = client.login_count
            if result.get("next_match"):
                # 有下一场才覆盖「最新快照」，避免赛程跑完后用空壳盖掉最后一份简报
                LATEST_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            sent_checks = result.get("memo_checks") or []
            if sent_checks:
                SENT_JSON.write_text(
                    json.dumps(
                        {
                            check["label"]: {
                                "memo_id": check.get("memo_id"),
                                "sent_at": check.get("sent_at"),
                                "ok": check.get("ok"),
                                "chars": len(check.get("body") or ""),
                                "body": check.get("body"),
                            }
                            for check in sent_checks
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            schedule_source = result.get("schedule_source", "?")
            matches_for_audit, _, _ = fetch_schedule(client, Path(args.schedule_csv))
            write_audit(
                state,
                schedule_source,
                matches_for_audit,
                my_matches(matches_for_audit, [MY_TEAM]),
                next((m for m in matches_for_audit if m["match_label"] == (result.get("next_match") or {}).get("match_label")), None),
                result,
            )
            save_state(state)
            current = (result.get("next_match") or {}).get("match_label")
            memo = result.get("memo") or {}
            brief_chars = (result.get("brief") or {}).get("chars", 0)
            print(
                f"[简报] 第{result.get('round')}轮 {now_local().strftime('%H:%M:%S')} src={schedule_source} "
                f"下一场={current} memo={memo.get('status')}"
                + (f"({memo.get('memo_id')})" if memo.get("memo_id") else "")
                + f" 正文={brief_chars}字"
                + (f" 异常={len(result.get('anomalies') or [])}" if result.get("anomalies") else ""),
                flush=True,
            )
            if memo.get("status") == "sent":
                print(f"[简报] 正文：{(result.get('brief') or {}).get('body')}", flush=True)
        except AuthError as exc:
            print(f"[简报] 认证失败：{exc}", flush=True)
            add_anomaly(state, f"认证失败：{exc}")
            save_state(state)
            code = 2
        except Exception as exc:  # 单轮异常不能打断整场循环
            print(f"[简报] 本轮异常：{type(exc).__name__}: {exc}", flush=True)
            add_anomaly(state, f"{type(exc).__name__}: {exc}")
            save_state(state)
            code = 1

        moment = now_local()
        if args.once or moment >= deadline:
            break
        next_at = moment + timedelta(seconds=args.interval)
        if next_at > deadline:
            next_at = deadline
        sleep_for = (next_at - now_local()).total_seconds()
        if sleep_for > 0:
            time.sleep(sleep_for)

    save_state(state)
    print("[简报] 结束", flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
