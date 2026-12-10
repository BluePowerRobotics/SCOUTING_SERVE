#!/usr/bin/env python
"""seed_rounds.py —— 给 40 支队伍铺一份「人人打满 N 场」的完整赛程。

与 seed_schedule.py 的差别：
  - seed_schedule 按 4 队切块，队伍数不是 4 的倍数时会漏掉尾巴（39 支就漏 3 支）；
  - 本脚本按「每轮把全队洗牌后每 4 支一场」生成，队伍数不是 4 的倍数时
    把余数补进最后一场的对手位（同一轮里允许某队出现两次），保证**覆盖率 100%**。

用法：
    python scripts/seed_rounds.py                    # 40 队 · 每队 4 场
    python scripts/seed_rounds.py --rounds 6         # 每队 6 场
    python scripts/seed_rounds.py --prefix R --start-no 300
退出码：0 = 全员覆盖；1 = 有队伍没上场或导入失败。
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

MY_TEAM = "19725"
CN_TZ = timezone(timedelta(hours=8))


def http(base: str, method: str, path: str, body: bytes | None = None,
         headers: dict | None = None) -> tuple[int, object]:
    req = urllib.request.Request(base + path, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return exc.code, raw.decode("utf-8", "replace")


def http_csv(base: str, path: str, filename: str, text: str) -> tuple[int, object]:
    boundary = "----seed" + filename.replace(".", "")
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/csv\r\n\r\n"
    ).encode() + text.encode("utf-8-sig") + f"\r\n--{boundary}--\r\n".encode()
    return http(base, "POST", path, body,
                {"Content-Type": f"multipart/form-data; boundary={boundary}"})


def build_quads(pool: list[str], rounds: int, rnd: random.Random) -> list[list[str]]:
    """每轮洗牌后按 4 支一场切；余数补进最后一场，保证全员覆盖。"""
    quads: list[list[str]] = []
    for _ in range(rounds):
        order = pool[:]
        rnd.shuffle(order)
        # 余数 1~3 支：把最后一场的对手位补上，宁可让个别队多打一场
        tail = len(order) % 4
        if tail:
            order += order[: 4 - tail]
        for i in range(0, len(order), 4):
            quads.append(order[i:i + 4])
    return quads


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--rounds", type=int, default=4, help="每支队伍打几场")
    ap.add_argument("--prefix", default="R", help="场次名前缀")
    ap.add_argument("--start-no", type=int, default=100)
    ap.add_argument("--seed", type=int, default=20261210)
    args = ap.parse_args()

    rnd = random.Random(args.seed)
    base = args.base.rstrip("/")

    status, teams_body = http(base, "GET", "/api/teams?limit=500")
    if status != 200 or not isinstance(teams_body, dict):
        print(f"[失败] 读队伍失败 HTTP {status}")
        return 1
    all_keys = [str(t["team_key"]) for t in teams_body.get("items", [])]
    if len(all_keys) < 4:
        print(f"[失败] 队伍只有 {len(all_keys)} 支，先跑 scripts/seed_scale.py")
        return 1
    print(f"[准备] 队伍 {len(all_keys)} 支 · 每队 {args.rounds} 场")

    quads = build_quads(all_keys, args.rounds, rnd)

    # 我方固定在每轮第一场，方便简报的「下一场」始终有对手可挑
    per_round = (len(all_keys) + 3) // 4
    for r in range(args.rounds):
        first = r * per_round
        if first >= len(quads):
            break
        quads[first] = [MY_TEAM] + [k for k in quads[first] if k != MY_TEAM][:3]

    start = datetime(2026, 12, 12, 9, 0, tzinfo=CN_TZ)
    rows = ["match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2"]
    for idx, quad in enumerate(quads):
        no = args.start_no + idx
        when = start + timedelta(minutes=30 * idx)
        rows.append(
            f"{args.prefix}-{no},{no},{when.strftime('%Y-%m-%d %H:%M')},"
            f"{quad[0]},{quad[1]},{quad[2]},{quad[3]}"
        )

    status, body = http_csv(base, "/api/matches/import", "schedule.csv", "\n".join(rows) + "\n")
    print(f"[导入] HTTP {status} -> "
          f"{json.dumps(body, ensure_ascii=False)[:300] if isinstance(body, dict) else body}")
    if status != 200:
        return 1

    covered = {slot for quad in quads for slot in quad}
    missing = sorted(k for k in all_keys if k not in covered)
    counts = {k: sum(k in q for q in quads) for k in all_keys}
    print(f"[覆盖] 上场队伍 {len(covered)} / {len(all_keys)}，未上场 {missing if missing else '无'}")
    print(f"[场次] 共 {len(quads)} 场；每队出场次数 min={min(counts.values())} "
          f"max={max(counts.values())}")

    status, matches = http(base, "GET", "/api/matches?limit=500")
    if status == 200 and isinstance(matches, dict):
        ours = [
            m["match_label"] for m in matches.get("items", [])
            if MY_TEAM in (m.get("red_1"), m.get("red_2"), m.get("blue_1"), m.get("blue_2"))
        ]
        print(f"[赛程] 库内共 {matches.get('total')} 场；我方出场 {len(ours)} 场：{ours[:8]}")
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
