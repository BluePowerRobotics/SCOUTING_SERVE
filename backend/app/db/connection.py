"""SQLite 连接层（标准库 sqlite3，不用 ORM —— D-073 已冻结）。

- 每个请求短连接，``check_same_thread=False`` 以便 TestClient 线程池；
- ``isolation_level=None`` + 显式 ``BEGIN IMMEDIATE``：写事务串行、读不阻塞；
- ``foreign_keys=ON``、``busy_timeout=5000``（docs/04 §2）。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ..paths import db_path

BUSY_TIMEOUT_MS = 5000


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(
        str(path or db_path()),
        check_same_thread=False,
        isolation_level=None,  # 手动事务
        timeout=BUSY_TIMEOUT_MS / 1000,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return conn


@contextmanager
def connection(path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """写事务：立即拿写锁，避免并发 POST 时出现 database is locked。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
