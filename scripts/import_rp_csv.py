#!/usr/bin/env python
"""import_rp_csv.py —— 把官方场均 RP（FTCScout 排行榜导出 CSV）导进**正在运行**的服务。

为什么单独一个脚本：
  比赛日报告的「RP贡献」列读的是官方 RP/场（FTCScout 排行榜的 RS 列）。
  现场口径必须可复核：导入前先在本机把 CSV 校验一遍、确认每支队都在队伍库里，
  导入后立刻回读 /api/report/overview 逐队比对，避免「少一行 / 队号错一位」
  这种到比赛日才发现的错误。

用法（仓库根目录）::

    python scripts/import_rp_csv.py data/seed/rp_official_CNSHQ4_2026-12-13.csv --dry-run
    python scripts/import_rp_csv.py data/seed/rp_official_CNSHQ4_2026-12-13.csv --event-code CNSHQ4

表头（列名宽容，FTCScout 排行榜 CSV 直接可用）：
  - 队号列：team_number / team / team_key / Team / 队号（可带名，如 ``22406 Future Brightness``）
  - RP 列：rp / rs / RS / 场均rp
  - 可选：rank / Rank / 排名；matches_played / played / Played / 场次；event_code
  最少需要「队号 + RP」两列；行数 = 队伍数时按 1 队 1 行覆盖导入。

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
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TEAM_COLS = ("team_number", "team", "team_key", "Team", "Team Number", "队号", "队伍编号")
RP_COLS = ("rp", "rs", "RS", "RP", "场均rp", "场均 RP")
RANK_COLS = ("rank", "Rank", "排名", "名次")
PLAYED_COLS = ("matches_played", "played", "Played", "场次", "已打场次")
EVENT_COLS = ("event_code", "event", "赛事代码", "赛事")

TEAM_RE = re.compile(r"^\s*#?\s*(\d{4,5})(?=$|\s)")
RP_MAX_SANE = 10.0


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


def post_rp_csv(base: str, token: str, filename: str, text: str,
                event_code: str) -> tuple[int, object]:
    boundary = "----rpimport" + filename.replace(".", "").replace("-", "")
    parts: list[bytes] = []
    if event_code:
        parts.append(
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="event_code"\r\n\r\n'
            f"{event_code}\r\n".encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode("utf-8")
        + text.encode("utf-8-sig")
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )
    return request(base, "POST", "/api/admin/import-rp", b"".join(parts),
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
def pick_column(fields: list[str], candidates: tuple[str, ...]) -> str | None:
    normalized = {name.strip().lower().replace(" ", "_"): name for name in fields}
    for candidate in candidates:
        if candidate.strip().lower().replace(" ", "_") in normalized:
            return normalized[candidate.strip().lower().replace(" ", "_")]
    return None


def parse_number(text: str) -> float | None:
    try:
        value = float(text.strip())
    except (TypeError, ValueError):
        return None
    return value if value == value and value not in (float("inf"), float("-inf")) else None


def read_csv(path: Path) -> tuple[list[dict], list[str]]:
    """返回 (rows, errors)。rows: rank/team_key/rp/matches_played/event_code/name。"""
    errors: list[str] = []
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError as exc:
        return [], [f"读不到 CSV：{path}（{exc}）"]
    except UnicodeDecodeError:
        return [], [f"CSV 不是 UTF-8：{path}（另存为 UTF-8 再来）"]

    reader = csv.DictReader(text.splitlines())
    fields = [str(name or "").strip() for name in (reader.fieldnames or [])]
    team_col = pick_column(fields, TEAM_COLS)
    rp_col = pick_column(fields, RP_COLS)
    rank_col = pick_column(fields, RANK_COLS)
    played_col = pick_column(fields, PLAYED_COLS)
    event_col = pick_column(fields, EVENT_COLS)
    if not fields:
        return [], ["CSV 没有表头"]
    if not team_col:
        return [], [f"表头缺队号列（认这几种：{', '.join(TEAM_COLS)}）；实际表头：{fields}"]
    if not rp_col:
        return [], [f"表头缺 RP 列（认这几种：{', '.join(RP_COLS)}）；实际表头：{fields}"]

    rows: list[dict] = []
    seen: set[str] = set()
    for line, raw in enumerate(reader, start=2):
        team_cell = str(raw.get(team_col) or "").strip()
        rp_cell = str(raw.get(rp_col) or "").strip()
        if not team_cell and not rp_cell:
            continue
        match = TEAM_RE.match(team_cell)
        if not match:
            errors.append(f"第 {line} 行队号列看不懂：{team_cell!r}（队号必须在开头，如 22406 或 22406 Future Brightness）")
            continue
        team_key = match.group(1)
        if team_key in seen:
            errors.append(f"第 {line} 行队号重复：{team_key}")
            continue
        seen.add(team_key)
        rp = parse_number(rp_cell)
        if rp is None:
            errors.append(f"第 {line} 行（{team_key}）RP 不是数字：{rp_cell!r}")
            continue
        if rp < 0 or rp > RP_MAX_SANE:
            errors.append(f"第 {line} 行（{team_key}）RP={rp} 超出 0~{RP_MAX_SANE:g}，多半是列对错了")
            continue
        rank: int | None = None
        if rank_col:
            raw_rank = parse_number(str(raw.get(rank_col) or ""))
            if raw_rank is not None and raw_rank > 0:
                rank = int(raw_rank)
        played: int | None = None
        if played_col:
            raw_played = parse_number(str(raw.get(played_col) or ""))
            if raw_played is not None and raw_played >= 0:
                played = int(raw_played)
        rows.append({
            "team_key": team_key,
            "name": team_cell[match.end():].strip(),
            "rank": rank,
            "rp": round(rp, 4),
            "matches_played": played,
            "event_code": str(raw.get(event_col) or "").strip() if event_col else "",
        })
    if not rows and not errors:
        errors.append("CSV 里没有任何数据行")
    return rows, errors


def overview_rp_map(base: str, headers: dict[str, str]) -> dict[str, float | None]:
    status, body = request(base, "GET", "/api/report/overview", headers=headers)
    if status != 200 or not isinstance(body, dict):
        return {}
    result: dict[str, float | None] = {}
    for row in body.get("rows") or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("team_key") or "")
        value = row.get("rp_estimate")
        result[key] = value if isinstance(value, (int, float)) else None
    return result


# ---------------------------------------------------------------- 主流程
def main() -> int:
    # Windows 控制台默认 GBK：匹配标记与中文提示不能因为编码把流程打断。
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
        except (OSError, ValueError):
            pass
    parser = argparse.ArgumentParser(description="把官方场均 RP CSV 导进运行中的服务")
    parser.add_argument("csv", type=Path, help="RP CSV（最少 team + rp 两列）")
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--password", default=None, help="登录口令（缺省用环境变量或本机 admin 码）")
    parser.add_argument("--event-code", default="", help="赛事代码，只用于留痕（如 CNSHQ4）")
    parser.add_argument("--dry-run", action="store_true", help="只校验，不上传")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    rows, errors = read_csv(args.csv)
    print(f"[读入] {args.csv.name}：{len(rows)} 行")
    if errors:
        print(f"[失败] CSV 有 {len(errors)} 处问题：", file=sys.stderr)
        for item in errors[:20]:
            print(f"  - {item}", file=sys.stderr)
        return 2
    values = sorted(row["rp"] for row in rows)
    print(f"[统计] RP 范围 {values[0]:.2f} ~ {values[-1]:.2f}；"
          f"场次 {sorted({str(row['matches_played']) for row in rows})}")

    status, health = request(base, "GET", "/api/health")
    if status != 200 or not isinstance(health, dict):
        print(f"[失败] 服务不可用：{base}/api/health -> HTTP {status}", file=sys.stderr)
        return 2
    print(f"[服务] schema_ver={health.get('schema_ver')} 逻辑时间 {health.get('time')}")

    password = resolve_password(args.password)
    if not password:
        print("[失败] 没有口令：用 --password 或环境变量 SCOUTING_PASSWORD", file=sys.stderr)
        return 2
    status, body = request(base, "POST", "/api/auth/login",
                           json.dumps({"password": password}).encode(),
                           {"Content-Type": "application/json"})
    if status != 200 or not isinstance(body, dict) or not body.get("token"):
        print(f"[失败] 登录失败 HTTP {status}：{body if not isinstance(body, dict) else body.get('error')}",
              file=sys.stderr)
        return 2
    token = str(body["token"])
    headers = {"Authorization": f"Bearer {token}"}

    status, teams_body = request(base, "GET", "/api/teams?limit=500", headers=headers)
    if status != 200 or not isinstance(teams_body, dict):
        print(f"[失败] 读队伍库失败 HTTP {status}", file=sys.stderr)
        return 2
    known = {str(item["team_key"]) for item in teams_body.get("items", [])}
    unknown = sorted({row["team_key"] for row in rows} - known)
    if unknown:
        print(f"[失败] 有 {len(unknown)} 支队不在队伍库（导入会被跳过）：{unknown}", file=sys.stderr)
        print("       先把队伍 CSV 导进去，再导 RP", file=sys.stderr)
        return 2

    print(f"[校验] {len(rows)} 支队全部在队伍库（共 {len(known)} 支）")
    if args.dry_run:
        for row in rows:
            print(f"  #{row['rank'] if row['rank'] is not None else '-':>2}  "
                  f"{row['team_key']}  RP {row['rp']:.2f}  {row['name']}")
        print("[dry-run] 未上传")
        return 0

    text = args.csv.read_bytes().decode("utf-8-sig")
    if not args.event_code:
        args.event_code = next((row["event_code"] for row in rows if row["event_code"]), "")
    status, body = post_rp_csv(base, token, args.csv.name, text, args.event_code)
    print(f"[导入] HTTP {status} -> "
          f"{json.dumps(body, ensure_ascii=False)[:400] if isinstance(body, dict) else body}")
    if status != 200 or not isinstance(body, dict):
        return 2
    warnings = [str(item) for item in (body.get("warnings") or [])]
    if warnings:
        print(f"[提醒] {len(warnings)} 条：")
        for item in warnings[:20]:
            print(f"  - {item}")

    server_map = overview_rp_map(base, headers)
    problems: list[str] = []
    print("\n[回读] 报告接口 rp_estimate 逐队比对：")
    for row in rows:
        got = server_map.get(row["team_key"])
        ok = isinstance(got, (int, float)) and abs(float(got) - row["rp"]) < 1e-6
        if not ok:
            problems.append(f"{row['team_key']} 期望 {row['rp']:.2f} 实际 {got!r}")
        mark = "OK" if ok else "!!"
        print(f"  {mark} {row['team_key']:<6} 本地 {row['rp']:.2f}  接口 {got if got is not None else '—'}")
    if problems:
        print(f"[失败] {len(problems)} 支队回读不一致：", file=sys.stderr)
        for item in problems[:20]:
            print(f"  - {item}", file=sys.stderr)
        return 2

    summary = {key: value for key, value in server_map.items() if value is not None}
    print(f"\n[完成] {len(rows)} 支队 RP 与接口完全一致；有 RP 的队伍 {len(summary)} 支")
    return 0


if __name__ == "__main__":
    sys.exit(main())
