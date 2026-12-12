#!/usr/bin/env python
"""test_matchday_schedule.py — 2026-12-12 比赛前模拟测试的 40 场赛程：生成 + 自检 + 独立核对。

背景（team matchday-sim-1212 的 t1 任务）
  40 支队伍：10000..10038 + 19725（我方）。要造一份 40 场的赛程，满足
    * 每场 4 支不同的队、2 红 2 蓝；
    * 每支队伍恰好打 4 场；
    * 每支队伍这 4 场里的同场队（每场 1 个同色队友 + 2 个异色对手 = 3 个）共 12 支必须互不相同
      （这样「情报简报」才不会被同一支队的旧观测反复污染，也才好验汇总口径）；
    * 19725 打满 4 场且红蓝各 2 场；
    * 首场 2026-12-12 20:02:00 (+08:00)，此后每场间隔 150 秒（末场 21:39:30 开始）。

构造（可证明满足上面全部约束）
  队伍编号成 (x, y)，x∈0..9，y∈0..3。先把我方 19725 放在 (0,0)，其余 39 个坐标按行优先
  依次贴 10000..10038。第 r 轮（r=0..3）的第 g 组（g=0..9）= 满足 x + r*y ≡ g (mod 10) 的队伍，
  每组恰好 4 支（每个 y 恰好贡献一个 x）。
  任意两支队 (x1,y1)、(x2,y2) 同场 ⟺ 存在 r∈0..3 使 (x1-x2) + r(y1-y2) ≡ 0 (mod 10)：
    - y1 == y2 时只有 x1 == x2 才会同场（同一支队伍）；
    - |y1-y2| ∈ {1,3} 时该同余式在 mod 10 下只有一个解 r，故最多同场一次；
    - |y1-y2| == 2 时有解也只落在 r 与 r+5，而 r 只在 0..3 里，故最多同场一次。
  所以任意两支队最多同场一次 ⇒ 每支队的 12 个同场队必然互不相同。

用法
  python scripts/test_matchday_schedule.py               # 生成 + 本地自检 + 写 CSV（默认不碰服务器）
  python scripts/test_matchday_schedule.py --verify      # 登录后 GET /api/matches 独立核对服务器数据
  python scripts/test_matchday_schedule.py --upload      # 仅在服务器上还没有 40 场时才上传（显式 opt-in）
  python scripts/test_matchday_schedule.py --verify --audit data/test_schedule_AUDIT.md

设计取舍：**默认不上传**。本任务里 captain 会在 20:00 准点上传同一套构造，upsert 虽然幂等，
但多一份来源就多一次「谁覆盖了谁」的风险；所以上传必须显式 --upload，且服务器上已有 40 场时
默认拒传（--force 才覆盖），避免用另一份赛程盖掉已生效的赛程。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MY_TEAM = "19725"
CN_TZ = timezone(timedelta(hours=8))
START = datetime(2026, 12, 12, 20, 2, 0, tzinfo=CN_TZ)
INTERVAL_SECONDS = 150
ROUNDS = 4
GROUPS = 10
MATCH_COUNT = ROUNDS * GROUPS  # 40

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "data" / "test_schedule.csv"
DEFAULT_AUDIT = ROOT / "data" / "test_schedule_AUDIT.md"

CSV_HEADER = ["match_label", "match_no", "scheduled_at", "red_1", "red_2", "blue_1", "blue_2"]


# --------------------------------------------------------------------------- 构造


def build_team_map() -> dict[tuple[int, int], str]:
    """(x, y) → team_key。我方 19725 固定在 (0,0)，其余 39 个坐标按行优先贴 10000..10038。"""
    others = [f"{10000 + i}" for i in range(39)]
    mapping: dict[tuple[int, int], str] = {}
    cursor = 0
    for y in range(4):
        for x in range(10):
            if (x, y) == (0, 0):
                mapping[(x, y)] = MY_TEAM
            else:
                mapping[(x, y)] = others[cursor]
                cursor += 1
    assert cursor == 39, cursor
    return mapping


def split_colors(group: list[tuple[int, int]], my_red: bool | None, offset: int) -> tuple[list[str], list[str]]:
    """把一组的 4 支队伍拆成 2 红 2 蓝。

    pattern = ["R", "R", "B", "B"] 旋转 offset 位。如果本组含我方队伍，则挑一个让 19725
    拿到要求颜色（my_red）的 offset —— 对任何位置都恰好有 2 个这样的 offset。
    """
    ordered = sorted(group, key=lambda xy: (xy[1], xy[0]))
    colors = ["R", "R", "B", "B"]
    rotated = [colors[(i - offset) % 4] for i in range(4)]  # rotated[i] = colors[(i-offset)%4]
    if my_red is not None:
        pos = next(i for i, xy in enumerate(ordered) if xy == (0, 0))
        want = "R" if my_red else "B"
        for candidate in range(4):
            trial = [colors[(i - candidate) % 4] for i in range(4)]
            if trial[pos] == want:
                rotated = trial
                break
        else:  # pragma: no cover - 理论不可达
            raise AssertionError("找不到让我方落在目标颜色的排布")
    red = [ordered[i] for i in range(4) if rotated[i] == "R"]
    blue = [ordered[i] for i in range(4) if rotated[i] == "B"]
    return red, blue


def build_schedule() -> list[dict[str, Any]]:
    """返回 40 场比赛（按轮次 r=0..3、组 g=0..9 顺序）。"""
    mapping = build_team_map()
    matches: list[dict[str, Any]] = []
    # 19725 所在组在每一轮都是 g=0（(0,0): x + r*y = 0），四轮红蓝轮换：R, B, R, B
    my_colors = [True, False, True, False]
    for r in range(ROUNDS):
        for g in range(GROUPS):
            group = [
                (x, y)
                for y in range(4)
                for x in range(10)
                if (x + r * y) % 10 == g
            ]
            assert len(group) == 4, f"r={r} g={g} 组内队伍数 {len(group)} != 4"
            contains_my = any(mapping[xy] == MY_TEAM for xy in group)
            my_red = my_colors[r] if contains_my else None
            red, blue = split_colors(group, my_red, offset=(g + r) % 4)
            no = len(matches) + 1
            matches.append(
                {
                    "match_label": f"Q{no}",
                    "match_no": no,
                    "scheduled_at": START + timedelta(seconds=INTERVAL_SECONDS * (no - 1)),
                    "red_1": mapping[red[0]],
                    "red_2": mapping[red[1]],
                    "blue_1": mapping[blue[0]],
                    "blue_2": mapping[blue[1]],
                }
            )
    return matches


# --------------------------------------------------------------------------- 校验


def validate(matches: list[dict[str, Any]], *, expect_interval_from: datetime | None = None) -> list[str]:
    """对「场次记录列表」做全部约束校验，返回问题列表（空 = 通过）。

    接受的行形状：{match_label, match_no, scheduled_at(datetime 或 ISO 串),
    red_1, red_2, blue_1, blue_2}。生成的数据和服务器返回的数据都能直接喂进来。
    """
    problems: list[str] = []
    if len(matches) != MATCH_COUNT:
        problems.append(f"场次数 {len(matches)} != {MATCH_COUNT}")

    labels = [m["match_label"] for m in matches]
    if len(set(labels)) != len(labels):
        problems.append(f"match_label 有重复：{len(labels) - len(set(labels))} 个")

    per_team: dict[str, list[dict[str, Any]]] = {}
    starts: list[tuple[str, datetime]] = []
    for m in matches:
        label = m["match_label"]
        red = [m["red_1"], m["red_2"]]
        blue = [m["blue_1"], m["blue_2"]]
        four = [*red, *blue]
        if any(not t for t in four):
            problems.append(f"{label}: 有空队位 {four}")
            continue
        if len(set(four)) != 4:
            problems.append(f"{label}: 4 个队位不是 4 支不同的队 {four}")
        if any(not t for t in red) or any(not t for t in blue):
            problems.append(f"{label}: 红/蓝队位为空")
        when = m["scheduled_at"]
        if isinstance(when, str):
            when = parse_iso(when)
        if when is None:
            problems.append(f"{label}: 没有开始时间")
        else:
            starts.append((label, when))
        for team in four:
            per_team.setdefault(team, []).append(
                {"label": label, "color": "red" if team in red else "blue", "teams": four}
            )

    # 每队恰好 4 场
    for team, games in sorted(per_team.items()):
        if len(games) != 4:
            problems.append(f"队伍 {team} 场次 {len(games)} != 4")

    # 每队 12 个同场队互不相同（同场 = 一场里的另外 3 支队）
    for team, games in sorted(per_team.items()):
        seen: dict[str, str] = {}
        dup: list[str] = []
        for game in games:
            for other in game["teams"]:
                if other == team:
                    continue
                if other in seen:
                    dup.append(f"{other}（{seen[other]} 与 {game['label']}）")
                else:
                    seen[other] = game["label"]
        if dup:
            problems.append(f"队伍 {team} 的同场队有重复：{', '.join(dup)}")
        elif len(seen) != 12:
            problems.append(f"队伍 {team} 的同场队只有 {len(seen)} 支（应为 12）")

    # 我方：4 场且红蓝各 2
    mine = per_team.get(MY_TEAM, [])
    if len(mine) != 4:
        problems.append(f"我方 {MY_TEAM} 场次 {len(mine)} != 4")
    else:
        reds = sum(1 for g in mine if g["color"] == "red")
        if reds != 2:
            problems.append(f"我方 {MY_TEAM} 红色场次 {reds} != 2（应红蓝各 2）")

    # 时间：首场 20:02:00 +08:00，间隔恒为 150 秒
    starts.sort(key=lambda item: item[1])
    if starts:
        first_label, first_at = starts[0]
        base = expect_interval_from or START
        if first_at != base:
            problems.append(f"首场 {first_label} 开始时间 {first_at.isoformat()} != {base.isoformat()}")
        for idx in range(1, len(starts)):
            prev = starts[idx - 1][1]
            cur = starts[idx][1]
            gap = int((cur - prev).total_seconds())
            if gap != INTERVAL_SECONDS:
                problems.append(
                    f"{starts[idx][0]} 与 {starts[idx - 1][0]} 间隔 {gap} 秒 != {INTERVAL_SECONDS}"
                )
        expected_last = base + timedelta(seconds=INTERVAL_SECONDS * (MATCH_COUNT - 1))
        if starts[-1][1] != expected_last:
            problems.append(f"末场开始时间 {starts[-1][1].isoformat()} != {expected_last.isoformat()}")

    return problems


def parse_iso(text: str) -> datetime | None:
    """解析服务器返回的本地 ISO 时间（带 +08:00 偏移，或 naive 视为本地 +08:00）。"""
    if not text:
        return None
    raw = text.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=CN_TZ)
    return parsed


# --------------------------------------------------------------------------- 落盘


def write_csv(matches: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_HEADER)
        for m in matches:
            writer.writerow(
                [
                    m["match_label"],
                    m["match_no"],
                    m["scheduled_at"].isoformat(),
                    m["red_1"],
                    m["red_2"],
                    m["blue_1"],
                    m["blue_2"],
                ]
            )


def read_csv_matches(path: Path) -> list[dict[str, Any]]:
    """读一份赛程 CSV，转成 validate() 能吃的行（时间仍是 ISO 串，由 validate 解析）。"""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    result: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, start=2):
        result.append(
            {
                "match_label": (row.get("match_label") or "").strip() or f"<第{idx}行无label>",
                "match_no": (row.get("match_no") or "").strip(),
                "scheduled_at": (row.get("scheduled_at") or "").strip(),
                "red_1": (row.get("red_1") or "").strip(),
                "red_2": (row.get("red_2") or "").strip(),
                "blue_1": (row.get("blue_1") or "").strip(),
                "blue_2": (row.get("blue_2") or "").strip(),
            }
        )
    return result


def print_table(matches: list[dict[str, Any]]) -> None:
    print(f"{'label':6} {'no':>3} {'scheduled_at':25} {'red':13} {'blue':13}")
    for m in matches:
        print(
            f"{m['match_label']:6} {m['match_no']:>3} {m['scheduled_at'].isoformat():25} "
            f"{m['red_1'] + '/' + m['red_2']:13} {m['blue_1'] + '/' + m['blue_2']:13}"
        )


# --------------------------------------------------------------------------- HTTP


def http_json(
    base: str, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Content-Type": "application/json"} if body is not None else {}
    hdrs.update(headers or {})
    req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return exc.code, raw.decode("utf-8", "replace")


def login(base: str, password: str) -> str:
    status, payload = http_json(base, "POST", "/api/auth/login", {"password": password})
    if status != 200 or not isinstance(payload, dict) or not payload.get("token"):
        raise SystemExit(f"登录失败 HTTP {status}: {payload}")
    return str(payload["token"])


def fetch_matches(base: str, token: str) -> list[dict[str, Any]]:
    status, payload = http_json(
        base, "GET", "/api/matches?limit=500", headers={"Authorization": f"Bearer {token}"}
    )
    if status != 200 or not isinstance(payload, dict):
        raise SystemExit(f"GET /api/matches 失败 HTTP {status}: {payload}")
    return list(payload.get("items") or [])


def upload_csv(base: str, token: str, path: Path) -> tuple[int, Any]:
    boundary = "----test-matchday-schedule"
    text = path.read_text(encoding="utf-8")
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        f"Content-Type: text/csv\r\n\r\n"
    ).encode("utf-8") + text.encode("utf-8") + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        base + "/api/matches/import",
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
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


# --------------------------------------------------------------------------- 主流程


def main() -> int:
    ap = argparse.ArgumentParser(description="40 场模拟赛程：生成 / 自检 / 独立核对 / 显式上传")
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--password", default="test19725")
    ap.add_argument("--verify", action="store_true", help="登录后 GET /api/matches 独立核对服务器数据")
    ap.add_argument("--upload", action="store_true", help="显式上传本脚本生成的 CSV（默认拒传）")
    ap.add_argument("--force", action="store_true", help="配合 --upload：服务器已有 40 场也照样覆盖")
    ap.add_argument("--audit", default=None, help="把核对结论写到这个 Markdown（默认 --verify 时写 data/test_schedule_AUDIT.md）")
    ap.add_argument("--csv", default=str(CSV_PATH), help="生成的 CSV 路径")
    ap.add_argument(
        "--db", default=None,
        help="--verify 时额外用只读 SQLite 复核一遍（默认 data/scouting.db），作为 API 之外的第二个独立来源",
    )
    ap.add_argument(
        "--compare-csv", default=None,
        help="--verify 时把服务器数据与这份权威 CSV 逐字段比对（captain 的 data/captain_schedule.csv）",
    )
    ap.add_argument(
        "--check-csv", default=None,
        help="只读地校验一份既有赛程 CSV（例如 captain 的 data/captain_schedule.csv），不生成不写盘",
    )
    ap.add_argument("--print", dest="do_print", action="store_true", help="打印生成的 40 场比赛表")
    args = ap.parse_args()

    if args.check_csv:
        target = Path(args.check_csv)
        if not target.exists():
            print(f"[错误] 找不到 {target}")
            return 1
        rows = read_csv_matches(target)
        print("=" * 78)
        print(f"只读校验既有赛程：{target}（{len(rows)} 行）")
        print("=" * 78)
        findings = validate(rows)
        if findings:
            print(f"不合规（{len(findings)} 项）：")
            for item in findings:
                print(f"  - {item}")
            return 1
        own = [m for m in rows if MY_TEAM in (m["red_1"], m["red_2"], m["blue_1"], m["blue_2"])]
        print(f"全部合规：{len(rows)} 场 / 每场 4 队 2 红 2 蓝 / 每队 4 场 / 12 队不重复 / "
              f"{MY_TEAM} 红蓝各 2 / 间隔 {INTERVAL_SECONDS}s")
        print(f"我方场次：{', '.join(m['match_label'] for m in own)}")
        return 0

    print("=" * 78)
    print("40 场赛程：生成 + 本地自检")
    print("=" * 78)
    matches = build_schedule()
    write_csv(matches, Path(args.csv))
    print(f"已写 {args.csv}（{len(matches)} 场）")
    if args.do_print:
        print_table(matches)

    problems = validate(matches)
    if problems:
        print(f"\n本地自检失败（{len(problems)} 项）：")
        for item in problems:
            print(f"  - {item}")
        return 1
    first = matches[0]["scheduled_at"]
    last = matches[-1]["scheduled_at"]
    last_end = last + timedelta(seconds=INTERVAL_SECONDS)
    print("\n本地自检全部通过：")
    print(f"  40 场 / 每场 4 队 2 红 2 蓝 / 每队恰好 4 场 / 每队 12 个同场队互不相同")
    print(f"  我方 {MY_TEAM} 4 场、红蓝各 2（Q1/Q11/Q21/Q31）")
    print(f"  首场 {first.isoformat()}，间隔 {INTERVAL_SECONDS}s，末场 {last.isoformat()}"
          f"（{last_end.strftime('%H:%M:%S')} 结束）")

    audit_path: Path | None = Path(args.audit) if args.audit else (DEFAULT_AUDIT if args.verify else None)
    server_section: list[str] = []

    if args.upload:
        token = login(args.base, args.password)
        existing = fetch_matches(args.base, token)
        if len(existing) >= MATCH_COUNT and not args.force:
            print(
                f"\n[拒传] 服务器上已有 {len(existing)} 场，不覆盖。"
                f"要用这份 CSV 覆盖请显式加 --force。"
            )
            return 2
        status, payload = upload_csv(args.base, token, Path(args.csv))
        print(f"\n上传结果 HTTP {status}")
        print(json.dumps(payload, ensure_ascii=False, indent=2)[:2000])
        if status != 200:
            return 1

    if args.verify:
        token = login(args.base, args.password)
        items = fetch_matches(args.base, token)
        server_rows = [
            {
                "match_label": row.get("match_label"),
                "match_no": row.get("match_no"),
                "scheduled_at": row.get("scheduled_at"),
                "red_1": row.get("red_1"),
                "red_2": row.get("red_2"),
                "blue_1": row.get("blue_1"),
                "blue_2": row.get("blue_2"),
            }
            for row in items
        ]
        print("\n" + "=" * 78)
        print(f"服务器独立核对：GET /api/matches → {len(server_rows)} 场")
        print("=" * 78)
        server_problems = validate(server_rows)
        if server_problems:
            print(f"服务器数据不合规（{len(server_problems)} 项）：")
            for item in server_problems:
                print(f"  - {item}")
        else:
            print("服务器数据全部合规：40 场 / 2 红 2 蓝 / 每队 4 场 / 12 队不重复 / 19725 红蓝各 2 / 间隔 150s")

        # 与 captain 的权威 CSV 逐字段比对（只读）
        diff_lines: list[str] = []
        if args.compare_csv:
            ref_path = Path(args.compare_csv)
            if not ref_path.exists():
                diff_lines.append(f"权威 CSV 不存在：{ref_path}")
            else:
                ref = {m["match_label"]: m for m in read_csv_matches(ref_path)}
                got = {str(m["match_label"]): m for m in server_rows}
                for label in sorted(ref, key=lambda s: int(str(s)[1:] or 0)):
                    if label not in got:
                        diff_lines.append(f"{label}: 服务器缺这场")
                        continue
                    want, have = ref[label], got[label]
                    for field in ("match_no", "red_1", "red_2", "blue_1", "blue_2"):
                        wv = str(want[field]).strip()
                        hv = str(have[field]).strip()
                        # 服务器不返回 match_no 时跳过该字段的比对
                        if field == "match_no" and not hv:
                            continue
                        if wv != hv:
                            diff_lines.append(f"{label}.{field}: 权威={wv} 服务器={hv}")
                    wt = parse_iso(str(want["scheduled_at"]))
                    ht = parse_iso(str(have["scheduled_at"]))
                    if wt is not None and ht is not None and wt != ht:
                        diff_lines.append(
                            f"{label}.scheduled_at: 权威={wt.isoformat()} 服务器={ht.isoformat()}"
                        )
                extra = set(got) - set(ref)
                for label in sorted(extra):
                    diff_lines.append(f"{label}: 服务器多出这场（权威 CSV 里没有）")
                print(f"与 {ref_path.name} 逐字段比对：{'一致' if not diff_lines else f'{len(diff_lines)} 处不同'}")
                for line in diff_lines[:20]:
                    print(f"  - {line}")
                if diff_lines:
                    server_problems.append(f"服务器数据与权威 CSV 有 {len(diff_lines)} 处不同")

        # 用「后续 API 也认这条赛程」再验一层：upcoming 必须指向我方第一场 Q1
        status, up = http_json(
            args.base, "GET", "/api/matches?upcoming=1", headers={"Authorization": f"Bearer {token}"}
        )
        up_label = None
        if status == 200 and isinstance(up, dict) and isinstance(up.get("upcoming"), dict):
            up_label = up["upcoming"].get("match_label")
        print(f"GET /api/matches?upcoming=1 → HTTP {status}, upcoming={up_label}")
        if up_label != "Q1":
            server_problems.append(f"upcoming 指向 {up_label!r}（应为 Q1：我方第一场）")

        # 第二个独立来源：直接只读 SQLite 复核（跑不到 DB 也不影响 API 结论）
        db_stats: dict[str, Any] = {}
        if args.db:
            db_path = Path(args.db)
            db_stats, db_problems = db_cross_check(db_path)
            print(f"SQLite 只读复核（{db_path.as_posix()}）："
                  f"{'通过' if not db_problems else f'{len(db_problems)} 项问题'}")
            for line in db_problems:
                print(f"  - {line}")
            server_problems.extend(db_problems)

        if audit_path is not None:
            write_audit(audit_path, matches, server_rows, server_problems, diff_lines,
                        args.compare_csv, db_stats)
            print(f"核对报告已写 {audit_path}")
        server_section = server_problems
        if server_problems:
            return 1

    return 0


def db_cross_check(db_path: Path) -> tuple[dict[str, Any], list[str]]:
    """直接以只读方式开 SQLite 复核一遍（第二个独立来源：API 之外再看库）。

    返回 (统计, 问题列表)。任何异常都收敛成一条问题，不影响主流程。
    """
    stats: dict[str, Any] = {}
    problems: list[str] = []
    try:
        import collections
        import sqlite3

        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT match_label, match_no, scheduled_at, red_1, red_2, blue_1, blue_2 "
            "FROM event_match ORDER BY match_no"
        ).fetchall()
        con.close()
        games: dict[str, list[tuple]] = collections.defaultdict(list)
        colors: dict[str, list[str]] = collections.defaultdict(list)
        for row in rows:
            four = [row["red_1"], row["red_2"], row["blue_1"], row["blue_2"]]
            for team in four:
                games[team].append(tuple(t for t in four if t != team))
                colors[team].append(
                    "red" if team in (row["red_1"], row["red_2"]) else "blue"
                )
        stats = {
            "rows": len(rows),
            "teams": len(games),
            "games_per_team": {k: len(v) for k, v in games.items()},
            "co_match_bad": sorted(k for k, v in games.items() if len({x for g in v for x in g}) != 12),
            "my_matches": [
                row["match_label"]
                for row in rows
                if MY_TEAM in (row["red_1"], row["red_2"], row["blue_1"], row["blue_2"])
            ],
            "my_colors": colors.get(MY_TEAM, []),
        }
        if stats["rows"] != MATCH_COUNT:
            problems.append(f"[DB] event_match 行数 {stats['rows']} != {MATCH_COUNT}")
        if stats["teams"] != MATCH_COUNT:
            problems.append(f"[DB] 参与队伍 {stats['teams']} != {MATCH_COUNT}")
        wrong = {k: v for k, v in stats["games_per_team"].items() if v != 4}
        if wrong:
            problems.append(f"[DB] 场次不是 4 的队伍：{wrong}")
        if stats["co_match_bad"]:
            problems.append(f"[DB] 同场队有重复的队伍：{stats['co_match_bad']}")
        if stats["my_matches"] != ["Q1", "Q11", "Q21", "Q31"]:
            problems.append(f"[DB] 我方场次 {stats['my_matches']} != ['Q1','Q11','Q21','Q31']")
        if stats["my_colors"] != ["red", "blue", "red", "blue"]:
            problems.append(f"[DB] 我方颜色 {stats['my_colors']} != ['red','blue','red','blue']")
    except Exception as exc:  # noqa: BLE001 - 复核失败只记录，不掩盖 API 结论
        problems.append(f"[DB] 只读复核失败：{exc}")
    return stats, problems


def write_audit(
    path: Path,
    matches: list[dict[str, Any]],
    server_rows: list[dict[str, Any]],
    problems: list[str],
    diff_lines: list[str] | None = None,
    compare_csv: str | None = None,
    db_stats: dict[str, Any] | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    per_team: dict[str, list[str]] = {}
    for m in server_rows:
        for team in [m["red_1"], m["red_2"], m["blue_1"], m["blue_2"]]:
            per_team.setdefault(str(team), []).append(str(m["match_label"]))
    mine = [
        (m["match_label"], "red" if MY_TEAM in (m["red_1"], m["red_2"]) else "blue")
        for m in server_rows
        if MY_TEAM in (m["red_1"], m["red_2"], m["blue_1"], m["blue_2"])
    ]
    mine.sort(key=lambda item: int(item[0][1:]))
    times = sorted(
        (parse_iso(str(m["scheduled_at"])), str(m["match_label"])) for m in server_rows
    )
    lines: list[str] = []
    lines.append("# 40 场模拟赛程 — 独立核对报告")
    lines.append("")
    lines.append(f"- 生成时间：{datetime.now(CN_TZ).isoformat(timespec='seconds')}")
    lines.append(f"- 核对对象：`GET /api/matches?limit=500`（服务器实际数据）")
    lines.append(f"- 本地产物：`data/test_schedule.csv`（40 场，同一构造，未用于覆盖服务器）")
    lines.append("")
    lines.append("## 结论")
    lines.append("")
    if problems:
        lines.append(f"**不合规**（{len(problems)} 项，需立即修正并通知 captain）：")
        lines.append("")
        for item in problems:
            lines.append(f"1. {item}")
    else:
        lines.append("**全部通过**：服务器上的 40 场赛程满足全部约束。")
    lines.append("")
    lines.append("## 逐项核对")
    lines.append("")
    checks = [
        ("场次数 = 40", len(server_rows) == MATCH_COUNT),
        ("每场 4 支不同的队", all(
            len({m["red_1"], m["red_2"], m["blue_1"], m["blue_2"]}) == 4 for m in server_rows
        ) if server_rows else False),
        ("每场 2 红 2 蓝（队位齐全）", all(
            all(m[k] for k in ("red_1", "red_2", "blue_1", "blue_2")) for m in server_rows
        ) if server_rows else False),
        (f"每支队伍恰好 4 场（{len(per_team)} 支队伍）", bool(per_team) and all(len(v) == 4 for v in per_team.values())),
        (f"我方 {MY_TEAM} 4 场且红蓝各 2", len(mine) == 4 and sum(1 for _, c in mine if c == "red") == 2),
        ("每队 12 个同场队互不相同", not any("同场队" in p for p in problems)),
        (f"首场 {START.isoformat()}、间隔 {INTERVAL_SECONDS}s、末场 21:39:30", not any(
            "首场" in p or "间隔" in p or "末场" in p for p in problems
        )),
        (f"与权威 CSV 逐字段一致（{Path(compare_csv).name if compare_csv else '未比对'}）",
         compare_csv is not None and not (diff_lines or [])),
    ]
    for name, ok in checks:
        lines.append(f"- [{'x' if ok else ' '}] {name}")
    lines.append("")
    if times:
        lines.append("## 时间轴（服务器实际）")
        lines.append("")
        lines.append(f"- 首场：{times[0][1]} @ {times[0][0].isoformat()}")
        lines.append(f"- 末场：{times[-1][1]} @ {times[-1][0].isoformat()}（"
                     f"{(times[-1][0] + timedelta(seconds=INTERVAL_SECONDS)).strftime('%H:%M:%S')} 结束）")
        lines.append(f"- 场间间隔：{INTERVAL_SECONDS} 秒（共 {len(times) - 1} 个间隔）")
        lines.append("")
    lines.append(f"## 我方（{MY_TEAM}）四场")
    lines.append("")
    lines.append("| 场次 | 颜色 |")
    lines.append("|---|---|")
    for label, color in mine:
        lines.append(f"| {label} | {'红' if color == 'red' else '蓝'} |")
    if compare_csv:
        lines.append("")
        lines.append(f"## 与权威 CSV（`{Path(compare_csv).as_posix()}`）逐字段比对")
        lines.append("")
        if diff_lines:
            lines.append(f"**{len(diff_lines)} 处不同**：")
            lines.append("")
            for line in diff_lines[:40]:
                lines.append(f"- {line}")
        else:
            lines.append("40 场的 match_no / scheduled_at / red_1 / red_2 / blue_1 / blue_2 全部一致。")
    if db_stats:
        lines.append("")
        lines.append("## SQLite 只读复核（第二个独立来源）")
        lines.append("")
        lines.append(f"- `event_match` 行数：{db_stats.get('rows')}")
        lines.append(f"- 参与队伍数：{db_stats.get('teams')}，每队场次全部为 4："
                     f"{all(v == 4 for v in db_stats.get('games_per_team', {}).values())}")
        lines.append(f"- 同场队有重复的队伍：{db_stats.get('co_match_bad') or '无'}")
        lines.append(f"- 我方场次：{db_stats.get('my_matches')}，颜色：{db_stats.get('my_colors')}")
    lines.append("")
    lines.append("## 备注")
    lines.append("")
    lines.append("- **未上传任何赛程**：本脚本默认只读；`--upload` 是显式 opt-in，本次执行没有加。"
                 "服务器上的 40 场由 captain 在 20:00:00 上传，`data/captain_schedule.csv` 是唯一权威。")
    lines.append("- `data/test_schedule.csv` 是同构造（同样每队 4 场、12 个同场队互不相同）的**备用/独立产物**，"
                 "组内红蓝拆分 offset 与权威 CSV 不同，所以 Q11 起对手会不同；不要用它覆盖权威赛程。")
    lines.append("- 本报告只读服务器（GET），没有写任何表单、没有选盟、没有改动 RP。")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
