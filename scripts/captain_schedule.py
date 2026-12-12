"""Captain 用：生成 20:02 起每 150 秒一场的 40 场赛程（4 队/场），并校验约束。

构造：40 队 = (x, y)，x∈0..9，y∈0..3；第 r 轮（0..3）组 g = { x + r*y ≡ g (mod 10) }。
任意两队最多同场一次 → 每队 4 场的 12 个同场队全不同。
用法：
  python scripts/captain_schedule.py check
  python scripts/captain_schedule.py upload --at 20:00:00
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8000"
PASSWORD = "test19725"
TEAMS = [str(n) for n in list(range(10000, 10039)) + [19725]]
OUR = "19725"
FIRST = datetime(2026, 12, 12, 20, 2, 0)  # naive local
GAP = 150  # seconds
CSV_PATH = ROOT / "data" / "captain_schedule.csv"
JSON_PATH = ROOT / "data" / "captain_schedule.json"


def cell(team: str) -> tuple[int, int]:
    i = TEAMS.index(team)
    return i % 10, i // 10


def build() -> list[dict]:
    rounds = []
    for r in range(4):
        groups = {g: [] for g in range(10)}
        for t in TEAMS:
            x, y = cell(t)
            groups[(x + r * y) % 10].append(t)
        # 19725 所在组固定排最前，便于 Q1/Q11/Q21/Q31
        ours = next(g for g, members in groups.items() if OUR in members)
        order = [ours] + [g for g in range(10) if g != ours]
        for g in order:
            members = groups[g]
            assert len(members) == 4, (r, g, members)
            rounds.append({"r": r, "g": g, "members": members, "our_color": ["red", "blue", "red", "blue"][r]})
    matches = []
    for idx, item in enumerate(rounds):
        members = item["members"]
        if OUR in members:
            partner = next(t for t in members if t != OUR)
            opp = [t for t in members if t not in (OUR, partner)]
            if item["our_color"] == "red":
                red, blue = [OUR, partner], opp
            else:
                red, blue = opp, [OUR, partner]
        else:
            ordered = sorted(members)
            red, blue = ordered[:2], ordered[2:]
        start = FIRST + timedelta(seconds=GAP * idx)
        matches.append(
            {
                "match_label": f"Q{idx + 1}",
                "match_no": idx + 1,
                "scheduled_at": start.strftime("%Y-%m-%d %H:%M:%S"),
                "red_1": red[0],
                "red_2": red[1],
                "blue_1": blue[0],
                "blue_2": blue[1],
            }
        )
    return matches


def check(matches: list[dict]) -> None:
    assert len(matches) == 40, len(matches)
    seen: dict[str, list[str]] = {t: [] for t in TEAMS}
    for m in matches:
        teams = [m["red_1"], m["red_2"], m["blue_1"], m["blue_2"]]
        assert len(set(teams)) == 4, m
        for t in teams:
            assert t in seen, (t, m)
            seen[t].append(m["match_label"])
        for t in teams:
            others = [x for x in teams if x != t]
            seen[t].append("co:" + ",".join(others))
        # 时间
        start = datetime.strptime(m["scheduled_at"], "%Y-%m-%d %H:%M:%S")
        assert start == FIRST + timedelta(seconds=GAP * (m["match_no"] - 1)), m
    for t, items in seen.items():
        labels = [x for x in items if not x.startswith("co:")]
        assert len(labels) == 4, (t, labels)
        co = set()
        for x in items:
            if x.startswith("co:"):
                for z in x[3:].split(","):
                    assert z not in co, (t, z)
                    co.add(z)
        assert len(co) >= 12, (t, len(co))
    our = [m for m in matches if OUR in (m["red_1"], m["red_2"], m["blue_1"], m["blue_2"])]
    assert len(our) == 4, our
    red = sum(1 for m in our if OUR in (m["red_1"], m["red_2"]))
    assert red == 2, red
    print("CHECK OK: 40 matches, 4 teams/match, 4 matches/team, 12 distinct co-teams/team, 19725 4 matches (2 red 2 blue)")
    for m in our:
        print("OUR:", m["match_label"], m["scheduled_at"], "R" if OUR in (m["red_1"], m["red_2"]) else "B",
              [m["red_1"], m["red_2"]], "vs", [m["blue_1"], m["blue_2"]])


def write(matches: list[dict]) -> None:
    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    cols = ["match_label", "match_no", "scheduled_at", "red_1", "red_2", "blue_1", "blue_2"]
    with CSV_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(matches)
    JSON_PATH.write_text(json.dumps(matches, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", CSV_PATH, JSON_PATH)


def login() -> str:
    r = httpx.post(f"{BASE}/api/auth/login", json={"password": PASSWORD}, timeout=10)
    r.raise_for_status()
    return r.json()["token"]


def upload() -> None:
    token = login()
    with CSV_PATH.open("rb") as f:
        r = httpx.post(
            f"{BASE}/api/matches/import",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": (CSV_PATH.name, f, "text/csv")},
            timeout=30,
        )
    print("import", r.status_code, r.text[:800])
    r.raise_for_status()
    r2 = httpx.get(f"{BASE}/api/matches?upcoming=1", headers={"Authorization": f"Bearer {token}"}, timeout=15)
    print("upcoming", r2.status_code, r2.text[:400])


def wait_until(at: str) -> None:
    target = datetime.strptime(at, "%H:%M:%S").replace(year=2026, month=12, day=12)
    while True:
        now = datetime.now()
        delta = (target - now).total_seconds()
        print(f"[{now:%H:%M:%S}] wait {delta:.1f}s", flush=True)
        if delta <= 0:
            break
        time.sleep(min(max(delta - 0.5, 0.2), 10))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check", "write", "upload", "wait-upload"])
    ap.add_argument("--at", default="20:00:00")
    args = ap.parse_args()
    ms = build()
    if args.cmd in ("check",):
        check(ms)
        write(ms)
    elif args.cmd == "write":
        check(ms)
        write(ms)
    elif args.cmd == "upload":
        write(ms)
        upload()
    else:
        write(ms)
        wait_until(args.at)
        upload()
