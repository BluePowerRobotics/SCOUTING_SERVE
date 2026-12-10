"""_tmp_probe_rows.py —— 看越界探针写进去的行到底有没有被标记。"""

import sqlite3

conn = sqlite3.connect("data/scouting.db")
rows = conn.execute(
    """
    SELECT id, team_key, payload, flagged, flag_reason
    FROM raw_response WHERE submitter = ? ORDER BY id
    """,
    ("越界探针",),
).fetchall()

print(f"探针行数 {len(rows)}")
for rid, team, payload, flagged, reason in rows:
    print(f"  id={rid} team={team} flagged={flagged} reason={reason}")
    print(f"    {payload[:140]}")

print("\n最大值核对（这些值本应被 max 拦住或标记）:")
for row in conn.execute(
    "SELECT id, team_key, payload FROM raw_response WHERE submitter = '越界探针'"
):
    print("  ", row[0], row[2][:110])
