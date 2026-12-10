#!/usr/bin/env python
"""fill_matchday.py —— 比赛日填表压测（t2 / fill-agent）。

按《整体流程测试指南》模拟真实比赛日：8 名队员（member_01..member_08）轮转，
按赛程顺序逐场填写三张表单，含并发突发、10s 硬节奏、弱网重试。

只打真实 HTTP 接口（不碰库）：
  - 场下沟通 off_field：40 队各 1 份（一队一份档案）+ 少量补充（换队员再交）
  - 场上观察 on_field：40 场 × 4 队，match_label=该场，同场 4 队小并发；场间 10s
  - 直接交流 direct：穿插若干
  - 并发突发：某场结束后一次并发 8 份
  - 弱网兜底：3 份先打关闭端口（连接失败）再重试；2 份先发未知字段（400）再修正重试

payload 一律按 backend/config/forms.json 的题型/边界生成，数值与
scripts/matchday_abilities.json 的能力系数正相关；每份随机留 15%~20% 字段
不出现（= 未观察，D-009），并记录 flagged / superseded 行为。

用法：
  python scripts/fill_matchday.py [--base http://127.0.0.1:8000]
                                  [--match-gap 10] [--no-sleep] [--report logs/fill_matchday_report.json]
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
import traceback
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO_ROOT / "backend" / "config"

MEMBERS_FILE = CONFIG_DIR / "members.json"
ABILITIES_FILE = REPO_ROOT / "scripts" / "matchday_abilities.json"

# 只用前 8 人；member_09 / member_10 留给用户手动测（不得使用）
USE_MEMBERS = 8

SEED = 20261210


# --------------------------------------------------------------------- HTTP
def http_post(url: str, body: dict, timeout: float = 60.0) -> dict:
    """POST JSON，返回 {status, body, error, ms}。任何异常都变成结构化结果，不抛出。"""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:  # 4xx / 5xx
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    except Exception as exc:  # 连接失败 / 超时 / 重置
        return {
            "status": 0,
            "body": None,
            "error": f"{type(exc).__name__}: {exc}",
            "ms": round((time.perf_counter() - started) * 1000, 1),
        }
    try:
        parsed = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        parsed = raw
    return {
        "status": status,
        "body": parsed,
        "error": None,
        "ms": round((time.perf_counter() - started) * 1000, 1),
    }


def http_get(url: str, timeout: float = 60.0) -> dict:
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    except Exception as exc:
        return {"status": 0, "body": None, "error": f"{type(exc).__name__}: {exc}",
                "ms": round((time.perf_counter() - started) * 1000, 1)}
    try:
        parsed = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        parsed = raw
    return {"status": status, "body": parsed, "error": None,
            "ms": round((time.perf_counter() - started) * 1000, 1)}


# ------------------------------------------------------------------ 生成器
class Gen:
    """按能力系数生成自洽 payload。"""

    def __init__(self, abilities: dict[str, dict], rng: random.Random) -> None:
        self.abilities = abilities
        self.rng = rng

    # -- 工具
    def _jitter(self, lo: float = 0.82, hi: float = 1.18) -> float:
        return self.rng.uniform(lo, hi)

    def _drop_some(self, payload: dict, keep_ratio: float = 0.82) -> dict:
        """随机留 15%~20% 字段不出现（= 未观察）。至少保留 6 个字段。"""
        keys = list(payload.keys())
        drop_n = int(round(len(keys) * (1 - keep_ratio)))
        drop_n = max(1, min(drop_n, len(keys) - 6))
        dropped = set(self.rng.sample(keys, drop_n))
        return {k: v for k, v in payload.items() if k not in dropped}

    # -- 场上观察（22 题）
    def on_field(self, team_key: str, match_label: str) -> tuple[dict, dict]:
        a = self.abilities[team_key]
        auto, score = a["auto_level"], a["score_level"]
        shoot, speed, defense = a["shoot_level"], a["speed_level"], a["defense_level"]
        rng = self.rng

        if auto > 0.72:
            auto_status = "complete"
        elif auto > 0.45:
            auto_status = "partial"
        elif auto > 0.20:
            auto_status = "moved_no_score"
        else:
            auto_status = "not_moved"

        if auto < 0.25:
            auto_path = "no_auto"
        else:
            auto_path = rng.choices(
                ["left_hive", "mid_collect", "right_hive"],
                weights=[1.0 + auto, 1.6 * auto + 0.4, 0.8 + auto],
            )[0]

        auto_balls = int(round(200 * 0.10 * auto * (0.4 + 0.6 * shoot) * self._jitter()))
        auto_tips = rng.choices([0, 1, 2, 3], weights=[3.0 - 2.0 * auto, 2.0 * auto + 0.4,
                                                       1.2 * auto, 0.5 * auto])[0]
        teleop_balls = int(round(200 * 0.55 * (0.5 * score + 0.5 * shoot) * self._jitter()))
        teleop_tips = rng.choices([0, 1, 2, 3, 4],
                                  weights=[2.6 - 1.6 * score, 2.2 * score + 0.3, 1.6 * score,
                                           0.9 * score, 0.4 * score])[0]
        teleop_score = int(round(500 * 0.32 * (0.6 * score + 0.4 * shoot) * self._jitter()))

        if shoot > 0.72:
            accuracy = "high"
        elif shoot > 0.45:
            accuracy = "medium"
        elif shoot > 0.15:
            accuracy = "low"
        else:
            accuracy = "no_shot"

        shoot_modes = ["ball_pollen"]
        if shoot > 0.45:
            shoot_modes.append("ball_nectar")

        methods = []
        if teleop_tips or auto_tips:
            methods.append("hive_tip")
        if shoot > 0.35:
            methods.append("flower")
        if rng.random() < 0.35:
            methods.append("garden")
        if rng.random() < 0.30 * score:
            methods.append("cell")
        if rng.random() < 0.45 + 0.3 * auto:
            methods.append("park")

        drivetrain = rng.choices(
            ["swerve", "mecanum", "x_drive", "tank", "unclear"],
            weights=[1.2 * score + 0.3, 2.0, 0.6, 0.9, 0.15],
        )[0]

        payload = {
            "auto_path_id": auto_path,
            "auto_status": auto_status,
            "auto_balls": max(0, min(200, auto_balls)),
            "auto_tips": max(0, min(3, auto_tips)),
            "teleop_balls": max(0, min(200, teleop_balls)),
            "teleop_tips": max(0, min(4, teleop_tips)),
            "flower_owned": score > 0.48,
            "can_push_garden": rng.random() < 0.42,
            "teleop_score": max(0, min(500, teleop_score)),
            "shot_accuracy": accuracy,
            "shoot_modes": shoot_modes,
            "can_shoot_large": bool(shoot > 0.6 and rng.random() < 0.85),
            "teleop_park": rng.random() < 0.40 + 0.40 * auto,
            "score_methods": methods or ["flower"],
            "drivetrain": drivetrain,
            "ball_jam": rng.random() < 0.22,
            "speed_rating": max(0, min(10, int(round(speed * 10)))),
            "defense_rating": max(0, min(10, int(round(defense * 10)))),
            "fault_observed": rng.random() < 0.14,
            "paths": [{"points": [[round(rng.random(), 3), round(rng.random(), 3)]
                                  for _ in range(rng.randint(2, 4))]}],
            "tap_points": {"points": [[round(rng.random(), 3), round(rng.random(), 3)]
                                      for _ in range(rng.randint(2, 5))]},
            "summary": (
                f"{team_key} 在 {match_label}：自动{auto_status}，"
                f"手动约 {teleop_balls} 球、{teleop_tips} 次蜂巢，投篮{accuracy}，"
                f"底盘 {drivetrain}。"
            ),
        }
        meta = {
            "abilities": {"score": score, "shoot": shoot, "auto": auto,
                          "speed": speed, "defense": defense},
            "expected": {
                "teleop_score": payload["teleop_score"],
                "teleop_balls": payload["teleop_balls"],
                "auto_balls": payload["auto_balls"],
            },
        }
        return self._drop_some(payload), meta

    # -- 场下沟通（12 题；图片字段 pit_photos 一律不填，避免伪造媒体）
    def off_field(self, team_key: str, note_tag: str = "") -> tuple[dict, dict]:
        a = self.abilities[team_key]
        score, shoot, auto = a["score_level"], a["shoot_level"], a["auto_level"]
        rng = self.rng

        launcher = rng.choices(
            ["flywheel", "catapult", "pusher", "none", "other"],
            weights=[1.0 + 2.0 * shoot, 0.8 + 1.2 * shoot, 0.7, 0.5, 0.2],
        )[0]
        methods = []
        if shoot > 0.35:
            methods.append("flower")
        if rng.random() < 0.5:
            methods.append("hive_tip")
        if rng.random() < 0.4:
            methods.append("garden")
        if rng.random() < 0.3:
            methods.append("cell")
        if rng.random() < 0.6:
            methods.append("park")

        payload = {
            "interview_source": rng.choices(
                ["captain", "programmer", "other_member", "coach", "no_interview"],
                weights=[2.5, 2.0, 1.5, 1.0, 0.6])[0],
            "launcher_type": launcher,
            "launcher_detail": (
                f"{'双' if rng.random() < 0.5 else '单'}飞轮 / {rng.randint(1, 3)} 电机，"
                f"射程约 {rng.randint(1, 4)} 米"
                if launcher in ("flywheel", "catapult")
                else "无发射机构，只推球"
            ),
            "robot_size": rng.choices(["18x18x18", "under_18", "unclear"],
                                      weights=[3.0, 1.2, 0.6])[0],
            "robot_weight_kg": rng.randint(9, 22),
            "drivetrain": rng.choices(["swerve", "mecanum", "x_drive", "tank", "other"],
                                      weights=[1.0 + 1.4 * score, 2.0, 0.5, 0.8, 0.2])[0],
            "score_methods": methods or ["flower"],
            "auto_capable": auto > 0.45,
            "teleop_park_capable": rng.random() < 0.55,
            "vision_capable": rng.random() < 0.30 + 0.35 * shoot,
            "oral_note": (
                f"Pits 访谈{note_tag}：他们说本场目标是稳定拿 "
                f"{rng.randint(1, 4)} 个球，弱点是自动阶段偶尔卡球。"
            ),
        }
        return self._drop_some(payload), {}

    # -- 直接交流（10 题；t_image 不填，避免伪造媒体）
    def direct(self, team_key: str) -> tuple[dict, dict]:
        rng = self.rng
        payload = {
            "t_single_choice": rng.choice(["opt_a", "opt_b", "opt_c"]),
            "t_multi_choice": rng.sample(["opt_a", "opt_b", "opt_c", "opt_d"],
                                         rng.randint(0, 4)),
            "t_number": rng.randint(0, 500),
            "t_number_small": rng.randint(0, 50),
            "t_boolean": rng.random() < 0.5,
            "t_text": f"直接交流-{team_key}-{rng.randint(1, 99)}",
            "t_text_long": (
                "多行文本测试：\n"
                f"第一行 —— 队伍 {team_key} 的口头说明；\n"
                "第二行含引号 \"双引号\" 与 '单引号'，还有制表符\t结束。\n"
                "第三行：中文标点，。！？"
            ),
            "t_paths": [{"points": [[round(rng.random(), 3), round(rng.random(), 3)]
                                    for _ in range(rng.randint(2, 4))]}],
            "t_tap_dots": {"points": [[round(rng.random(), 3), round(rng.random(), 3)]
                                      for _ in range(rng.randint(1, 10))]},
        }
        return self._drop_some(payload, keep_ratio=0.85), {}


# ------------------------------------------------------------------ 执行器
class Runner:
    def __init__(self, base: str, gen: Gen, members: list[dict], gap: float, do_sleep: bool,
                 report_path: Path) -> None:
        self.base = base.rstrip("/")
        self.gen = gen
        self.members = members
        self.gap = gap
        self.do_sleep = do_sleep
        self.report_path = report_path
        self.rng = gen.rng
        self.records: list[dict] = []
        self.failures: list[dict] = []
        self.retries: list[dict] = []
        self.t0 = time.perf_counter()
        self.phase_stats: dict[str, dict] = {}

    # -- 单次提交（含弱网/坏请求的故意失败 + 1 次重试）
    def submit(self, form_type: str, team_key: str, member: dict, payload: dict,
               match_label: str | None = None, *, mode: str = "normal") -> dict:
        body = {
            "form_type": form_type,
            "team_key": team_key,
            "submitter": member["name"],
            "payload": payload,
        }
        if match_label:
            body["match_label"] = match_label

        rec: dict[str, Any] = {
            "form_type": form_type,
            "team_key": team_key,
            "match_label": match_label,
            "submitter": member["name"],
            "member_key": member["key"],
            "mode": mode,
            "at": datetime.now().isoformat(timespec="milliseconds"),
            "payload_keys": sorted(payload.keys()),
            "payload": payload,
        }

        if mode == "netfail":
            # 故意打关闭端口：模拟弱网/断连，记录失败后重试 1 次
            dead = http_post("http://127.0.0.1:8001/api/responses", body, timeout=5.0)
            rec["attempt1"] = {"status": dead["status"], "error": dead["error"],
                               "ms": dead["ms"]}
            if dead["status"] != 0:
                self.failures.append({**rec, "phase": "netfail", "why": "expected_connection_failure"})
            res = http_post(f"{self.base}/api/responses", body)
            rec["retried"] = True
            self.retries.append({"kind": "netfail", "team_key": team_key,
                                 "form_type": form_type, "first": rec["attempt1"],
                                 "second_status": res["status"]})
        elif mode == "badpayload":
            # 故意发未知字段：期望 400 PAYLOAD_UNKNOWN_FIELD（不是 5xx），再修正重试
            bad = dict(payload)
            bad["zzz_bogus_field"] = 1
            bad_body = dict(body, payload=bad)
            first = http_post(f"{self.base}/api/responses", bad_body)
            rec["attempt1"] = {"status": first["status"],
                               "error": (first["body"] or {}).get("error")
                               if isinstance(first["body"], dict) else first["error"],
                               "ms": first["ms"]}
            res = http_post(f"{self.base}/api/responses", body)
            rec["retried"] = True
            self.retries.append({"kind": "badpayload", "team_key": team_key,
                                 "form_type": form_type,
                                 "first_status": first["status"],
                                 "first_error": rec["attempt1"]["error"],
                                 "second_status": res["status"]})
        else:
            res = http_post(f"{self.base}/api/responses", body)

        rec["status"] = res["status"]
        rec["ms"] = res["ms"]
        rec["error"] = res["error"]
        if isinstance(res["body"], dict):
            rec["id"] = res["body"].get("id")
            rec["superseded_ids"] = res["body"].get("superseded_ids") or []
            rec["pending_media"] = res["body"].get("pending_media")
            if res["body"].get("error"):
                rec["error"] = res["body"].get("error")
                rec["detail"] = res["body"].get("detail") or res["body"].get("message")
        self.records.append(rec)
        if res["status"] != 201:
            self.failures.append({**rec, "why": "non_201"})
        return rec

    def burst(self, jobs: list[tuple]) -> list[dict]:
        """并发提交。jobs = [(form_type, team_key, member, payload, match_label)]"""
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = [
                pool.submit(self.submit, ft, tk, m, pl, ml, mode="burst")
                for (ft, tk, m, pl, ml) in jobs
            ]
            return [f.result() for f in futures]

    def member(self, idx: int) -> dict:
        return self.members[idx % len(self.members)]

    # -- 阶段 1：场下沟通 40 份
    def phase_off_field(self, teams: list[str]) -> None:
        print("\n=== 阶段 1：场下沟通（40 队各 1 份，8 队员轮转）===")
        started = time.perf_counter()
        ok = 0
        for i, team in enumerate(teams):
            member = self.member(i)
            payload, _ = self.gen.off_field(team)
            rec = self.submit("off_field", team, member, payload)
            ok += rec["status"] == 201
            if (i + 1) % 10 == 0:
                print(f"  off_field {i + 1}/{len(teams)} 已提交（成功 {ok}）")
        self.phase_stats["off_field"] = {
            "submitted": len(teams), "ok": ok,
            "seconds": round(time.perf_counter() - started, 2),
        }
        print(f"  ✅ 场下沟通完成：{ok}/{len(teams)} 成功，"
              f"耗时 {self.phase_stats['off_field']['seconds']}s")

    # -- 阶段 2：场上观察 40 场（每场 4 队并发，场间 10s 硬节奏）
    def phase_on_field(self, matches: list[dict]) -> None:
        print(f"\n=== 阶段 2：场上观察（{len(matches)} 场 × 4 队，场间 {self.gap:g}s 硬节奏）===")
        started = time.perf_counter()
        match_ok: list[dict] = []
        direct_n = 0
        extra_off = 0
        burst_done = False
        burst_at = max(1, len(matches) // 2)  # 第 20 场后做一次 8 份并发突发
        teams_all = sorted({t for m in matches for t in (m["red_1"], m["red_2"],
                                                         m["blue_1"], m["blue_2"])})

        for idx, match in enumerate(matches):
            if idx > 0 and self.do_sleep:
                target = started + idx * self.gap
                wait = target - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
            label = match["match_label"]
            four = [match["red_1"], match["red_2"], match["blue_1"], match["blue_2"]]
            jobs = []
            for j, team in enumerate(four):
                member = self.member(idx * 4 + j)
                payload, _ = self.gen.on_field(team, label)
                jobs.append(("on_field", team, member, payload, label))
            recs = self.burst(jobs)
            ok = sum(1 for r in recs if r["status"] == 201)
            match_ok.append({"match_label": label, "teams": four, "ok": ok,
                             "statuses": [r["status"] for r in recs],
                             "t_rel_s": round(time.perf_counter() - started, 2),
                             "ids": [r.get("id") for r in recs]})
            print(f"  [{idx + 1:02d}/{len(matches)}] {label} 4 队并发 → "
                  f"{ok}/4 成功 状态={[r['status'] for r in recs]} "
                  f"耗时={max(r['ms'] for r in recs):.0f}ms")

            # 穿插 direct（约每 6 场一次）
            if idx % 6 == 3:
                team = self.rng.choice(teams_all)
                member = self.member(idx + 40)
                payload, _ = self.gen.direct(team)
                rec = self.submit("direct", team, member, payload)
                direct_n += 1
                print(f"      ↳ 穿插 direct team={team} submitter={member['name']} "
                      f"→ {rec['status']}")

            # 少量补充 off_field（换队员再交，测多提交人语义）
            if idx in (9, 24, 34):
                team = teams_all[(idx * 7) % len(teams_all)]
                member = self.member(idx + 50)
                payload, _ = self.gen.off_field(team, note_tag="（补充）")
                rec = self.submit("off_field", team, member, payload)
                extra_off += 1
                print(f"      ↳ 补充 off_field team={team} submitter={member['name']} "
                      f"→ {rec['status']} superseded={rec.get('superseded_ids')}")

            # 并发突发：8 份混合表单同时提交
            if idx == burst_at and not burst_done:
                burst_done = True
                bjobs = []
                for k in range(4):
                    team = teams_all[(k * 9 + 3) % len(teams_all)]
                    member = self.member(60 + k)
                    pl, _ = self.gen.direct(team)
                    bjobs.append(("direct", team, member, pl, None))
                for k in range(2):
                    team = teams_all[(k * 13 + 5) % len(teams_all)]
                    member = self.member(70 + k)
                    pl, _ = self.gen.off_field(team, note_tag="（突发）")
                    bjobs.append(("off_field", team, member, pl, None))
                for k in range(2):
                    team = teams_all[(k * 11 + 1) % len(teams_all)]
                    member = self.member(80 + k)
                    pl, _ = self.gen.direct(team)
                    bjobs.append(("direct", team, member, pl, None))
                bstart = time.perf_counter()
                brecs = self.burst(bjobs)
                bok = sum(1 for r in brecs if r["status"] == 201)
                print(f"  ⚡ 并发突发（8 份混合）→ {bok}/8 成功，"
                      f"耗时 {round((time.perf_counter() - bstart) * 1000)}ms，"
                      f"状态={[r['status'] for r in brecs]}")
                self.phase_stats["burst"] = {
                    "size": 8, "ok": bok,
                    "ms": round((time.perf_counter() - bstart) * 1000),
                    "statuses": [r["status"] for r in brecs],
                    "latency_ms": [r["ms"] for r in brecs],
                }
                direct_n += 6
                extra_off += 2

        # 阶段 3：弱网兜底（在场上观察之后做，避免打断硬节奏）
        print("\n=== 阶段 3：弱网兜底（故意失败 → 重试 1 次）===")
        weak_ok = 0
        for k, team in enumerate(teams_all[:3]):
            member = self.member(90 + k)
            payload, _ = self.gen.direct(team)
            rec = self.submit("direct", team, member, payload, mode="netfail")
            weak_ok += rec["status"] == 201
            print(f"  netfail team={team}: 首次={rec['attempt1']['status']} "
                  f"({rec['attempt1']['error']}) 重试={rec['status']}")
        for k, team in enumerate(teams_all[3:5]):
            member = self.member(93 + k)
            payload, _ = self.gen.off_field(team, note_tag="（坏请求）")
            rec = self.submit("off_field", team, member, payload, mode="badpayload")
            weak_ok += rec["status"] == 201
            print(f"  badpayload team={team}: 首次={rec['attempt1']['status']} "
                  f"({rec['attempt1']['error']}) 重试={rec['status']}")
        self.phase_stats["weak_net"] = {"attempts": 5, "ok_after_retry": weak_ok,
                                        "detail": self.retries[-5:]}
        direct_n += 3
        extra_off += 2

        self.phase_stats["on_field"] = {
            "matches": len(matches), "ok_matches": sum(1 for m in match_ok if m["ok"] == 4),
            "seconds": round(time.perf_counter() - started, 2),
            "direct_interleaved": direct_n, "off_field_extra": extra_off,
            "per_match": match_ok,
        }
        print(f"  ✅ 场上观察完成：{self.phase_stats['on_field']['ok_matches']}/{len(matches)} "
              f"场 4 队全成功，耗时 {self.phase_stats['on_field']['seconds']}s")

    # -- 汇总
    def summary(self) -> dict:
        by_type: dict[str, dict] = {}
        for rec in self.records:
            stat = by_type.setdefault(rec["form_type"], {"total": 0, "ok": 0, "ms": []})
            stat["total"] += 1
            stat["ok"] += rec["status"] == 201
            stat["ms"].append(rec["ms"])
        for stat in by_type.values():
            ms = stat.pop("ms")
            stat["ms_avg"] = round(statistics.mean(ms), 1) if ms else None
            stat["ms_max"] = max(ms) if ms else None
        statuses: dict[int, int] = {}
        for rec in self.records:
            statuses[rec["status"]] = statuses.get(rec["status"], 0) + 1
        five_xx = [r for r in self.records if 500 <= (r["status"] or 0) < 600]
        superseded_total = sum(len(r.get("superseded_ids") or []) for r in self.records)
        return {
            "by_type": by_type,
            "statuses": {str(k): v for k, v in sorted(statuses.items())},
            "five_xx": len(five_xx),
            "five_xx_samples": five_xx[:5],
            "non_201": len(self.failures),
            "superseded_total": superseded_total,
            "submitters": sorted({r["submitter"] for r in self.records}),
            "members_used": sorted({r["member_key"] for r in self.records}),
            "retries": self.retries,
            "elapsed_s": round(time.perf_counter() - self.t0, 1),
            "phase_stats": self.phase_stats,
        }


# ------------------------------------------------------------------ 验证
def verify(base: str, matches: list[dict], baseline: dict | None = None) -> dict:
    print("\n=== 验证：服务端回读 ===")
    out: dict[str, Any] = {}
    # 1) 每场 4 队都有 on_field
    missing = []
    for match in matches:
        url = f"{base}/api/responses?mode=all_records&form_type=on_field&match_label={match['match_label']}&limit=100"
        res = http_get(url)
        items = (res["body"] or {}).get("items") or []
        teams = sorted({i["team_key"] for i in items})
        want = sorted([match["red_1"], match["red_2"], match["blue_1"], match["blue_2"]])
        if not set(want).issubset(set(teams)):
            missing.append({"match_label": match["match_label"], "got": teams, "want": want})
    out["on_field_matches_with_4_teams"] = len(matches) - len(missing)
    out["on_field_matches_total"] = len(matches)
    out["on_field_missing"] = missing

    # 2) 各表条数（本脚本新增 = 当前 - 运行前基线）
    for ft in ("on_field", "off_field", "direct"):
        res = http_get(f"{base}/api/responses?mode=all_records&form_type={ft}&limit=500")
        body = res["body"] or {}
        total = body.get("total")
        out[f"server_{ft}_records"] = total
        if baseline is not None:
            base_n = baseline.get(ft, 0)
            out[f"added_{ft}"] = (total or 0) - base_n
    res = http_get(f"{base}/api/responses?mode=current_profile&limit=500")
    out["server_off_field_current_profiles"] = (res["body"] or {}).get("total")

    # 3) 总览
    res = http_get(f"{base}/api/report/overview")
    body = res["body"] or {}
    rows = body.get("rows") or []
    out["overview_status"] = res["status"]
    out["overview_rows"] = len(rows)
    out["overview_teams_with_records"] = sum(1 for r in rows if (r.get("record_count") or 0) > 0)
    out["overview_columns"] = body.get("columns")

    # 4) 被标记（越界）记录数 —— 期望 0
    res = http_get(f"{base}/api/responses?mode=all_records&flagged=true&limit=500")
    out["flagged_records"] = (res["body"] or {}).get("total")

    # 5) 健康
    res = http_get(f"{base}/api/health")
    out["health"] = res["status"]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--match-gap", type=float, default=10.0)
    ap.add_argument("--no-sleep", action="store_true")
    ap.add_argument("--report", default=str(REPO_ROOT / "logs" / "fill_matchday_report.json"))
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    members_all = json.loads(MEMBERS_FILE.read_text(encoding="utf-8"))
    members = members_all[:USE_MEMBERS]
    abilities = json.loads(ABILITIES_FILE.read_text(encoding="utf-8"))
    rng = random.Random(SEED)
    gen = Gen(abilities, rng)

    matches_res = http_get(f"{args.base}/api/matches")
    matches = sorted((matches_res["body"] or {}).get("items") or [],
                     key=lambda m: (m.get("match_no") or 0, m.get("scheduled_at") or ""))
    if not matches:
        print(f"❌ 取不到赛程：{matches_res}")
        return 2
    teams = sorted({t for m in matches for t in (m["red_1"], m["red_2"], m["blue_1"], m["blue_2"])})

    print("=" * 78)
    print(f"比赛日填表压测  base={args.base}")
    print(f"赛程 {len(matches)} 场（{matches[0]['match_label']} → {matches[-1]['match_label']}）"
          f"，队伍 {len(teams)} 支")
    print(f"队员 {len(members)} 人：{[m['key'] for m in members]}（member_09/10 保留给用户）")
    print(f"场间节奏 {args.match_gap:g}s，sleep={'on' if not args.no_sleep else 'OFF'}")
    print("=" * 78)

    runner = Runner(args.base, gen, members, args.match_gap, not args.no_sleep,
                    Path(args.report))
    runner.phase_off_field(teams)
    runner.phase_on_field(matches)
    summary = runner.summary()
    verification = verify(args.base, matches)

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "base": args.base,
        "match_gap_s": args.match_gap,
        "summary": summary,
        "verification": verification,
        "records": runner.records,
    }
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                 encoding="utf-8")

    print("\n" + "=" * 78)
    print("汇总")
    for ft, stat in summary["by_type"].items():
        print(f"  {ft:9s} 提交 {stat['total']:3d} 成功 {stat['ok']:3d} "
              f"平均 {stat['ms_avg']}ms 最大 {stat['ms_max']}ms")
    print(f"  状态码分布 {summary['statuses']}")
    print(f"  5xx={summary['five_xx']}  非201={summary['non_201']}  "
          f"被覆盖(superseded)={summary['superseded_total']}")
    print(f"  提交人 {summary['submitters']}")
    print(f"  总耗时 {summary['elapsed_s']}s")
    print("验证：")
    for k, v in verification.items():
        if k == "on_field_missing":
            print(f"  {k}: {len(v)} 场不符")
        else:
            print(f"  {k}: {v}")
    print(f"\n报告已写入 {args.report}")
    ok = (summary["five_xx"] == 0
          and verification.get("on_field_matches_with_4_teams") == len(matches)
          and verification.get("overview_status") == 200)
    print("结果：" + ("✅ 通过" if ok else "❌ 有异常，见报告"))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(3)
