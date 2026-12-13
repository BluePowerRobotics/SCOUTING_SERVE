"""建表与能力自检（docs/04-数据库设计.md §3，D-078）。

表结构已冻结：字段名/约束/索引必须与 docs/04 一致，改动要走决策日志。
``SCHEMA_VER`` 写进 ``PRAGMA user_version``，未来迁移从这里接手。
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any

SCHEMA_VER = 4
# v3（docs/22 §2.1）：删掉 team.city / team.organization。清库后这两列既无输入位、
# 也无任何导出（CSV 只有 team_number,team_name），留着只是噪声；改表走本文件迁移，
# 不做「表重建」——SQLite ≥3.35 直接 DROP COLUMN。
# v4（docs/04 §14，D-164）：新增 team_rp —— 官方赛事网页（FTCScout）场均 RP 的快照，
# 一支队一行；后台以 CSV 导入覆盖，报告接口读它填 rp_estimate。

DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS app_config (
        id            INTEGER PRIMARY KEY CHECK (id = 1),
        season        TEXT    NOT NULL DEFAULT '2026-2027',
        game_name     TEXT    NOT NULL DEFAULT 'BIOBUZZ',
        schema_ver    INTEGER NOT NULL DEFAULT 1,
        config_ver    TEXT    NOT NULL DEFAULT '0.0.0',
        my_team_keys  TEXT    NOT NULL DEFAULT '[]' CHECK (json_valid(my_team_keys)),
        created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS team (
        team_key      TEXT PRIMARY KEY CHECK (
                          length(team_key) BETWEEN 4 AND 5
                          AND team_key GLOB '[0-9][0-9][0-9][0-9]*'
                          AND team_key NOT GLOB '*[^0-9]*'
                      ),
        team_name     TEXT NOT NULL,
        is_ally       INTEGER NOT NULL DEFAULT 0 CHECK (is_ally IN (0,1)),
        is_rival      INTEGER NOT NULL DEFAULT 0 CHECK (is_rival IN (0,1)),
        note          TEXT,
        created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
        updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS event_match (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        match_label   TEXT NOT NULL UNIQUE,
        match_no      INTEGER,
        scheduled_at  TEXT,
        red_1         TEXT REFERENCES team(team_key),
        red_2         TEXT REFERENCES team(team_key),
        blue_1        TEXT REFERENCES team(team_key),
        blue_2        TEXT REFERENCES team(team_key),
        status        TEXT NOT NULL DEFAULT 'scheduled'
                      CHECK (status IN ('scheduled','done','cancelled')),
        imported_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_match_time ON event_match(scheduled_at)",
    """
    CREATE TABLE IF NOT EXISTS raw_response (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        form_type     TEXT NOT NULL CHECK (form_type IN ('on_field','off_field','direct')),
        team_key      TEXT NOT NULL REFERENCES team(team_key),
        match_label   TEXT,
        submitter     TEXT NOT NULL,
        payload       TEXT NOT NULL CHECK (json_valid(payload)),
        is_superseded INTEGER NOT NULL DEFAULT 0 CHECK (is_superseded IN (0,1)),
        pending_media INTEGER NOT NULL DEFAULT 0 CHECK (pending_media IN (0,1)),
        flagged       INTEGER NOT NULL DEFAULT 0 CHECK (flagged IN (0,1)),
        flag_reason   TEXT,
        client_ip     TEXT,
        user_agent    TEXT,
        created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
        updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
        field_notes   TEXT,
        CHECK (form_type <> 'on_field' OR (match_label IS NOT NULL AND length(trim(match_label)) > 0))
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_resp_team ON raw_response(team_key)",
    "CREATE INDEX IF NOT EXISTS idx_resp_match ON raw_response(match_label)",
    "CREATE INDEX IF NOT EXISTS idx_resp_form ON raw_response(form_type, is_superseded)",
    "CREATE INDEX IF NOT EXISTS idx_resp_submitter ON raw_response(team_key, form_type, submitter, is_superseded)",
    """
    CREATE TABLE IF NOT EXISTS attachment (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        response_id    INTEGER NOT NULL REFERENCES raw_response(id) ON DELETE CASCADE,
        rel_path       TEXT NOT NULL UNIQUE,
        thumb_rel_path TEXT,
        width          INTEGER,
        height         INTEGER,
        bytes          INTEGER,
        mime           TEXT NOT NULL CHECK (mime IN ('image/jpeg','image/png','image/webp')),
        sha256         TEXT,
        sort_order     INTEGER NOT NULL DEFAULT 0,
        created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_att_response ON attachment(response_id)",
    """
    CREATE TABLE IF NOT EXISTS edit_log (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        response_id   INTEGER NOT NULL REFERENCES raw_response(id) ON DELETE CASCADE,
        edited_by     TEXT NOT NULL,
        edited_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
        field_key     TEXT NOT NULL,
        old_value     TEXT,
        new_value     TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_edit_response ON edit_log(response_id)",
    """
    CREATE TABLE IF NOT EXISTS memo (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        team_key      TEXT REFERENCES team(team_key) ON DELETE CASCADE,
        body          TEXT NOT NULL,
        created_by    TEXT,
        created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
    )
    """,
    # docs/04 §13.2（v0.2）：一支队一行的人工「建议选盟」标记，不是历史流水。
    # 三键全空时由接口 DELETE，而不是留一行全 NULL（表级 CHECK 也不允许）。
    """
    CREATE TABLE IF NOT EXISTS team_pick (
        team_key      TEXT PRIMARY KEY REFERENCES team(team_key) ON DELETE CASCADE,
        status        TEXT CHECK (status IN ('candidate','picked','excluded')),
        stars         INTEGER CHECK (stars BETWEEN 1 AND 5),
        note          TEXT,
        updated_by    TEXT,
        updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
        CHECK (status IS NOT NULL OR stars IS NOT NULL OR note IS NOT NULL)
    )
    """,
    # docs/04 §14（v4，D-164）：官方场均 RP 快照。不是流水，一次导入覆盖旧行；
    # 只存报告要用的聚合值，不存逐场明细（逐场明细官网可查，这里不做第二份真相源）。
    """
    CREATE TABLE IF NOT EXISTS team_rp (
        team_key       TEXT PRIMARY KEY REFERENCES team(team_key) ON DELETE CASCADE,
        event_code     TEXT NOT NULL DEFAULT '',
        rank           INTEGER CHECK (rank IS NULL OR rank > 0),
        rp             REAL NOT NULL CHECK (rp >= 0),
        matches_played INTEGER CHECK (matches_played IS NULL OR matches_played >= 0),
        source         TEXT NOT NULL DEFAULT 'ftcscout',
        updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
    )
    """,
)


# docs/04 §13.1（v0.2）：给已有库补列用。新库由 DDL 一次建到位，这里只是兜底。
ENSURE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("raw_response", "field_notes", "TEXT"),
)


def init_db(conn: sqlite3.Connection, config_ver: str) -> dict[str, Any]:
    """建表 + 种子配置 + 能力自检。返回能力字典（供 /api/health）。"""
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")

    for statement in DDL:
        conn.execute(statement)

    _ensure_columns(conn)

    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version < SCHEMA_VER:
        # docs/04 §13.5：v1/v2 库原地升级（不重建表、不丢数据），新库一次建到位。
        _migrate(conn, version)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VER}")
    elif version > SCHEMA_VER:  # pragma: no cover - 降级部署的防线
        raise RuntimeError(
            f"数据库 schema_ver={version} 比后端支持的 {SCHEMA_VER} 新，请更新代码或恢复旧备份"
        )

    # E-01：我方队号 19725；这里只做「首次插入」，不覆盖人工改过的值
    conn.execute(
        """
        INSERT OR IGNORE INTO app_config (id, season, game_name, schema_ver, config_ver, my_team_keys)
        VALUES (1, '2026-2027', 'BIOBUZZ', ?, ?, '["19725"]')
        """,
        (SCHEMA_VER, config_ver),
    )
    conn.execute("UPDATE app_config SET config_ver = ?, schema_ver = ? WHERE id = 1", (config_ver, SCHEMA_VER))
    return capabilities(conn)


def _migrate(conn: sqlite3.Connection, from_version: int) -> None:
    """按 ``PRAGMA user_version`` 做增量迁移（只加/删列，不重建表）。

    每个分支必须可重入：老库可能因为中途崩溃停在半路，启动时要能续上。
    """
    if from_version < 3:
        # v3：清掉 team 的城市/组织两列（老库才有；新库 DDL 已经不含）。
        _drop_columns(conn, "team", ("city", "organization"))
    if from_version < 4:
        # v4（docs/04 §14，D-164）：team_rp 由上面的 DDL 自动建好（IF NOT EXISTS），
        # 无需额外数据搬运；老库升级后 RP 为空，等后台导入。
        pass


def _drop_columns(conn: sqlite3.Connection, table: str, columns: tuple[str, ...]) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    for column in columns:
        if column in existing:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """docs/04 §13.1/§13.5：老库缺列时补列，不重建表。

    SQLite 没有 ``ADD COLUMN IF NOT EXISTS``，所以先查 ``PRAGMA table_info``。
    只做加法，绝不 DROP；已存在就跳过，重复启动安全。
    """
    for table, column, decl in ENSURE_COLUMNS:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def capabilities(conn: sqlite3.Connection) -> dict[str, Any]:
    """D-078：SQLite 能力自检，任何一项不合格都拒绝启动（现场不能带病上场）。"""
    version = sqlite3.sqlite_version
    json1 = bool(conn.execute("SELECT json_valid('{}')").fetchone()[0])
    journal = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    wal = journal == "wal"
    vacuum_into = _probe_vacuum_into(conn)
    return {
        "sqlite_version": version,
        "json1": json1,
        "wal": wal,
        "journal_mode": journal,
        "vacuum_into": vacuum_into,
    }


def _probe_vacuum_into(conn: sqlite3.Connection) -> bool:
    """真的执行一次 ``VACUUM INTO``，别只看文档写的版本号。"""
    with tempfile.TemporaryDirectory(prefix="scouting-vacuum-probe-") as tmp:
        target = Path(tmp) / "probe.db"
        try:
            conn.execute(f"VACUUM INTO '{target.as_posix()}'")
        except sqlite3.Error:
            return False
        return target.exists() and target.stat().st_size > 0


def read_app_config(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM app_config WHERE id = 1").fetchone()
    return dict(row) if row else {}
