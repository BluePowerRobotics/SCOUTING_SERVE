"""可复用的查询/写入片段（路由与报表共用，避免 SQL 散落各文件）。"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Iterable

from ..core.timeutil import utc_now
from .rows import parse_payload

NUMBER_KEY_RE = re.compile(r"^\d{4,5}$")
NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%SZ','now')"


def my_team_keys(conn: sqlite3.Connection) -> list[str]:
    row = conn.execute("SELECT my_team_keys FROM app_config WHERE id = 1").fetchone()
    if not row:
        return []
    try:
        keys = json.loads(row["my_team_keys"] or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    return [str(k) for k in keys if NUMBER_KEY_RE.match(str(k))]


def next_own_match(conn: sqlite3.Connection, mine: Iterable[str]) -> sqlite3.Row | None:
    """D-027：我方下一场比赛（scheduled_at 为空的排最后，D-076）。"""
    keys = [k for k in mine]
    if not keys:
        return None
    marks = ",".join("?" for _ in keys)
    sql = f"""
        SELECT * FROM event_match
        WHERE status = 'scheduled'
          AND (red_1 IN ({marks}) OR red_2 IN ({marks}) OR blue_1 IN ({marks}) OR blue_2 IN ({marks}))
        ORDER BY (scheduled_at IS NULL), scheduled_at, match_no, id
        LIMIT 1
    """
    return conn.execute(sql, keys * 4).fetchone()


def opponents_of(match_row: sqlite3.Row, mine: Iterable[str]) -> list[str]:
    mine_set = set(mine)
    result: list[str] = []
    for slot in ("red_1", "red_2", "blue_1", "blue_2"):
        key = match_row[slot]
        if key and key not in mine_set and key not in result:
            result.append(key)
    return result


def match_relation(match_row: sqlite3.Row, mine: Iterable[str]) -> dict[str, str]:
    """每支参赛队与本方的阵营关系（D-027 修正）。

    FTC 是 2v2：同色（红红 / 蓝蓝）是**同盟**，异色才是**对手**。
    早先 ``opponents_of`` 把「不在 my_team_keys 里」的全当对手，
    导致战术简报把红 2 的队友也标成「对手」。
    """
    mine_set = set(mine)
    relation: dict[str, str] = {}
    for slot in ("red_1", "red_2", "blue_1", "blue_2"):
        key = match_row[slot]
        if not key:
            continue
        relation.setdefault(key, "ally" if key in mine_set else "unknown")
    # 先定我方所在的颜色，再把同色未定的抬成同盟、异色未定的定为对手
    my_colors = {
        color
        for color in ("red", "blue")
        if any(match_row[f"{color}_{i}"] in mine_set for i in (1, 2))
    }
    for slot in ("red_1", "red_2", "blue_1", "blue_2"):
        key = match_row[slot]
        if not key:
            continue
        color = slot.split("_")[0]
        if key in mine_set:
            relation[key] = "self"
        elif color in my_colors:
            relation[key] = "ally"
        else:
            relation[key] = "opponent"
    return relation


def current_profile_row(conn: sqlite3.Connection, team_key: str) -> sqlite3.Row | None:
    """D-074：off_field 的「当前档案」= 该队最新的非作废 off_field 行。"""
    return conn.execute(
        """
        SELECT * FROM raw_response
        WHERE team_key = ? AND form_type = 'off_field' AND is_superseded = 0
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (team_key,),
    ).fetchone()


def current_profile_rows(conn: sqlite3.Connection, team_keys: Iterable[str] | None = None) -> list[sqlite3.Row]:
    if team_keys is None:
        return conn.execute(
            """
            SELECT r.* FROM raw_response r
            WHERE r.form_type = 'off_field' AND r.is_superseded = 0
              AND r.id = (
                SELECT x.id FROM raw_response x
                WHERE x.team_key = r.team_key AND x.form_type = 'off_field' AND x.is_superseded = 0
                ORDER BY x.created_at DESC, x.id DESC LIMIT 1
              )
            ORDER BY r.team_key
            """
        ).fetchall()
    keys = list(team_keys)
    if not keys:
        return []
    marks = ",".join("?" for _ in keys)
    return conn.execute(
        f"""
        SELECT r.* FROM raw_response r
        WHERE r.form_type = 'off_field' AND r.is_superseded = 0 AND r.team_key IN ({marks})
          AND r.id = (
            SELECT x.id FROM raw_response x
            WHERE x.team_key = r.team_key AND x.form_type = 'off_field' AND x.is_superseded = 0
            ORDER BY x.created_at DESC, x.id DESC LIMIT 1
          )
        ORDER BY r.team_key
        """,
        keys,
    ).fetchall()


def supersede_responses(
    conn: sqlite3.Connection,
    *,
    team_key: str,
    form_type: str,
    match_label: str | None,
    submitter: str,
    keep_id: int | None = None,
) -> list[int]:
    """把同一（队伍, 表单, 场次, 提交者）的旧行标为作废（D-074，仅 on_field/direct 使用）。"""
    where = (
        "team_key = ? AND form_type = ? AND IFNULL(match_label, '') = IFNULL(?, '') "
        "AND submitter = ? AND is_superseded = 0"
    )
    params: list[Any] = [team_key, form_type, match_label, submitter]
    if keep_id is not None:
        where += " AND id <> ?"
        params.append(keep_id)
    ids = [int(row["id"]) for row in conn.execute(f"SELECT id FROM raw_response WHERE {where}", params)]
    if ids:
        conn.execute(
            f"UPDATE raw_response SET is_superseded = 1, updated_at = {NOW_SQL} WHERE {where}",
            params,
        )
    return ids


def latest_edit_by(conn: sqlite3.Connection, response_id: int) -> str | None:
    row = conn.execute(
        "SELECT edited_by FROM edit_log WHERE response_id = ? ORDER BY edited_at DESC, id DESC LIMIT 1",
        (response_id,),
    ).fetchone()
    return row["edited_by"] if row else None


def edit_counts(conn: sqlite3.Connection, response_ids: Iterable[int]) -> dict[int, int]:
    """批量取每条答卷的 edit_log 行数（t18）：一条聚合查询，避免列表接口 N+1。"""
    ids = [int(i) for i in response_ids]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""
        SELECT response_id, count(*) AS cnt FROM edit_log
        WHERE response_id IN ({marks}) GROUP BY response_id
        """,
        ids,
    ).fetchall()
    return {int(row["response_id"]): int(row["cnt"]) for row in rows}


def attachments_for(conn: sqlite3.Connection, response_ids: Iterable[int]) -> list[sqlite3.Row]:
    ids = [int(i) for i in response_ids]
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return conn.execute(
        f"SELECT * FROM attachment WHERE response_id IN ({marks}) ORDER BY response_id, sort_order, id",
        ids,
    ).fetchall()


def team_visible_images(conn: sqlite3.Connection, team_key: str, limit: int = 10) -> list[sqlite3.Row]:
    """某队所有「有效」记录上的图片（先到先显示；档案优先）。"""
    return conn.execute(
        """
        SELECT a.* FROM attachment a
        JOIN raw_response r ON r.id = a.response_id
        WHERE r.team_key = ? AND r.is_superseded = 0
        ORDER BY CASE r.form_type WHEN 'off_field' THEN 0 ELSE 1 END, a.sort_order, a.id
        LIMIT ?
        """,
        (team_key, limit),
    ).fetchall()


# 不参与「多人填了不一致」比对的字段：自由文本、几何、图片
CONFLICT_EXCLUDE = {
    "paths",
    "tap_points",
    "summary",
    "oral_note",
    "pit_photos",
    "interview_source",
    "launcher_detail",
    "auto_path_id",
    "t_text",
    "t_text_long",
    "t_paths",
    "t_tap_dots",
    "t_image",
}


def field_conflicts(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一（队, 表单, 场次）多人填写时字段取值不一致的列表（D-082）。"""
    buckets: dict[str, dict[str, list[str]]] = {}
    for row in rows:
        payload = row.get("payload") or {}
        submitter = str(row.get("submitter") or "")
        for key, value in payload.items():
            if key in CONFLICT_EXCLUDE or value is None:
                continue
            token = json.dumps(value, ensure_ascii=False, sort_keys=True)
            buckets.setdefault(key, {}).setdefault(token, []).append(submitter)
    conflicts: list[dict[str, Any]] = []
    for key in sorted(buckets):
        values = buckets[key]
        if len(values) < 2:
            continue
        # 多选字段（值为数组）先按「集合并集 vs 各自子集」判一次：
        # A 勾了 {推花园}、B 勾了 {推花园, 投花, ...}，这不是矛盾，
        # 只是 B 观察得更全 —— 列成「多人填写不一致」纯属噪音，
        # 反而把真正打架的字段（比如自动阶段做成了吗）挤掉。
        if _is_subset_family(values):
            merged: list[str] = []
            for token in values:
                for item in json.loads(token):
                    if item not in merged:
                        merged.append(item)
            all_submitters = {s for token in values for s in values[token]}
            conflicts.append(
                {
                    "field": key,
                    "values": [merged],
                    "counts": [len(all_submitters)],
                    "submitters": [s for token in values for s in values[token]],
                    # merged=True 告诉前端：这不是矛盾，是有人看得更全，合并后展示即可。
                    "merged": True,
                }
            )
            continue
        conflicts.append(
            {
                "field": key,
                "values": [json.loads(token) for token in values],
                # 与 values 等长：每个取值分别被几个（去重后的）人填过，
                # 让简报能说「3 人说是 / 1 人说否」，而不是只列一串取值。
                "counts": [len(set(values[token])) for token in values],
                "submitters": [submitter for token in values for submitter in values[token]],
            }
        )
    return conflicts


def _is_subset_family(values: dict[str, list[str]]) -> bool:
    """判断多组数组取值是否只是「包含关系」（一个全包含其他），而非真冲突。

    只有全部取值都是数组、且其中某个集合包含了其余所有集合时才算。
    例如 [["garden"], ["garden","flower","cell"]] → True（不是冲突）；
    [["garden"], ["flower"]] → False（真冲突，各自看到了不同的得分方式）。
    """
    sets: list[set[Any]] = []
    for token in values:
        try:
            parsed = json.loads(token)
        except json.JSONDecodeError:
            return False
        if not isinstance(parsed, list) or not parsed:
            return False
        sets.append(set(json.dumps(item, sort_keys=True) for item in parsed))
    if len(sets) < 2:
        return False
    biggest = max(sets, key=len)
    return all(other <= biggest for other in sets)


def payload_of(row: sqlite3.Row) -> dict[str, Any]:
    return parse_payload(row["payload"])


def touch(conn: sqlite3.Connection, response_id: int) -> str:
    """更新 updated_at，返回新的 UTC 时间串。"""
    stamp = utc_now()
    conn.execute("UPDATE raw_response SET updated_at = ? WHERE id = ?", (stamp, response_id))
    return stamp
