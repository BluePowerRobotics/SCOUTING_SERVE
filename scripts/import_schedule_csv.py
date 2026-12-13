#!/usr/bin/env python
"""import_schedule_csv.py —— 把官方赛程 CSV 导进**正在运行**的服务（走真接口）。

为什么单独一个脚本：
  官方赛程是赛事方打印的 PDF/纸质表，现场要人手动转成 CSV。
  转完直接甩给脚本，导入前后都做同口径校验，避免「少一行 / 队号打错一位」这种
  在比赛日才发现的错误：导入前先数「24 支队每队 6 场」，导入后再回读接口对一遍。

用法（仓库根目录）::

    python scripts/import_schedule_csv.py data/seed/schedule_official_2026-12-13.csv --dry-run
    python scripts/import_schedule_csv.py data/seed/schedule_official_2026-12-13.csv

口令来源（按顺序取第一个可用的）：
  1) --password 参数            2) 环境变量 SCOUTING_PASSWORD
  3) 本机 data/identities.json 里的 admin 码（明文只在本机，绝不进 git）

退出码：0 = 校验+导入+回读全部通过；2 = 前置条件不满足（服务没起 / 队伍库缺队 / CSV 有错）。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SLOTS = ("red_1", "red_2", "blue_1", "blue_2")
HEADER = ("match_label", "match_no", "scheduled_at", *SLOTS)
MY_TEAM = "19725"


# ---------------------------------------------------------------- HTTP（无第三方依赖）
def request(base: str, method: str, path: str, body: bytes | None = None,
            headers: dict[str, str] | None = None) -> tuple[int, object]:
    req = urllib.request.Request(base + path, data=body, headers=headers or {}, method=method)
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


def post_csv(base: str, token: str, filename: str, text: str) -> tuple[int, object]:
    boundary = "----schedule" + filename.replace(".", "").replace("-", "")
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: text/csv\r\n\r\n"
    ).encode() + text.encode("utf-8-sig") + f"\r\n--{boundary}--\r\n".encode()
    return request(base, "POST", "/api/matches/import", body,
                   {"Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Authorization": f"Bearer {token}"})


# ---------------------------------------------------------------- 口令
def resolve_password(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    env = os.environ.get("SCOUTING_PASSWORD")
    if env:
        return env
    path = ROOT / "data" / "identities.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        record = (data.get("members") or {}).get("admin") or {}
        code = str(record.get("code") or "").strip()
        return code or None
    except (OSError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------- CSV
def read_csv(path: Path) -> tuple[list[dict[str, str]], list[str], list[str]]:
    """返回 (行, 错误, 提醒)。表头只要齐全就能导，不做列名别名。"""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError as exc:
        return [], [f"读不到 CSV：{path}（{exc}）"], []
    except UnicodeDecodeError:
        return [], [f"CSV 不是 UTF-8：{path}（另存为 UTF-8 再来）"], []
    reader = csv.DictReader(text.splitlines())
    fields = [str(name or "").strip() for name in (reader.fieldnames or [])]
    missing = [name for name in HEADER if name not in fields]
    if missing:
        return [], [f"CSV 表头缺列：{', '.join(missing)}（期望 {','.join(HEADER)}）"], []
    rows = []
    labels: set[str] = set()
    for line, raw in enumerate(reader, start=2):
        row = {key: str(raw.get(key) or "").strip() for key in HEADER}
        if not any(row.values()):
            continue
        if not row["match_label"]:
            errors.append(f"第 {line} 行缺 match_label")
            continue
        if row["match_label"] in labels:
            errors.append(f"第 {line} 行场次重复：{row['match_label']}")
            continue
        labels.add(row["match_label"])
        if not row["scheduled_at"]:
            errors.append(f"第 {line} 行（{row['match_label']}）缺开始时间")
        else:
            try:
                datetime.fromisoformat(row["scheduled_at"].replace(" ", "T"))
            except ValueError:
                errors.append(f"第 {line} 行开始时间看不懂：{row['scheduled_at']!r}")
        teams = [row[slot] for slot in SLOTS]
        if any(not team for team in teams):
            errors.append(f"第 {line} 行（{row['match_label']}）四个位置有空：{teams}")
            continue
        if len(set(teams)) != 4:
            errors.append(f"第 {line} 行（{row['match_label']}）同一支队占了两个位置：{teams}")
        rows.append(row)
    if not rows:
        errors.append("CSV 里没有任何场次")
    return rows, errors, warnings


def team_counts(rows: list[dict[str, str]]) -> Counter:
    return Counter(row[slot] for row in rows for slot in SLOTS)


def team_labels(rows: list[dict[str, str]], team: str) -> list[str]:
    return [row["match_label"] for row in rows if team in (row[slot] for slot in SLOTS)]


# ---------------------------------------------------------------- 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="把官方赛程 CSV 导进运行中的服务")
    parser.add_argument("csv", type=Path, help="赛程 CSV（表头 match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2）")
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--password", default=None, help="登录口令（缺省用环境变量或本机 admin 码）")
    parser.add_argument("--my-team", default=MY_TEAM, help=f"我方队号（默认 {MY_TEAM}）")
    parser.add_argument("--dry-run", action="store_true", help="只校验，不上传")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    rows, errors, _ = read_csv(args.csv)
    print(f"[读入] {args.csv.name}：{len(rows)} 场")
    if errors:
        print(f"[失败] CSV 有 {len(errors)} 处问题：", file=sys.stderr)
        for item in errors[:20]:
            print(f"  - {item}", file=sys.stderr)
        return 2

    counts = team_counts(rows)
    print(f"[统计] 上场队伍 {len(counts)} 支；每队场次数 {sorted(set(counts.values()))}")

    status, health = request(base, "GET", "/api/health")
    if status != 200 or not isinstance(health, dict):
        print(f"[失败] 服务不可用：{base}/api/health -> HTTP {status}", file=sys.stderr)
        return 2
    print(f"[服务] 逻辑时间 {health.get('time')}（真实 {health.get('real_time')}，偏移 {health.get('time_offset_seconds')}s）")

    password = resolve_password(args.password)
    if not password:
        print("[失败] 没有口令：用 --password 或环境变量 SCOUTING_PASSWORD", file=sys.stderr)
        return 2
    status, body = request(base, "POST", "/api/auth/login",
                           json.dumps({"password": password}).encode(),
                           {"Content-Type": "application/json"})
    if status != 200 or not isinstance(body, dict) or not body.get("token"):
        print(f"[失败] 登录失败 HTTP {status}：{body if not isinstance(body, dict) else body.get('error')}", file=sys.stderr)
        return 2
    token = str(body["token"])
    headers = {"Authorization": f"Bearer {token}"}

    status, teams_body = request(base, "GET", "/api/teams?limit=500", headers=headers)
    if status != 200 or not isinstance(teams_body, dict):
        print(f"[失败] 读队伍库失败 HTTP {status}", file=sys.stderr)
        return 2
    known = {str(item["team_key"]) for item in teams_body.get("items", [])}
    unknown = sorted(set(counts) - known)
    if unknown:
        print(f"[失败] 赛程里有 {len(unknown)} 支队不在队伍库：{unknown}", file=sys.stderr)
        print("       先把队伍 CSV 导进去，再导赛程（外键会把它们置空）", file=sys.stderr)
        return 2

    if args.dry_run:
        mine = team_labels(rows, args.my_team)
        print(f"[dry-run] 未上传。我方 {args.my_team} 出场 {len(mine)} 场：{', '.join(mine)}")
        return 0

    payload = "\n".join([",".join(HEADER)] + [",".join(row[key] for key in HEADER) for row in rows]) + "\n"
    status, body = post_csv(base, token, args.csv.name, payload)
    print(f"[导入] HTTP {status} -> {json.dumps(body, ensure_ascii=False)[:400] if isinstance(body, dict) else body}")
    if status != 200:
        return 2
    warnings = list(body.get("warnings") or []) if isinstance(body, dict) else []
    if warnings:
        print(f"[提醒] {len(warnings)} 条：")
        for item in warnings[:20]:
            print(f"  - {item}")

    status, matches = request(base, "GET", "/api/matches?limit=500", headers=headers)
    if status != 200 or not isinstance(matches, dict):
        print(f"[失败] 回读赛程失败 HTTP {status}", file=sys.stderr)
        return 2
    items = matches.get("items", [])
    server_counts = Counter(
        str(item[slot]) for item in items for slot in SLOTS if item.get(slot)
    )
    mine = [item for item in items
            if args.my_team in (item.get("red_1"), item.get("red_2"), item.get("blue_1"), item.get("blue_2"))]
    print(f"[回读] 服务端共 {matches.get('total')} 场；"
          f"队伍 {len(server_counts)} 支；每队场次数 {sorted(set(server_counts.values()))}")
    print(f"[回读] 我方 {args.my_team} 出场 {len(mine)} 场：")
    for item in mine:
        where = next(slot for slot in SLOTS if item.get(slot) == args.my_team)
        print(f"  {item['match_label']:<8} {item.get('scheduled_at')}  {where}")

    status, upcoming = request(base, "GET", "/api/matches?upcoming=1", headers=headers)
    if status == 200 and isinstance(upcoming, dict):
        nxt = upcoming.get("upcoming")
        label = nxt.get("match_label") if isinstance(nxt, dict) else None
        print(f"[下一场] {label or upcoming.get('upcoming_note')}")
        if isinstance(nxt, dict):
            opponents = ", ".join(item["team_key"] for item in nxt.get("opponents", [])) or "无"
            allies = ", ".join(item["team_key"] for item in nxt.get("allies", [])) or "无"
            print(f"         队友 {allies}；对手 {opponents}")

    problems = []
    if int(matches.get("total") or 0) != len(rows):
        problems.append(f"服务端 {matches.get('total')} 场 != CSV {len(rows)} 场")
    if server_counts != counts:
        problems.append(f"回读场次分布与 CSV 不一致：{sorted(server_counts.items())}")
    if problems:
        print("[失败] " + "；".join(problems), file=sys.stderr)
        return 2
    print(f"[完成] {len(rows)} 场逐队场次分布与 CSV 完全一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
