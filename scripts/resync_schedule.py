#!/usr/bin/env python
"""resync_schedule.py —— 把测试赛程的时间轴重新对齐到「现在」。

比赛日推进规则（用户 2026-12-10 拍板）：
  一场的结束时间 = 下一场开始时间 - 10 秒；最后一场按相邻场间隔顺延。
为了让正在进行的测试能直观看到「当前场次」与「战术简报」随时间推进，
本脚本把 event_match.scheduled_at 重排成：Q1 从 (now - lead_seconds) 开始，
之后每场间隔 gap_seconds 秒（写库仍是 UTC Z，出接口自动转 +08:00）。

用法：
    python scripts/resync_schedule.py                      # 默认 gap=30s, lead=15s
    python scripts/resync_schedule.py --gap-seconds 60 --lead-seconds 30
    python scripts/resync_schedule.py --dry-run            # 只打印，不写库
退出码：0 = 成功；2 = 前置条件不满足（库不存在 / 没赛程 / 间隔太小）。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "scouting.db"
CN = timezone(timedelta(hours=8))


def to_utc_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> int:
    parser = argparse.ArgumentParser(description="重排赛程时间轴到当前时间")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="scouting.db 路径")
    parser.add_argument("--gap-seconds", type=int, default=30, help="相邻两场开始时间的间隔（秒）")
    parser.add_argument("--lead-seconds", type=int, default=15, help="Q1 从「现在」往前推多少秒开始")
    parser.add_argument("--dry-run", action="store_true", help="只打印新时间，不写库")
    args = parser.parse_args()

    if args.gap_seconds < 11:
        print(
            "gap-seconds 必须 ≥ 11：结束时间 = 下一场开始前 10 秒，间隔再小就一场都不剩。",
            file=sys.stderr,
        )
        return 2

    db = Path(args.db)
    if not db.exists():
        print(f"数据库不存在：{db}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, match_label, match_no, scheduled_at FROM event_match "
        "ORDER BY (scheduled_at IS NULL), scheduled_at, match_no, id"
    ).fetchall()
    if not rows:
        print("event_match 为空：先跑 scripts/seed_matchday.py 播种赛程。", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    base = now - timedelta(seconds=args.lead_seconds)
    updates: list[tuple[str, int]] = []
    for index, row in enumerate(rows):
        start = base + timedelta(seconds=args.gap_seconds * index)
        updates.append((to_utc_z(start), row["id"]))
        print(f"{row['match_label']:<6} {start.astimezone(CN):%Y-%m-%d %H:%M:%S} (+08)")

    if args.dry_run:
        print("dry-run：未写库")
        return 0

    with conn:
        conn.executemany("UPDATE event_match SET scheduled_at = ? WHERE id = ?", updates)
    conn.close()
    print(f"已更新 {len(updates)} 场（gap={args.gap_seconds}s, lead={args.lead_seconds}s）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
