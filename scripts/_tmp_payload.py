"""一次性诊断：打一份 on_field payload 的完整字段，核对简报用的字段名。"""

import json
import sqlite3

conn = sqlite3.connect("data/scouting.db")
conn.row_factory = sqlite3.Row
row = conn.execute(
    "SELECT payload FROM raw_response WHERE team_key = '15343' "
    "AND form_type = 'on_field' LIMIT 1"
).fetchone()
print(json.dumps(json.loads(row["payload"]), ensure_ascii=False, indent=1))
