"""一次性运维：清空答卷类数据（保留队伍、赛程、配置），用于重造自洽的模拟数据。

只删观测数据，不动 event_match / team / app_config。
"""

import sqlite3

conn = sqlite3.connect("data/scouting.db")

print("清理前：")
for table in ("raw_response", "edit_log", "attachment"):
    try:
        print(f"  {table:<14} {conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]}")
    except sqlite3.OperationalError as exc:
        print(f"  {table:<14} 不存在（{exc}）")

for table in ("edit_log", "attachment", "raw_response"):
    try:
        conn.execute(f"DELETE FROM {table}")
    except sqlite3.OperationalError:
        pass
conn.commit()

print("清理后：")
for table in ("raw_response", "edit_log", "attachment"):
    try:
        print(f"  {table:<14} {conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]}")
    except sqlite3.OperationalError:
        pass

print("赛程仍在：", conn.execute("SELECT count(*) FROM event_match").fetchone()[0], "场")
print("队伍仍在：", conn.execute("SELECT count(*) FROM team").fetchone()[0], "支")
