"""按本队资格赛赛程自动维护队伍表的友队/对手标记。

规则（2026-12-27 用户要求）：
- 只看本队（app_config.my_team_keys）参加的、match_label 以「资格赛」开头的场次；
- 同一时刻把所有“未结束”的本队资格赛关系取并集：同色队 = is_ally，异色队 = is_rival，
  本队恒为 is_ally=1 / is_rival=0；两场里分别既是友队又是对手时两个标记都为 1；
- 一场结束（按 repo.match_end_times 的统一时间规则）后，若该队没有出现在其他未结束的本队资格赛里，
  把它的两个标记都清 0；
- 只管理“本队资格赛涉及到的队伍”，其他队伍的人工标记不动；没有本队资格赛时不改任何队伍；
- “现在”由调用方传入。HTTP 进程内默认用 timeoffset.logical_utc_now()；守护进程不在 HTTP
  进程里，必须传入它自己的逻辑时间，不能误用本进程的 timeoffset 全局值。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from ..db.connection import transaction
from ..db.repo import match_end_times, match_relation, my_team_keys
from .timeoffset import logical_utc_now

QUALIFICATION_PREFIX = "资格赛"


def qualification_mark_plan(
    conn: sqlite3.Connection, now: datetime | None = None
) -> tuple[dict[str, tuple[int, int]], dict[str, Any]]:
    """返回 ({team_key: (is_ally, is_rival)}, 说明)。只计算，不写库。"""
    mine = my_team_keys(conn)
    if not mine:
        return {}, {"managed": [], "active_matches": []}
    if now is None:
        now = logical_utc_now()
    if now.tzinfo is None:
        raise ValueError("now 必须是带时区的 datetime")

    rows = conn.execute(
        "SELECT * FROM event_match WHERE match_label LIKE ? "
        "ORDER BY (scheduled_at IS NULL), scheduled_at, match_no, id",
        (QUALIFICATION_PREFIX + "%",),
    ).fetchall()
    ends = match_end_times(conn)
    desired: dict[str, list[int]] = {key: [1, 0] for key in mine}
    managed: set[str] = set(mine)
    active: list[str] = []
    has_qual = False

    for row in rows:
        relation = match_relation(row, mine)
        if "self" not in relation.values():
            continue
        has_qual = True
        managed.update(relation.keys())
        end = ends.get(row["id"])
        if row["status"] != "scheduled":
            continue
        if end is not None and now >= end:
            continue
        active.append(str(row["match_label"]))
        for key, rel in relation.items():
            if rel == "self":
                continue
            flags = desired.setdefault(key, [0, 0])
            if rel == "ally":
                flags[0] = 1
            elif rel == "opponent":
                flags[1] = 1

    # 没有任何本队资格赛时，不做任何标记修改（包括本队），避免影响旧数据/旧测试。
    if not has_qual:
        return {}, {"managed": [], "active_matches": []}
    return {key: (int(flags[0]), int(flags[1])) for key, flags in desired.items()}, {
        "managed": sorted(managed),
        "active_matches": active,
    }


def sync_qualification_marks(
    conn: sqlite3.Connection, now: datetime | None = None
) -> dict[str, Any]:
    """按资格赛赛程写入 team.is_ally / team.is_rival，返回变更明细。"""
    now = now or logical_utc_now()
    desired, meta = qualification_mark_plan(conn, now)
    if not meta["managed"]:
        return {"changed": [], "active_matches": [], "desired": {}, "managed": 0}

    managed = set(meta["managed"])
    changed: list[dict[str, Any]] = []
    with transaction(conn):
        rows = conn.execute(
            "SELECT team_key, is_ally, is_rival FROM team"
        ).fetchall()
        for row in rows:
            key = str(row["team_key"])
            if key not in managed:
                continue
            want = desired.get(key, (0, 0))
            have = (int(row["is_ally"] or 0), int(row["is_rival"] or 0))
            if want == have:
                continue
            conn.execute(
                "UPDATE team SET is_ally = ?, is_rival = ?, "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE team_key = ?",
                (want[0], want[1], key),
            )
            changed.append({
                "team_key": key,
                "from": {"is_ally": have[0], "is_rival": have[1]},
                "to": {"is_ally": want[0], "is_rival": want[1]},
            })

    return {
        "changed": changed,
        "changed_count": len(changed),
        "active_matches": meta["active_matches"],
        "managed": len(managed),
        "desired": {key: {"is_ally": value[0], "is_rival": value[1]}
                    for key, value in sorted(desired.items())},
    }
