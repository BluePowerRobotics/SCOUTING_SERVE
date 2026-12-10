#!/usr/bin/env python
"""seed_schedule.py —— 给已有队伍库铺一份「所有队伍都上场」的完整赛程。

与 seed_scale.py 的分工：
  - seed_scale 负责铺队伍 + 一份只让部分队伍出场的简易赛程；
  - 本脚本只补赛程：按 4 队一场轮转，保证**每一支队伍都至少出场一次**，
    并且我方（默认 19725）在赛程里出现多次、分布在不同时段，
    这样战术简报的「下一场」才有前后场次可挑，也能验证跨场次汇总。

用法：
    python scripts/seed_schedule.py                 # 打 127.0.0.1:8000
    python scripts/seed_schedule.py --rounds 3      # 每队打 3 场
    python scripts/seed_schedule.py --prefix S      # 场次名 S-201 起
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
    return http(
        base, "POST", path, body,
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--rounds", type=int, default=3, help="每支队伍打几场")
    ap.add_argument("--prefix", default="S", help="场次名前缀（S-201…）")
    ap.add_argument("--start-no", type=int, default=201)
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
    others = [k for k in all_keys if k != MY_TEAM]
    print(f"[准备] 队伍 {len(all_keys)} 支（含我方 {MY_TEAM}）")

    # 轮转：把所有队伍切成 4 队一组，每组打一场；打满 rounds 轮
    pool = others[:]
    rnd.shuffle(pool)
    quads: list[list[str]] = []
    for _ in range(args.rounds):
        for i in range(0, len(pool) - 3, 4):
            quads.append(pool[i:i + 4])
        rnd.shuffle(pool)  # 下一轮换搭档，避免固定对手

    # 我方插入前 3 场：红 1，配三个不同队伍
    our_slots = quads[:3]
    for idx, quad in enumerate(our_slots):
        quad[0] = MY_TEAM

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
    print(f"[导入] HTTP {status} -> {json.dumps(body, ensure_ascii=False)[:300] if isinstance(body, dict) else body}")
    if status != 200:
        return 1

    covered = {slot for quad in quads for slot in quad}
    missing = [k for k in all_keys if k not in covered]
    print(f"[覆盖] 上场队伍 {len(covered)} / {len(all_keys)}，未上场 {missing if missing else '无'}")

    status, matches = http(base, "GET", "/api/matches?limit=500")
    if status == 200 and isinstance(matches, dict):
        total = matches.get("total")
        ours = [
            m["match_label"] for m in matches.get("items", [])
            if MY_TEAM in (m.get("red_1"), m.get("red_2"), m.get("blue_1"), m.get("blue_2"))
        ]
        print(f"[赛程] 共 {total} 场；我方出场 {len(ours)} 场：{ours[:8]}")
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
