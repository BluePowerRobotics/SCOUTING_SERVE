#!/usr/bin/env python
"""seed_matchday.py —— 一场完整 FTC 资格赛比赛日的播种脚本（40 队 / 40 场 / 能力系数）。

规格（《整体流程测试指南》第 5 条 + 本次任务书）：
  - 队伍：10000, 10001, ..., 10038（39 支）+ 19725（我方）= 40 支；
  - 赛程：Q1..Q40 共 40 场，每场 4 个队位 → 160 队位 = 40 队 × 4，**每队恰好出场 4 次**；
  - 19725 的 4 场里，队友 + 对手合计 12 个队号**两两不重复**；
  - 能力系数：每队用 random.Random(f"team-{team_key}") 锚定抽 5 个 0~1 维度，
    写 scripts/matchday_abilities.json 供填表 agent 生成自洽数据。

构造方式：4 轮 × 10 场 × 4 队。每轮每队恰好出现 1 次 → 天然满足「每队 4 场」。
19725 每轮占一场，其 3 个同场队伍从 12 支「预约对手」里按轮取 3 支（跨轮不重复）；
每轮剩下的 36 支（9 支预约 + 27 支普通）洗牌后切成 9 场。

用法：
    python scripts/seed_matchday.py                 # 全流程：队伍 → 赛程 → 校验 → abilities
    python scripts/seed_matchday.py --dry-run       # 只生成 CSV / abilities，不碰接口
    python scripts/seed_matchday.py --date 2026-12-10 --start 09:00
退出码：0 = 全部校验通过；1 = 有校验失败。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MY_TEAM = "19725"
OTHER_TEAMS = [str(10000 + i) for i in range(39)]  # 10000..10038
ALL_TEAMS = OTHER_TEAMS + [MY_TEAM]
ROUNDS = 4
MATCHES_PER_ROUND = 10
RESERVED = 12  # 19725 的 4 场 × 3 个同场队伍
SEED = 20261210
CN_OFFSET = timedelta(hours=8)


# --------------------------------------------------------------------- HTTP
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


def post_csv(base: str, path: str, filename: str, text: str) -> tuple[int, object]:
    boundary = "----seedmatchday" + filename.replace(".", "")
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/csv\r\n\r\n"
    ).encode() + text.encode("utf-8-sig") + f"\r\n--{boundary}--\r\n".encode()
    return http(base, "POST", path, body,
                {"Content-Type": f"multipart/form-data; boundary={boundary}"})


# ---------------------------------------------------------------- 赛程构造
def build_schedule(rnd: random.Random) -> list[list[str]]:
    """返回 40 个四元组（每场 4 个队号），满足全部硬规格。"""
    reserved = rnd.sample(OTHER_TEAMS, RESERVED)      # 19725 的 12 个同场队伍
    ordinary = [k for k in OTHER_TEAMS if k not in reserved]  # 27 支

    quads: list[list[str]] = []
    for r in range(ROUNDS):
        # 每轮取 3 支未用过的预约队伍，与 19725 同场（跨轮不重复）
        trio = reserved[r * 3:(r + 1) * 3]
        assert len(trio) == 3, "预约队伍不足"
        # 本轮剩下的 36 支 = 12 支预约里本轮没跟 19725 同场的 9 支 + 27 支普通队。
        # 预约队「除自己那一轮外每轮都在普通场」→ 每队 1 + 3 = 4 场，普通队每轮都在 → 4 场。
        rest = [k for k in reserved if k not in trio] + ordinary
        assert len(rest) == 36, f"第 {r} 轮剩余队伍数 {len(rest)} != 36"

        my_quad = [MY_TEAM, *trio]
        # 我方位置按轮轮转：红1 / 红2 / 蓝1 / 蓝2，让表单与简报都覆盖到不同阵营
        pos = r % 4
        my_quad = [my_quad[(i - pos) % 4] for i in range(4)]
        quads.append(my_quad)

        rnd.shuffle(rest)
        for i in range(0, len(rest), 4):
            quads.append(rest[i:i + 4])
    return quads


def check_schedule(quads: list[list[str]]) -> list[str]:
    """硬规格自检，返回问题清单（空 = 通过）。"""
    problems: list[str] = []
    if len(quads) != 40:
        problems.append(f"场次数 {len(quads)} != 40")
    counts = {k: sum(k in q for q in quads) for k in ALL_TEAMS}
    bad = {k: v for k, v in counts.items() if v != ROUNDS}
    if bad:
        problems.append(f"出场次数不为 {ROUNDS} 的队伍：{bad}")
    for idx, quad in enumerate(quads, start=1):
        if len(quad) != 4 or len(set(quad)) != 4:
            problems.append(f"第 {idx} 场队伍不合法：{quad}")
        unknown = [k for k in quad if k not in ALL_TEAMS]
        if unknown:
            problems.append(f"第 {idx} 场出现未知队号：{unknown}")
    mine = [q for q in quads if MY_TEAM in q]
    if len(mine) != 4:
        problems.append(f"19725 出场 {len(mine)} 场 != 4")
    seen: list[str] = []
    for quad in mine:
        seen.extend([k for k in quad if k != MY_TEAM])
    if len(seen) != 12:
        problems.append(f"19725 的队友/对手共 {len(seen)} 个队号 != 12")
    if len(set(seen)) != len(seen):
        dup = sorted({k for k in seen if seen.count(k) > 1})
        problems.append(f"19725 的队友/对手有重复：{dup}")
    return problems


def schedule_csv(quads: list[list[str]], day: str, start_hm: str) -> str:
    hh, mm = (int(x) for x in start_hm.split(":"))
    base = datetime.strptime(f"{day} {hh:02d}:{mm:02d}", "%Y-%m-%d %H:%M")
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["match_label", "match_no", "scheduled_at",
                     "red_1", "red_2", "blue_1", "blue_2"])
    for idx, quad in enumerate(quads, start=1):
        when = base + timedelta(minutes=6 * (idx - 1))
        writer.writerow([f"Q{idx}", idx, when.strftime("%Y-%m-%d %H:%M"), *quad])
    return out.getvalue()


def teams_csv() -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["team_number", "team_name", "city", "organization"])
    for key in OTHER_TEAMS:
        n = int(key)
        writer.writerow([key, f"队伍{key}", "测试市", f"测试中学 {n - 10000 + 1} 队"])
    writer.writerow([MY_TEAM, "我方19725", "测试市", "本队"])
    return out.getvalue()


# ------------------------------------------------------------- 能力系数
def team_profile(team_key: str) -> dict[str, float]:
    """与 scripts/simulate_matchday.py 的 team_profile() 同口径（锚定随机数）。"""
    anchor = random.Random(f"team-{team_key}")
    return {
        "score_level": round(anchor.uniform(0.15, 0.92), 3),
        "auto_level": round(anchor.uniform(0.10, 0.90), 3),
        "defense_level": round(anchor.uniform(0.0, 1.0), 3),
        "speed_level": round(anchor.uniform(0.0, 1.0), 3),
        "shoot_level": round(anchor.uniform(0.0, 1.0), 3),
    }


# ------------------------------------------------------------------ 校验
def verify(base: str, quads: list[list[str]]) -> list[str]:
    problems: list[str] = []
    status, teams = http(base, "GET", "/api/teams?limit=500")
    if status != 200 or not isinstance(teams, dict):
        problems.append(f"GET /api/teams 失败：HTTP {status}")
        return problems
    total_teams = teams.get("total")
    keys = {str(t["team_key"]) for t in teams.get("items", [])}
    print(f"[验证] GET /api/teams total={total_teams} items={len(keys)}")
    if total_teams != 40 or len(keys) != 40:
        problems.append(f"队伍数 {total_teams} != 40")
    missing = sorted(set(ALL_TEAMS) - keys)
    extra = sorted(keys - set(ALL_TEAMS))
    if missing:
        problems.append(f"缺队伍：{missing}")
    if extra:
        problems.append(f"多出队伍：{extra}")

    status, matches = http(base, "GET", "/api/matches?limit=500")
    if status != 200 or not isinstance(matches, dict):
        problems.append(f"GET /api/matches 失败：HTTP {status}")
        return problems
    items = matches.get("items", [])
    print(f"[验证] GET /api/matches total={matches.get('total')} items={len(items)}")
    if matches.get("total") != 40 or len(items) != 40:
        problems.append(f"场次数 {matches.get('total')} != 40")

    counts: dict[str, int] = {k: 0 for k in ALL_TEAMS}
    for m in items:
        for slot in ("red_1", "red_2", "blue_1", "blue_2"):
            key = m.get(slot)
            if key in counts:
                counts[key] += 1
    bad = {k: v for k, v in counts.items() if v != ROUNDS}
    print(f"[验证] 每队出场次数 min={min(counts.values())} max={max(counts.values())} "
          f"distinct={sorted(set(counts.values()))}")
    if bad:
        problems.append(f"出场次数 != {ROUNDS}：{bad}")

    mine = [m for m in items
            if MY_TEAM in (m.get("red_1"), m.get("red_2"), m.get("blue_1"), m.get("blue_2"))]
    seen: list[str] = []
    detail = []
    for m in sorted(mine, key=lambda x: x.get("match_no") or 0):
        quad = [m.get("red_1"), m.get("red_2"), m.get("blue_1"), m.get("blue_2")]
        others = [k for k in quad if k and k != MY_TEAM]
        seen.extend(others)
        detail.append(f"{m['match_label']}({'/'.join(str(x) for x in quad)})")
    print(f"[验证] 19725 出场 {len(mine)} 场：" + ", ".join(detail))
    print(f"[验证] 19725 的队友/对手 {len(seen)} 个：{seen}（去重后 {len(set(seen))}）")
    if len(mine) != 4:
        problems.append(f"19725 出场 {len(mine)} 场 != 4")
    if len(seen) != 12 or len(set(seen)) != 12:
        problems.append(f"19725 的队友/对手不满足 12 个互不重复：{seen}")

    status, up = http(base, "GET", "/api/matches?upcoming=1")
    if status == 200 and isinstance(up, dict):
        u = up.get("upcoming")
        if u:
            print(f"[验证] 下一场我方：{u.get('match_label')} @ {u.get('scheduled_at')} "
                  f"opponents={[o['team_key'] for o in u.get('opponents', [])]} "
                  f"allies={[a['team_key'] for a in u.get('allies', [])]}")
        else:
            problems.append(f"upcoming 为空：{up.get('upcoming_note')}")
    return problems


# ------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--start", default="09:00", help="首场本地时间 HH:MM")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--dry-run", action="store_true", help="只写文件，不调用接口")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    rnd = random.Random(args.seed)
    quads = build_schedule(rnd)
    problems = check_schedule(quads)
    print(f"[构造] 场次 {len(quads)}；本地自检：{'通过' if not problems else problems}")
    if problems:
        return 1

    # 落盘（data/ 已在 .gitignore 里，不进仓库）
    seed_dir = ROOT / "data" / "seed"
    seed_dir.mkdir(parents=True, exist_ok=True)
    (seed_dir / "teams.csv").write_text(teams_csv(), encoding="utf-8-sig")
    (seed_dir / "schedule.csv").write_text(
        schedule_csv(quads, args.date, args.start), encoding="utf-8-sig")
    print(f"[落盘] {seed_dir / 'teams.csv'}")
    print(f"[落盘] {seed_dir / 'schedule.csv'}")

    abilities = {key: team_profile(key) for key in ALL_TEAMS}
    ab_path = ROOT / "scripts" / "matchday_abilities.json"
    ab_path.write_text(
        json.dumps(abilities, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(f"[能力] 写入 {ab_path}（{len(abilities)} 队）")
    if args.dry_run:
        return 0

    # 1) 队伍
    status, body = post_csv(base, "/api/teams/import", "teams.csv",
                            (seed_dir / "teams.csv").read_text(encoding="utf-8-sig"))
    print(f"[导入队伍] HTTP {status} -> {json.dumps(body, ensure_ascii=False)[:300] if isinstance(body, dict) else body}")
    if status != 200:
        return 1

    # 2) 赛程
    status, body = post_csv(base, "/api/matches/import", "schedule.csv",
                            (seed_dir / "schedule.csv").read_text(encoding="utf-8-sig"))
    print(f"[导入赛程] HTTP {status} -> {json.dumps(body, ensure_ascii=False)[:400] if isinstance(body, dict) else body}")
    if status != 200:
        return 1
    if isinstance(body, dict) and (body.get("skipped") or body.get("warnings")):
        print(f"[警告] skipped={body.get('skipped')} warnings={body.get('warnings')}")

    # 3) 校验
    problems = verify(base, quads)
    if problems:
        print("[失败] " + "; ".join(problems))
        return 1
    print("[成功] 40 队 / 40 场 / 每队 4 场 / 19725 同场 12 队互不重复 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
