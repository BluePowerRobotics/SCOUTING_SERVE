"""一次性诊断：看每队 teleop_score 的分布，判断"场均得分"是否被异常值主导。"""

import json
import sqlite3
import statistics

conn = sqlite3.connect("data/scouting.db")
conn.row_factory = sqlite3.Row

rows = conn.execute(
    "SELECT team_key, payload FROM raw_response "
    "WHERE form_type = 'on_field' AND is_superseded = 0"
).fetchall()

buckets: dict[str, list[float]] = {}
for row in rows:
    payload = json.loads(row["payload"])
    score = payload.get("teleop_score")
    if isinstance(score, (int, float)):
        buckets.setdefault(row["team_key"], []).append(float(score))

print(f"{'队伍':>8} {'n':>3} {'均值':>8} {'中位':>8} {'最小':>6} {'最大':>6} {'极差':>6}")
for key, values in sorted(buckets.items(), key=lambda kv: -len(kv[1]))[:12]:
    mean = statistics.fmean(values)
    median = statistics.median(values)
    print(
        f"{key:>8} {len(values):>3} {mean:>8.1f} {median:>8.1f} "
        f"{min(values):>6.0f} {max(values):>6.0f} {max(values) - min(values):>6.0f}"
    )
