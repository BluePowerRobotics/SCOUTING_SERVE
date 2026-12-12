"""清空比赛期业务数据，可顺带导入官方队伍名单（D-168）。

只清数据，不动：
- 队员名单 ``data/members.json``
- 队员登录码 ``data/identities.json``
- 公共口令 ``data/auth.json``
- 赛季配置 ``app_config``（赛季名、my_team_keys、schema_ver/config_ver）

清掉：
- raw_response / attachment / edit_log（观察记录、编辑日志）
- team_pick / memo
- event_match（赛程）
- team（随后按 --teams-csv 重新导入，或保持空表）
- uploads/ 下所有图片文件（保留目录本身）

用法（必须停掉后端再跑，避免 WAL 写入竞争）::

    python scripts/reset_data.py --yes
    python scripts/reset_data.py --yes --teams-csv data/seed/teams_official_2026-12-13.csv

带 ``--backup`` 会先把数据库复制到 ``backups/reset-<时间戳>/``。
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.schema import init_db  # noqa: E402
from app.paths import backups_dir, db_path, uploads_dir  # noqa: E402

BUSINESS_TABLES = ["attachment", "edit_log", "team_pick", "memo", "raw_response", "event_match", "team"]


def iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def count_rows(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def backup_db(target: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = backups_dir() / f"reset-{stamp}"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "scouting.db"
    shutil.copy2(target, dest)
    return dest


def wipe_uploads(directory: Path) -> tuple[int, int]:
    files = 0
    total = 0
    if not directory.exists():
        return files, total
    for item in directory.rglob("*"):
        if item.is_file():
            total += item.stat().st_size
            files += 1
    for item in sorted(directory.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if item.is_file():
            item.unlink(missing_ok=True)
        elif item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
    return files, total


def import_teams(conn: sqlite3.Connection, csv_path: Path, my_team_keys: set[str]) -> int:
    imported = 0
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = set(reader.fieldnames or [])
        if not {"team_no", "team_name"} <= fields:
            raise SystemExit(f"CSV 缺少 team_no/team_name 列：{csv_path}")
        now = iso_now()
        for row in reader:
            team_no = str(row.get("team_no", "")).strip()
            name = str(row.get("team_name", "")).strip()
            if not team_no or not name:
                continue
            school = str(row.get("school") or "").strip()
            region = str(row.get("region") or "").strip()
            note_parts = []
            if school:
                note_parts.append(f"学校/单位：{school}")
            if region:
                note_parts.append(f"地区：{region}")
            conn.execute(
                """
                INSERT INTO team (team_key, team_name, is_ally, is_rival, note, created_at, updated_at)
                VALUES (?, ?, ?, 0, ?, ?, ?)
                ON CONFLICT(team_key) DO UPDATE SET
                    team_name = excluded.team_name,
                    is_ally = excluded.is_ally,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (team_no, name, 1 if team_no in my_team_keys else 0, "；".join(note_parts) or None, now, now),
            )
            imported += 1
    return imported


def main() -> int:
    parser = argparse.ArgumentParser(description="清空业务数据（保留队员名单与登录码）")
    parser.add_argument("--yes", action="store_true", help="确认执行（缺省只打印计划）")
    parser.add_argument("--teams-csv", type=Path, default=None, help="清空后导入的队伍名单 CSV")
    parser.add_argument("--keep-uploads", action="store_true", help="保留 uploads/ 图片（默认全部删除）")
    parser.add_argument("--backup", action="store_true", help="执行前备份数据库")
    args = parser.parse_args()

    target = db_path()
    if not target.exists():
        raise SystemExit(f"数据库不存在：{target}")

    conn = sqlite3.connect(target)
    try:
        try:
            current_ver = str(conn.execute("SELECT config_ver FROM app_config WHERE id = 1").fetchone()[0])
        except sqlite3.Error:
            current_ver = "0.2.0"
        init_db(conn, current_ver)
        conn.commit()
        before = {t: count_rows(conn, t) for t in BUSINESS_TABLES}
        print("将清空：", ", ".join(f"{t}={n}" for t, n in before.items()))
        print("保留：app_config（赛季/我方队号/版本）、data/members.json、data/identities.json、data/auth.json")
        print("上传目录：", uploads_dir())
        if not args.yes:
            print("未执行；确认后加 --yes。")
            return 0

        if args.backup:
            print("备份数据库 →", backup_db(target))

        conn.execute("BEGIN IMMEDIATE")
        for table in BUSINESS_TABLES:
            conn.execute(f"DELETE FROM {table}")
        try:
            conn.execute("DELETE FROM sqlite_sequence")
        except sqlite3.OperationalError:
            pass
        conn.commit()

        # 外键自检：任何悬空引用都会在这里暴露
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            conn.rollback()
            raise SystemExit(f"清空后外键校验失败：{bad[:5]}")

        conn.execute("VACUUM")

        my_team_keys = set()
        raw = conn.execute("SELECT my_team_keys FROM app_config WHERE id = 1").fetchone()
        if raw and raw[0]:
            import json

            my_team_keys = {str(k) for k in json.loads(raw[0])}

        imported = 0
        if args.teams_csv:
            imported = import_teams(conn, args.teams_csv, my_team_keys)
            conn.commit()
            print("导入队伍：", imported, "支 ←", args.teams_csv)

        files, total = (0, 0)
        if not args.keep_uploads:
            files, total = wipe_uploads(uploads_dir())
            print(f"删除上传图片：{files} 个，{total} 字节")

        after = {t: count_rows(conn, t) for t in BUSINESS_TABLES}
        print("清空后：", ", ".join(f"{t}={n}" for t, n in after.items()))
        print("完成。")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
