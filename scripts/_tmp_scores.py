"""一次性诊断：看两支队每场的分数明细，核对场均得分是否被异常值拉飞。"""

import json
import sqlite3

conn = sqlite3.connect("data/scouting.db")
conn.row_factory = sqlite3.Row

for team_key in ("15343", "11781"):
    print(f"=== team {team_key}")
    rows = conn.execute(
        "SELECT match_label, submitter, payload FROM raw_response "
        "WHERE team_key = ? AND form_type = 'on_field' AND is_superseded = 0 "
        "ORDER BY match_label",
        (team_key,),
    ).fetchall()
    for row in rows:
        payload = json.loads(row["payload"])
        print(
            f"  {row['match_label']:>6} {row['submitter']:>6} "
            f"auto={payload.get('auto_points')} teleop={payload.get('teleop_points')} "
            f"pen={payload.get('penalty_points')}"
        )
