"""_tmp_stats.py —— 打印当前库内规模，供规划「40 队全赛程」用。"""

import sqlite3

conn = sqlite3.connect("data/scouting.db")

print("teams        ", conn.execute("SELECT count(*) FROM team").fetchone()[0])
print("matches      ", conn.execute("SELECT count(*) FROM event_match").fetchone()[0])
print("responses    ", conn.execute("SELECT count(*) FROM raw_response").fetchone()[0])
print("attachments  ", conn.execute("SELECT count(*) FROM attachment").fetchone()[0])

print("\nby form_type:")
for row in conn.execute("SELECT form_type, count(*) FROM raw_response GROUP BY form_type"):
    print("  ", row[0], row[1])

print("\nby match prefix:")
for row in conn.execute(
    "SELECT substr(match_label, 1, 2), count(*) FROM event_match GROUP BY 1"
):
    print("  ", row[0], row[1])

covered = conn.execute(
    """
    SELECT count(DISTINCT k) FROM (
        SELECT red_1 AS k FROM event_match
        UNION ALL SELECT red_2 FROM event_match
        UNION ALL SELECT blue_1 FROM event_match
        UNION ALL SELECT blue_2 FROM event_match
    ) WHERE k IS NOT NULL AND k <> ''
    """
).fetchone()[0]
print("\nteams appearing in schedule:", covered)

print("\nper-member response counts:")
for row in conn.execute(
    "SELECT submitter, count(*) FROM raw_response GROUP BY submitter ORDER BY 2 DESC"
):
    print("  ", row[0], row[1])
