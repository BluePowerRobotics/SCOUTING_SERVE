"""报表接口（契约 §5）：总览表、单队情报页、战术板。

口径（D-097 / D-098 / D-082，写死在这里，别在别处再算一遍）：

- 均值分母 = **填了该字段**且 ``is_superseded=0`` 的行；没有样本返回 ``null``，不是 0。
- 率类字段（能否投大球等）额外给 ``*_sample_n``，让看板能说清"几个人看到过"。
- 已作废的旧流水不进任何均值；单队页单独给 ``superseded_count`` 说明被覆盖了几条。
"""

from __future__ import annotations

import json
import sqlite3
from statistics import fmean
from typing import Any, Iterable

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from ..core.errors import ApiError
from ..core.validation import extract_path_list, extract_points
from ..db.repo import (
    field_conflicts,
    match_relation,
    my_team_keys,
    next_own_match,
    payload_of,
    team_visible_images,
)
from ..db.rows import attachment_dict, match_dict, team_dict
from .deps import get_ctx, get_db, json_with_etag, require_team

router = APIRouter(prefix="/api", tags=["reports"])

OVERVIEW_COLUMNS = ["队号", "队名", "得分均值", "自动球数均值", "能否投大球", "防守评分", "记录数"]

# 契约 §5 的列名映射到 forms.json 里的字段 key（字段真相源变了这里会跟着变空，但不会崩）
SCORE_FIELD = "teleop_score"
AUTO_BALLS_FIELD = "auto_balls"
CAN_SHOOT_FIELD = "can_shoot_large"
DEFENSE_FIELD = "defense_rating"
# D-119：路径/打点拆进阶段题；旧记录的 paths / tap_points 仍然读，历史图不因改名消失
PATHS_FIELDS = ("auto_paths", "teleop_paths", "paths")
TAP_FIELDS = ("pollen_zone_dots", "nectar_zone_dots", "tap_points")

# 简报的展示上限（超过时前端写「另有 N 条未显示」，不再静默截断）：
# 赛前只看 5 条冲突容易漏掉真正打架的字段；路径/打点是场上信息，多留一些。
TACTIC_PATHS_LIMIT = 20
TACTIC_TAP_LIMIT = 30
TACTIC_CONFLICTS_LIMIT = 10
TACTIC_SUMMARIES_LIMIT = 10
SUMMARY_FIELD = "summary"


def _numbers(
    rows: Iterable[sqlite3.Row],
    field: str,
    bounds: dict[str, tuple[float | None, float | None]] | None = None,
) -> tuple[list[float], int]:
    """取某字段的数值样本。

    ``bounds`` 存在时，**超出 forms.json 声明范围的值不进样本**，并单独计数返回。
    为什么不是整行剔除：``flagged=1`` 里绝大多数是「路径点数超标」这类格式标记
    （实测 451/780），整行剔除会把正常得分一起扔掉；而越界的那个值本身确实不能参与
    均值——一条 9999 分能把场均从 311 抬到 1387（t40 实测）。
    """
    values: list[float] = []
    dropped = 0
    lo, hi = (bounds or {}).get(field, (None, None))
    for row in rows:
        payload = payload_of(row)
        if field not in payload:
            continue
        value = payload[field]
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            number = float(value)
            if (lo is not None and number < lo) or (hi is not None and number > hi):
                dropped += 1
                continue
            values.append(number)
    return values, dropped


def _rate(rows: Iterable[sqlite3.Row], field: str) -> tuple[float | None, int]:
    values: list[float] = []
    for row in rows:
        payload = payload_of(row)
        if field not in payload:
            continue
        value = payload[field]
        if isinstance(value, bool):
            values.append(1.0 if value else 0.0)
        elif isinstance(value, (int, float)):
            values.append(1.0 if float(value) else 0.0)
    if not values:
        return None, 0
    return fmean(values), len(values)


def _mean(values: list[float]) -> float | None:
    return fmean(values) if values else None


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _bounds_of(store: Any, form_type: str) -> dict[str, tuple[float | None, float | None]]:
    """从 forms.json 取各数值字段声明的 min/max。

    统计口径必须跟着字段定义走：字段上限改了，均值自动跟着收紧，不会出现
    「表单不让填 9999，但报表把 9999 算进去」这种前后不一致。
    """
    bounds: dict[str, tuple[float | None, float | None]] = {}
    for key, field_def in (store.fields(form_type) or {}).items():
        lo, hi = field_def.get("min"), field_def.get("max")
        if lo is not None or hi is not None:
            bounds[key] = (lo, hi)
    return bounds


def _on_field_rows(conn: sqlite3.Connection, team_key: str | None = None) -> list[sqlite3.Row]:
    sql = "SELECT * FROM raw_response WHERE form_type = 'on_field' AND is_superseded = 0"
    params: list[Any] = []
    if team_key is not None:
        sql += " AND team_key = ?"
        params.append(team_key)
    sql += " ORDER BY created_at, id"
    return conn.execute(sql, params).fetchall()


def _drop_out_of_range_conflicts(
    conflicts: list[dict[str, Any]],
    bounds: dict[str, tuple[float | None, float | None]] | None,
) -> tuple[list[dict[str, Any]], int]:
    """丢掉矛盾块里超出字段声明范围的取值。

    均值早就按 ``bounds`` 剔除了越界样本，矛盾块却原样列出，于是同一页出现
    「标签写 0–3、票数写 7」这种自相矛盾的画面。返回 (清洗后的条目, 被丢掉的取值个数)。
    """
    if not bounds:
        return conflicts, 0
    kept: list[dict[str, Any]] = []
    dropped = 0
    for item in conflicts:
        lo, hi = bounds.get(str(item.get("field")), (None, None))
        if lo is None and hi is None:
            kept.append(item)
            continue
        values = list(item.get("values") or [])
        counts = list(item.get("counts") or [])
        keep_values: list[Any] = []
        keep_counts: list[int] = []
        for index, value in enumerate(values):
            out = isinstance(value, (int, float)) and not isinstance(value, bool) and (
                (lo is not None and float(value) < lo) or (hi is not None and float(value) > hi)
            )
            if out:
                dropped += 1
                continue
            keep_values.append(value)
            if index < len(counts):
                keep_counts.append(counts[index])
        # 越界值去掉后若只剩一种说法，它就不再是「不一致」，整条退出矛盾块。
        if len(keep_values) >= 2:
            kept.append({**item, "values": keep_values, "counts": keep_counts})
        elif keep_values:
            dropped += 1
    return kept, dropped


def _stats(rows: list[sqlite3.Row], bounds: dict[str, tuple[float | None, float | None]] | None = None) -> dict[str, Any]:
    scores, dropped_scores = _numbers(rows, SCORE_FIELD, bounds)
    auto, _ = _numbers(rows, AUTO_BALLS_FIELD, bounds)
    defense, _ = _numbers(rows, DEFENSE_FIELD, bounds)
    large_rate, large_n = _rate(rows, CAN_SHOOT_FIELD)
    return {
        "avg_score": _round(_mean(scores)),
        "avg_score_n": len(scores),
        "avg_auto_balls": _round(_mean(auto)),
        "avg_auto_balls_n": len(auto),
        "can_shoot_large": _round(large_rate, 3),
        "can_shoot_large_sample_n": large_n,
        "avg_defense": _round(_mean(defense)),
        "avg_defense_n": len(defense),
        "record_count": len(rows),
        # 被排除的越界样本数：看板要能解释「为什么 n 比记录数少」
        "excluded_score_n": dropped_scores,
    }


# ---------------------------------------------------------------------- 总览
@router.get("/report/overview")
def overview(request: Request, conn: sqlite3.Connection = Depends(get_db)) -> Response:
    bounds = _bounds_of(get_ctx(request).config, "on_field")
    teams = conn.execute("SELECT * FROM team ORDER BY team_key").fetchall()
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in _on_field_rows(conn):
        grouped.setdefault(row["team_key"], []).append(row)

    rows = []
    for team_row in teams:
        stats = _stats(grouped.get(team_row["team_key"], []), bounds)
        rows.append(
            {
                "team_key": team_row["team_key"],
                "team_name": team_row["team_name"],
                "avg_score": stats["avg_score"],
                "avg_auto_balls": stats["avg_auto_balls"],
                "can_shoot_large": stats["can_shoot_large"],
                "avg_defense": stats["avg_defense"],
                "record_count": stats["record_count"],
                # 附加样本数：看板能区分「没人看过」和「看过 3 场」
                "avg_score_n": stats["avg_score_n"],
                "avg_auto_balls_n": stats["avg_auto_balls_n"],
                "can_shoot_large_sample_n": stats["can_shoot_large_sample_n"],
                "avg_defense_n": stats["avg_defense_n"],
            }
        )
    payload = {"columns": OVERVIEW_COLUMNS, "rows": rows}
    return json_with_etag(request, payload)


# ---------------------------------------------------------------------- 单队情报
@router.get("/report/team/{team_key}")
def team_report(
    team_key: str, request: Request, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    team_row = require_team(conn, team_key)
    key = team_row["team_key"]
    bounds = _bounds_of(get_ctx(request).config, "on_field")

    profile_row = conn.execute(
        """
        SELECT * FROM raw_response
        WHERE team_key = ? AND form_type = 'off_field' AND is_superseded = 0
        ORDER BY created_at DESC, id DESC LIMIT 1
        """,
        (key,),
    ).fetchone()
    profile: dict[str, Any] = {}
    profile_id = None
    profile_edited_by = None
    profile_updated_at = None
    if profile_row is not None:
        from ..core.timeutil import to_local_iso
        from ..db.repo import latest_edit_by

        profile = payload_of(profile_row)
        profile_id = int(profile_row["id"])
        profile_edited_by = latest_edit_by(conn, profile_id) or profile_row["submitter"]
        profile_updated_at = to_local_iso(profile_row["updated_at"])

    image_rows = team_visible_images(conn, key)
    image_items = [attachment_dict(row) for row in image_rows]

    match_rows = conn.execute(
        """
        SELECT r.* FROM raw_response r
        WHERE r.team_key = ? AND r.form_type = 'on_field' AND r.is_superseded = 0
        ORDER BY r.match_label, r.id
        """,
        (key,),
    ).fetchall()
    schedule = {
        row["match_label"]: row
        for row in conn.execute("SELECT * FROM event_match").fetchall()
    }

    grouped: dict[str | None, list[sqlite3.Row]] = {}
    for row in match_rows:
        grouped.setdefault(row["match_label"], []).append(row)

    matches: list[dict[str, Any]] = []
    for label, rows in grouped.items():
        scores, _ = _numbers(rows, SCORE_FIELD, bounds)
        paths: list[dict[str, Any]] = []
        for row in rows:
            payload = payload_of(row)
            # 库内 shape 可能是契约对象（{"points":[...]}）或历史裸点数组，读取侧统一还原成点数组
            for field_key in PATHS_FIELDS:
                for points in extract_path_list(payload.get(field_key)):
                    paths.append(
                        {"points": points, "response_id": row["id"], "submitter": row["submitter"]}
                    )
        latest = max(rows, key=lambda r: (r["created_at"], r["id"]))
        matches.append(
            {
                "match_label": label,
                "record_count": len(rows),
                "record_id": int(latest["id"]),
                "avg_score": _round(_mean(scores)),
                "paths": paths,
            }
        )
    matches.sort(
        key=lambda item: (
            schedule.get(item["match_label"]) is None,
            (schedule[item["match_label"]]["scheduled_at"] or "") if schedule.get(item["match_label"]) else "",
            item["match_label"] or "",
        )
    )

    all_rows = _on_field_rows(conn, key)
    stats = _stats(all_rows, bounds)
    superseded_count = int(
        conn.execute(
            "SELECT count(*) FROM raw_response WHERE team_key = ? AND form_type = 'on_field' AND is_superseded = 1",
            (key,),
        ).fetchone()[0]
    )
    payload: dict[str, Any] = {
        "team": team_dict(team_row),
        "images": [item["rel_path"] for item in image_items],
        "image_items": image_items,
        "profile": profile,
        "profile_id": profile_id,
        "profile_updated_at": profile_updated_at,
        "profile_edited_by": profile_edited_by,
        "matches": matches,
        "aggregate": {
            "matches_seen": len(matches),
            "avg_score": stats["avg_score"],
            "avg_score_n": stats["avg_score_n"],
            "can_shoot_large_rate": stats["can_shoot_large"],
            "can_shoot_large_sample_n": stats["can_shoot_large_sample_n"],
            "superseded_count": superseded_count,
        },
    }
    return payload


# ---------------------------------------------------------------------- 战术板
def _opponent_payload(
    conn: sqlite3.Connection,
    team_key: str,
    bounds: dict[str, tuple[float | None, float | None]] | None = None,
) -> dict[str, Any]:
    team_row = conn.execute("SELECT * FROM team WHERE team_key = ?", (team_key,)).fetchone()
    rows = _on_field_rows(conn, team_key)
    stats = _stats(rows, bounds)
    image_items = [attachment_dict(row) for row in team_visible_images(conn, team_key, limit=6)]

    paths: list[dict[str, Any]] = []
    # 同一条答卷里可能塞了多条路径（每个路径字段都是数组），按 (match_label, submitter, 点集指纹)
    # 去重：赛场上多人各画一条是正常的，但同一人同一场重复导入会原样出现两次。
    seen_paths: set[tuple[str, str, str]] = set()
    paths_total = 0
    for row in rows:
        payload = payload_of(row)
        # 契约形状 [{"points":[...]}] 与历史裸点数组都兼容（校验层已统一，但老数据可能还在）
        for field_key in PATHS_FIELDS:
            for points in extract_path_list(payload.get(field_key)):
                fingerprint = json.dumps(points, sort_keys=True, ensure_ascii=False)
                dedup_key = (str(row["match_label"] or ""), str(row["submitter"] or ""), fingerprint)
                if dedup_key in seen_paths:
                    continue
                seen_paths.add(dedup_key)
                paths_total += 1
                if len(paths) >= TACTIC_PATHS_LIMIT:
                    continue
                paths.append(
                    {
                        "match_label": row["match_label"],
                        "points": points,
                        "submitter": row["submitter"],
                    }
                )
    # 关键位置打点（D-119：小球热区/大球热区各一张，旧记录的 tap_points 也读）。
    # 每个 tap_dots 字段是**单个点集**（{"points":[...]}），不是路径数组，所以用 extract_points，
    # 并且一场只有一份「关键位置图」，按记录人各画一张没有意义 —— 这里直接合并成一张图。
    tap_points: list[list[float]] = []
    tap_seen: set[str] = set()
    tap_points_total = 0
    for row in rows:
        payload = payload_of(row)
        for field_key in TAP_FIELDS:
            for point in extract_points(payload.get(field_key)):
                fingerprint = json.dumps(point, sort_keys=True, ensure_ascii=False)
                if fingerprint in tap_seen:
                    continue
                tap_seen.add(fingerprint)
                tap_points_total += 1
                if len(tap_points) < TACTIC_TAP_LIMIT:
                    tap_points.append(point)

    raw_conflicts = field_conflicts(
        [{"payload": payload_of(row), "submitter": row["submitter"]} for row in rows]
    )
    # 「一句话总结」是全场信息密度最高的字段，但它在 CONFLICT_EXCLUDE 里（自由文本不该比冲突），
    # 于是从来没有进过简报。这里单独收一遍：同一个人重复填同一句只算一票。
    summary_buckets: dict[str, list[str]] = {}
    for row in rows:
        text = payload_of(row).get(SUMMARY_FIELD)
        if not isinstance(text, str):
            continue
        text = text.strip()
        if not text:
            continue
        summary_buckets.setdefault(text, []).append(str(row["submitter"] or ""))
    summaries = [
        {"text": text, "count": len(set(submitters))}
        for text, submitters in sorted(
            summary_buckets.items(), key=lambda item: (-len(set(item[1])), item[0])
        )[:TACTIC_SUMMARIES_LIMIT]
    ]

    # 真矛盾优先占名额：merged 的条目只是「有人看得更全」，不该挤掉打架的字段。
    # 越界值（如 auto_tips 填了 7，字段声明是 0–3）不能进「多人填写不一致」：
    # 均值早已按 bounds 剔除，矛盾块却原样列出，于是同一页出现「标签写 0–3、票数写 7」，
    # 队员会以为表格或字段说明错了。这里先整条丢弃并计数、再截断，交由前端注明余量。
    real = [item for item in raw_conflicts if not item.get("merged")]
    merged = [item for item in raw_conflicts if item.get("merged")]
    ordered_conflicts, out_of_range_conflicts = _drop_out_of_range_conflicts(real + merged, bounds)
    conflicts_total = len(ordered_conflicts)
    conflicts = [
        {
            "field": item["field"],
            "values": item["values"],
            "counts": item["counts"],
            **({"merged": True} if item.get("merged") else {}),
        }
        for item in ordered_conflicts[:TACTIC_CONFLICTS_LIMIT]
    ]
    return {
        "team_key": team_key,
        "team_name": team_row["team_name"] if team_row else None,
        "images": [item["rel_path"] for item in image_items],
        "image_items": image_items,
        "capabilities": {
            "avg_score": stats["avg_score"],
            "avg_score_n": stats["avg_score_n"],
            # 被排除的越界样本：不解释清楚的话，看板会以为「记录数 13 但 n=12」是 bug
            "excluded_score_n": stats["excluded_score_n"],
            "can_shoot_large_rate": stats["can_shoot_large"],
            "can_shoot_large_sample_n": stats["can_shoot_large_sample_n"],
            "avg_defense": stats["avg_defense"],
            "record_count": stats["record_count"],
        },
        "paths": {"on_field": paths},
        "tap_points": tap_points,
        "conflicts": conflicts,
        # 被丢掉的越界取值个数：前端据此写「另有 N 个越界值未列出」，
        # 否则队员会以为记录被吞了（D-097 的口径一致原则）。
        "out_of_range_conflicts": out_of_range_conflicts,
        # 「看过几场」≠「记录数」：一场可能 5 个人填，也可能 1 个人填 3 遍。
        # 赛前判断可信度看的是前者，所以单独给出去重后的场次数。
        "matches_seen": len({str(row["match_label"]) for row in rows if row["match_label"]}),
        "summaries": summaries,
        # 超出展示上限的条数：前端据此写「另有 N 条未显示」，不再静默截断。
        "paths_total": paths_total,
        "tap_points_total": tap_points_total,
        "conflicts_total": conflicts_total,
        "summaries_total": len(summary_buckets),
        "profile": payload_of(conn.execute(
            """
            SELECT * FROM raw_response
            WHERE team_key = ? AND form_type = 'off_field' AND is_superseded = 0
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (team_key,),
        ).fetchone() or {"payload": "{}"}),
    }


@router.get("/report/tactic")
def tactic_report(
    request: Request,
    match_label: str | None = None,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    bounds = _bounds_of(get_ctx(request).config, "on_field")
    mine = my_team_keys(conn)
    if match_label:
        # 赛程表点某场看简报：按场次名精确取场，不依赖「时间上的下一场」。
        match_row = conn.execute(
            "SELECT * FROM event_match WHERE match_label = ? ORDER BY match_no, id LIMIT 1",
            (match_label,),
        ).fetchone()
        if match_row is None:
            raise ApiError(404, "NOT_FOUND", f"没有找到场次 {match_label}", "match_label")
    else:
        match_row = next_own_match(conn, mine)
    if match_row is None:
        return {
            "next_match": None,
            "opponents": [],
            "note": (
                "没有找到我方（" + ", ".join(mine) + "）的下一场比赛；请导入赛程 CSV、检查 app_config.my_team_keys"
                if mine
                else "app_config.my_team_keys 为空，无法判断哪场是我方比赛"
            ),
        }
    relation = match_relation(match_row, mine)
    # FTC 2v2：同色是同盟，异色才是对手。opponents 只放真对手（D-027 修正）。
    opponent_keys = [key for key, rel in relation.items() if rel == "opponent"]
    ally_keys = [key for key, rel in relation.items() if rel == "ally"]
    schedule = match_dict(match_row)
    return {
        "next_match": {
            **schedule,
            "opponents": opponent_keys,
            "allies": ally_keys,
            "relation": relation,
        },
        "opponents": [_opponent_payload(conn, key, bounds) for key in opponent_keys],
        "allies": [_opponent_payload(conn, key, bounds) for key in ally_keys],
    }
