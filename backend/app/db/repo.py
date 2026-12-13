"""可复用的查询/写入片段（路由与报表共用，避免 SQL 散落各文件）。"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Iterable

from ..core.timeoffset import logical_utc_now
from ..core.timeutil import to_local_iso, utc_now
from .rows import parse_notes, parse_payload

NUMBER_KEY_RE = re.compile(r"^\d{4,5}$")
NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%SZ','now')"

# 比赛日推进规则（用户 2026-12-10 拍板）：一场的结束时间 = 下一场开始时间 - 10 秒；
# 最后一场没有「下一场」，按相邻场间隔顺延。
END_BUFFER_SECONDS = 10
DEFAULT_MATCH_MINUTES = 6


def _parse_scheduled_at(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def match_end_times(conn: sqlite3.Connection) -> dict[int, datetime | None]:
    """每场比赛的结束时间（match id → UTC datetime）。

    规则：结束 = 下一场开始 - END_BUFFER_SECONDS；末场按相邻场间隔顺延。
    scheduled_at 为空的场没有时间轴，返回 None（视为尚未安排、永不结束）。
    """
    rows = conn.execute(
        "SELECT id, scheduled_at FROM event_match "
        "ORDER BY (scheduled_at IS NULL), scheduled_at, match_no, id"
    ).fetchall()
    starts = [_parse_scheduled_at(row["scheduled_at"]) for row in rows]
    ends: dict[int, datetime | None] = {}
    for index, row in enumerate(rows):
        start = starts[index]
        if start is None:
            ends[row["id"]] = None
            continue
        if index + 1 < len(rows) and starts[index + 1] is not None:
            ends[row["id"]] = starts[index + 1] - timedelta(seconds=END_BUFFER_SECONDS)
        else:
            duration = (
                start - starts[index - 1]
                if index > 0 and starts[index - 1] is not None
                else timedelta(minutes=DEFAULT_MATCH_MINUTES)
            )
            ends[row["id"]] = start + duration
    return ends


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
    """D-027：我方下一场比赛（按比赛日时间推进）。

    一场比赛在「下一场开始前 10 秒」结束；已结束的场不再作为「下一场」返回。
    scheduled_at 为空的排最后（D-076），且不参与时间推进（视为尚未安排具体时刻）。
    """
    keys = [k for k in mine]
    if not keys:
        return None
    marks = ",".join("?" for _ in keys)
    sql = f"""
        SELECT * FROM event_match
        WHERE status = 'scheduled'
          AND (red_1 IN ({marks}) OR red_2 IN ({marks}) OR blue_1 IN ({marks}) OR blue_2 IN ({marks}))
        ORDER BY (scheduled_at IS NULL), scheduled_at, match_no, id
    """
    ends = match_end_times(conn)
    # P5 逻辑时间偏移：只有「现在到哪了」读偏移后的时间（docs/17 §6）
    now = logical_utc_now()
    for row in conn.execute(sql, keys * 4).fetchall():
        end = ends.get(row["id"])
        if end is None or end > now:
            return row
    return None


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
    "auto_paths",
    "teleop_paths",
    "pollen_zone_dots",
    "nectar_zone_dots",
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


def field_notes_of(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """docs/04 §13.1：raw_response.field_notes 的 JSON 对象；NULL / '{}' 都返回 {}。

    老库（v1）行这一列是 NULL，读出来就是空 dict，不需要回填。
    """
    return parse_notes(row)


def latest_photo(conn: sqlite3.Connection, team_key: str) -> sqlite3.Row | None:
    """报告「照片」列（D-135）：最新 off_field 首图，没有就取最新 on_field 首图。

    只要有效行（is_superseded=0）；取每份记录里 sort_order 最小的那张。
    """
    for form_type in ("off_field", "on_field"):
        row = conn.execute(
            """
            SELECT a.* FROM attachment a
            JOIN raw_response r ON r.id = a.response_id
            WHERE r.team_key = ? AND r.form_type = ? AND r.is_superseded = 0
            ORDER BY r.created_at DESC, r.id DESC, a.sort_order, a.id
            LIMIT 1
            """,
            (team_key, form_type),
        ).fetchone()
        if row is not None:
            return row
    return None


def latest_field_value(
    conn: sqlite3.Connection, team_key: str, form_type: str, key: str
) -> tuple[Any, str | None]:
    """某队最新一份（该表单）记录里某个字段的值 → ``(value, response_id)``。

    D-135 / 契约 §10.4：报告「底盘类型」列取最新 off_field 的 drivetrain，
    没有档案才回落到最新 on_field。只读有效行，不做旧口径映射（映射在报告层做）。
    """
    row = conn.execute(
        """
        SELECT id, payload FROM raw_response
        WHERE team_key = ? AND form_type = ? AND is_superseded = 0
        ORDER BY created_at DESC, id DESC LIMIT 1
        """,
        (team_key, form_type),
    ).fetchone()
    if row is None:
        return None, None
    return parse_payload(row["payload"]).get(key), str(row["id"])


def pick_row(conn: sqlite3.Connection, team_key: str) -> sqlite3.Row | None:
    """docs/04 §13.2：该队当前的人工「建议选盟」标记（无则 None）。"""
    return conn.execute("SELECT * FROM team_pick WHERE team_key = ?", (team_key,)).fetchone()


def all_picks(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """一次性取全表，供 overview 批量填 pick（避免 N+1 查询）。"""
    rows = conn.execute("SELECT * FROM team_pick").fetchall()
    return {str(row["team_key"]): pick_dict(row) for row in rows}


def team_rp(conn: sqlite3.Connection, team_key: str) -> sqlite3.Row | None:
    """docs/04 §14（D-164）：该队当前官方 RP 快照，未导入则 None。"""
    return conn.execute("SELECT * FROM team_rp WHERE team_key = ?", (team_key,)).fetchone()


def all_team_rp(conn: sqlite3.Connection) -> dict[str, float]:
    """一次性取全表（team_key → 场均 RP），供 overview 批量填充（避免 N+1）。"""
    rows = conn.execute("SELECT team_key, rp FROM team_rp").fetchall()
    return {str(row["team_key"]): float(row["rp"]) for row in rows}


def pick_dict(row: sqlite3.Row | dict[str, Any] | None) -> dict[str, Any] | None:
    """契约 §10.4/§10.5 的 pick 形状；无记录返回 None（不是空对象）。"""
    if row is None:
        return None
    return {
        "status": row["status"],
        "stars": row["stars"],
        "note": row["note"],
        "updated_by": row["updated_by"],
        "updated_at": to_local_iso(row["updated_at"]) if row["updated_at"] else None,
    }


def touch(conn: sqlite3.Connection, response_id: int) -> str:
    """更新 updated_at，返回新的 UTC 时间串。"""
    stamp = utc_now()
    conn.execute("UPDATE raw_response SET updated_at = ? WHERE id = ?", (stamp, response_id))
    return stamp
