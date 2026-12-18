"""报表接口（契约 §5、§10.4–§10.7）：总览表、单队情报页、战术简报、建议选盟。

口径（D-097 / D-098 / D-082，写死在这里，别在别处再算一遍）：

- 均值分母 = **填了该字段**且 ``is_superseded=0`` 的行；没有样本返回 ``null``，不是 0。
- 率类字段额外给 ``*_n``（参与统计的场次数），让看板能说清"几个人看到过"。
- 已作废的旧流水不进任何均值；单队页单独给 ``superseded_count`` 说明被覆盖了几条。

v0.2（docs/03 §10.4–§10.7 / docs/04 §13 / D-122～D-144）在这里新增的派生口径：

- ``auto_stability``：``round(5 × (0.5×PARK率 + 0.5×自动命中率))``（D-127）。
- ``collision_score``：由 ``collision_effect`` 症状推导 1/2/4，其余不计入（D-136）。
- ``defense_score`` / ``speed_score`` / ``interference_score``：1–5；旧 0–10 记录读取时
  ×0.5 四舍五入到 0.5 档，``interference_effect`` 6 档按 §10.11 映射，均不回写。
- 旧列名（``avg_auto_balls``、``avg_defense`` 等）**不再返回**；``avg_score`` /
  ``can_shoot_large`` / ``record_count`` 保留在行里但不作为列。
"""

from __future__ import annotations

import json
import sqlite3
from statistics import fmean
from typing import Any, Iterable

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from ..core.errors import ApiError
from ..core.report_config import tactic_settings, visible_blocks, visible_columns
from ..core.report_defaults import default_overview_report, default_tactic_report
from ..core.report_engine import RowSet, TeamView, compute_blocks, compute_metrics
from ..core.timeutil import to_local_iso, utc_now
from ..core.validation import extract_path_list, extract_points
from ..core.verdicts import load_verdicts, newest_by_field, public_verdict, verdicts_for_team
from ..db.connection import transaction
from ..db.repo import (
    all_picks,
    all_team_rp,
    field_conflicts,
    field_notes_of,
    latest_edit_by,
    latest_field_value,
    latest_photo,
    match_relation,
    my_team_keys,
    next_own_match,
    payload_of,
    pick_dict,
    pick_row,
    team_rp,
    team_visible_images,
)
from ..db.rows import attachment_dict, match_dict, team_dict
from .deps import get_ctx, get_db, json_with_etag, require_team
from .schemas import PickUpdate

router = APIRouter(prefix="/api", tags=["reports"])

# 契约 §10.4：16 列，逐字冻结（顺序也是契约的一部分，别改）。
OVERVIEW_COLUMNS = [
    "队号",
    "照片",
    "底盘类型",
    "自动稳定",
    "循环数",
    "末60s花区",
    "小球命中率",
    "大球命中率",
    "总命中率",
    "耐撞(1-5)",
    "防守强度(1-5)",
    "速度印象(1-5)",
    "RP贡献",
    "建议选盟",
    "近端命中",
    "远端命中",
]

# 契约 §5 的列名映射到 forms.json 里的字段 key（字段真相源变了这里会跟着变空，但不会崩）
SCORE_FIELD = "teleop_score"
CAN_SHOOT_FIELD = "can_shoot_large"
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

# 契约 §10.6：简报里逐场原始数据最多取最近 5 场（按 created_at 倒序）。
TACTIC_PICKS_LIMIT = 5

# 契约 §10.11：旧 interference_effect（6 档单选）→ interference_score（1–5）。
INTERFERENCE_LEGACY = {
    "no_interference": 1,
    "no_effect": 2,
    "slight": 3,
    "heavy": 4,
    "blocked": 5,
    "unclear": None,
}

# 契约 §10.11：旧 0–10 评分 → 1–5（×0.5 四舍五入到 0.5 档）。新记录本来就是 1–5。
RATING_SCALE_MAX = 5

# D-136：collision_effect 症状 → 耐撞分（越大越耐撞）。没被撞过/看不清/未填不计入。
COLLISION_SCORES = {"tip_over": 1.0, "drop": 2.0, "yaw": 2.0, "fine": 4.0}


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


def _off_field_rows(conn: sqlite3.Connection, team_key: str) -> list[sqlite3.Row]:
    """某队全部未作废的场下档案记录（报告引擎的 off_field 来源，按时间正序）。"""
    return conn.execute(
        "SELECT * FROM raw_response WHERE form_type = 'off_field' AND is_superseded = 0"
        " AND team_key = ? ORDER BY created_at, id",
        (team_key,),
    ).fetchall()


def _bounds_by_form(store: Any) -> dict[str, dict[str, tuple[float | None, float | None]]]:
    """两张表单的字段边界；store 为 None 时不给边界（报告引擎按无边界处理）。"""
    if store is None:
        return {"on_field": {}, "off_field": {}}
    return {
        "on_field": _bounds_of(store, "on_field"),
        "off_field": _bounds_of(store, "off_field"),
    }


def _team_rows_by_team(conn: sqlite3.Connection, match_label: str | None) -> dict[str, list[sqlite3.Row]]:
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in _on_field_rows(conn):
        if match_label and row["match_label"] != match_label:
            continue
        grouped.setdefault(row["team_key"], []).append(row)
    return grouped


def _off_rows_by_team(conn: sqlite3.Connection) -> dict[str, list[sqlite3.Row]]:
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute(
        "SELECT * FROM raw_response WHERE form_type = 'off_field' AND is_superseded = 0"
        " ORDER BY created_at, id"
    ).fetchall():
        grouped.setdefault(row["team_key"], []).append(row)
    return grouped


# ---------------------------------------------------------------------- v0.2 派生
def _legacy_rating(value: Any) -> float | None:
    """契约 §10.11：旧 0–10 评分 ×0.5 并四舍五入到 0.5 档；新记录（≤5）原样。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number <= RATING_SCALE_MAX:
        return number
    return round(number) / 2


def _rating_samples(
    rows: Iterable[sqlite3.Row],
    field: str,
    bounds: dict[str, tuple[float | None, float | None]] | None = None,
) -> tuple[list[float], int]:
    """1–5 评分样本：先做旧口径映射，再按当前 bounds 剔除越界值。"""
    values: list[float] = []
    dropped = 0
    lo, hi = (bounds or {}).get(field, (None, None))
    for row in rows:
        payload = payload_of(row)
        if field not in payload:
            continue
        number = _legacy_rating(payload[field])
        if number is None:
            continue
        if (lo is not None and number < lo) or (hi is not None and number > hi):
            dropped += 1
            continue
        values.append(number)
    return values, dropped


def _interference_samples(rows: Iterable[sqlite3.Row]) -> list[float]:
    """干扰强度 1–5：新字段优先，旧 interference_effect 按 §10.11 映射。"""
    values: list[float] = []
    for row in rows:
        payload = payload_of(row)
        score = payload.get("interference_score")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            number = float(score)
            if 1 <= number <= 5:
                values.append(number)
                continue
        legacy = payload.get("interference_effect")
        if isinstance(legacy, str):
            mapped = INTERFERENCE_LEGACY.get(legacy.strip())
            if mapped is not None:
                values.append(float(mapped))
    return values


def _auto_stability(rows: list[sqlite3.Row]) -> tuple[float | None, int]:
    """D-127 / docs/14 §7.3：自动稳定 = round(5 × (0.5×PARK率 + 0.5×自动命中率))。

    - 自动命中率 = Σauto_balls / Σauto_shot_attempts（分母为 0 视为没有）。
    - 没有 auto_balls 时退化为 ``round(5 × PARK率)``；两者都没有 → ``null``。
    - 只有命中率没有 PARK 时按同样规则退化为 ``round(5 × 命中率)``，
      权重按实际有的分量归一（两者都有时就是契约里的 0.5/0.5）。
    """
    park_rate, _park_n = _rate(rows, "auto_park")

    balls = 0.0
    shots = 0.0
    hit_rows = 0
    for row in rows:
        payload = payload_of(row)
        value = payload.get("auto_balls")
        attempts = payload.get("auto_shot_attempts")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if isinstance(attempts, bool) or not isinstance(attempts, (int, float)):
            continue
        balls += float(value)
        shots += float(attempts)
        hit_rows += 1
    hit_rate = (balls / shots) if shots > 0 else None

    components: list[tuple[float, float]] = []
    if park_rate is not None:
        components.append((0.5, park_rate))
    if hit_rate is not None:
        components.append((0.5, hit_rate))
    if not components:
        return None, 0
    weight = sum(w for w, _ in components)
    blended = sum(w * v for w, v in components) / weight
    contributing = 0
    for row in rows:
        payload = payload_of(row)
        if "auto_park" in payload or ("auto_balls" in payload and "auto_shot_attempts" in payload):
            contributing += 1
    return float(round(5 * blended)), contributing


def _collision_samples(rows: Iterable[sqlite3.Row]) -> tuple[list[float], dict[str, int]]:
    """D-136：翻车 1 / 掉球或偏航 2 / 被撞但没事 4；其余不计入。

    一行只出一个分（一行里既翻车又没事，按最严重的算）。返回 (样本, 症状计数)。
    """
    values: list[float] = []
    symptoms = {"yaw": 0, "drop": 0, "tip_over": 0}
    for row in rows:
        payload = payload_of(row)
        effects = payload.get("collision_effect")
        if isinstance(effects, str):
            effects = [effects]
        if not isinstance(effects, list):
            continue
        picked: float | None = None
        for item in effects:
            if not isinstance(item, str):
                continue
            key = item.strip()
            if key in symptoms:
                symptoms[key] += 1
            score = COLLISION_SCORES.get(key)
            if score is None:
                continue
            if picked is None or score < picked:
                picked = score
        if picked is not None:
            values.append(picked)
    return values, symptoms


def _last60(rows: list[sqlite3.Row]) -> tuple[bool, float | None, int]:
    """D-130：末 60s 花区 = score_focus == "flower"（布尔 + 比例 + 样本数）。"""
    flags: list[float] = []
    for row in rows:
        value = payload_of(row).get("score_focus")
        if isinstance(value, str) and value.strip():
            flags.append(1.0 if value.strip() == "flower" else 0.0)
    if not flags:
        return False, None, 0
    return any(flag == 1.0 for flag in flags), fmean(flags), len(flags)


def _derived(
    rows: list[sqlite3.Row],
    bounds: dict[str, tuple[float | None, float | None]],
    rp: float | None = None,
) -> dict[str, Any]:
    """契约 §10.4/§10.5 新增的全部派生指标（总览与单队页共用同一份口径）。

    ``rp`` 是官方场均 RP 快照（docs/04 §14，D-164）：调用方从 ``team_rp`` 读好再传进来，
    没导入就是 None —— 不在这里查库，因为本函数只做「由答卷行推出指标」。
    """
    stability, stability_n = _auto_stability(rows)
    cycles, _ = _numbers(rows, "teleop_cycles", bounds)
    pollen, _ = _numbers(rows, "pollen_accuracy", bounds)
    nectar, _ = _numbers(rows, "nectar_accuracy", bounds)
    total, _ = _numbers(rows, "total_accuracy", bounds)
    collision, _symptoms = _collision_samples(rows)
    defense, _ = _rating_samples(rows, "defense_rating", bounds)
    speed, _ = _rating_samples(rows, "speed_rating", bounds)
    interference = _interference_samples(rows)
    flower, flower_rate, flower_n = _last60(rows)
    return {
        "auto_stability": stability,
        "auto_stability_n": stability_n,
        "avg_teleop_cycles": _round(_mean(cycles)),
        "avg_teleop_cycles_n": len(cycles),
        "last60_flower": flower,
        "last60_flower_rate": _round(flower_rate, 3),
        "last60_flower_n": flower_n,
        "avg_pollen_accuracy": _round(_mean(pollen)),
        "avg_pollen_accuracy_n": len(pollen),
        "avg_nectar_accuracy": _round(_mean(nectar)),
        "avg_nectar_accuracy_n": len(nectar),
        "avg_total_accuracy": _round(_mean(total)),
        "avg_total_accuracy_n": len(total),
        "collision_score": _round(_mean(collision), 1),
        "collision_score_n": len(collision),
        "defense_score": _round(_mean(defense), 2),
        "defense_score_n": len(defense),
        "speed_score": _round(_mean(speed), 2),
        "speed_score_n": len(speed),
        "interference_score": _round(_mean(interference), 2),
        "interference_score_n": len(interference),
        # D-131 / 契约 §10.4：RP 来自官方快照（team_rp，D-164），没导入就是 null；
        # 近端/远端命中口径未定，恒 null + n=0。
        "rp_estimate": rp,
        "avg_near_accuracy": None,
        "avg_near_accuracy_n": 0,
        "avg_far_accuracy": None,
        "avg_far_accuracy_n": 0,
    }


def _category(team_row: sqlite3.Row) -> str:
    """契约 §10.4：由 is_ally / is_rival 推出；两者都是 false → "unknown"。"""
    if int(team_row["is_ally"] or 0):
        return "ally"
    if int(team_row["is_rival"] or 0):
        return "rival"
    return "unknown"


def _match_order_map(conn: sqlite3.Connection) -> dict[str, str]:
    """docs/14 §7.4：match_order = 该队第一次出场那场的时间（无出场则不在此表里）。"""
    order: dict[str, str] = {}
    for row in conn.execute(
        "SELECT scheduled_at, red_1, red_2, blue_1, blue_2 FROM event_match"
    ).fetchall():
        stamp = row["scheduled_at"] or ""
        if not stamp:
            continue
        for slot in ("red_1", "red_2", "blue_1", "blue_2"):
            key = row[slot]
            if not key:
                continue
            current = order.get(key)
            if current is None or stamp < current:
                order[key] = stamp
    return order


def _sort_rows(rows: list[dict[str, Any]], order: dict[str, str]) -> list[dict[str, Any]]:
    """有出场按时间升序；没出场的排最后，同档按队号升序（docs/14 §7.4）。"""
    return sorted(
        rows,
        key=lambda item: (
            order.get(item["team_key"]) is None,
            order.get(item["team_key"]) or "",
            item["team_key"],
        ),
    )


def _drivetrain(conn: sqlite3.Connection, team_key: str) -> str | None:
    """D-135 / 契约 §10.4：最新 off_field 的 drivetrain，没有档案才回落到 on_field。"""
    value, _ = latest_field_value(conn, team_key, "off_field", "drivetrain")
    if isinstance(value, str) and value.strip():
        return value.strip()
    value, _ = latest_field_value(conn, team_key, "on_field", "drivetrain")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _photo(conn: sqlite3.Connection, team_key: str) -> dict[str, Any] | None:
    """D-135：照片列取最新 off_field 首图，没有就取最新 on_field 首图。"""
    row = latest_photo(conn, team_key)
    if row is None:
        return None
    return {"rel_path": row["rel_path"], "thumb_rel_path": row["thumb_rel_path"]}


# ---------------------------------------------------------------------- 总览
def build_overview_payload(
    conn: sqlite3.Connection,
    *,
    category: str = "all",
    match_label: str | None = None,
    store: Any = None,
    report: dict[str, Any] | None = None,
    bounds: dict[str, dict[str, tuple[float | None, float | None]]] | None = None,
    report_ver: str | None = None,
    preview: bool = False,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """总览报告数据（正式接口与编辑器预览共用；旧字段全保留，新增 metrics/metric_n）。

    ``report`` 缺省为内置默认配置（与旧硬编码口径等价）。
    """
    report = report if report is not None else default_overview_report()
    bounds_by_form = bounds if bounds is not None else _bounds_by_form(store)
    bounds_on = bounds_by_form.get("on_field", {})
    column_specs = visible_columns(report)
    teams = conn.execute("SELECT * FROM team ORDER BY team_key").fetchall()
    picks = all_picks(conn)
    rp_map = all_team_rp(conn)
    order = _match_order_map(conn)
    grouped = _team_rows_by_team(conn, match_label)
    off_grouped = _off_rows_by_team(conn)

    rows: list[dict[str, Any]] = []
    for team_row in teams:
        team_key = team_row["team_key"]
        if category != "all" and _category(team_row) != category:
            continue
        team_rows = grouped.get(team_key, [])
        stats = _stats(team_rows, bounds_on)
        rp_value = rp_map.get(team_key)
        derived = _derived(team_rows, bounds_on, rp_value)
        photo = _photo(conn, team_key)
        pick = picks.get(team_key)
        view = TeamView(
            rows=RowSet(on_field=team_rows, off_field=off_grouped.get(team_key, [])),
            bounds=bounds_by_form,
        )
        metrics, metric_n = compute_metrics(
            report,
            view,
            {"team_key": team_key, "photo": photo, "pick": pick, "rp": rp_value},
        )
        rows.append(
            {
                "team_key": team_key,
                "team_name": team_row["team_name"],
                "category": _category(team_row),
                "match_order": order.get(team_key),
                "photo": photo,
                "drivetrain": _drivetrain(conn, team_key),
                **derived,
                "pick": pick,
                # 这三项保留在行里（不是列）：抽屉里要用来解释「记录数」与「得分均值」
                "record_count": stats["record_count"],
                "avg_score": stats["avg_score"],
                "can_shoot_large": stats["can_shoot_large"],
                # v1 报告编辑器：按列配置计算的值（metrics 以列 id 为键；metric_n 为样本数）
                "metrics": metrics,
                "metric_n": metric_n,
            }
        )
    payload: dict[str, Any] = {
        "generated_at": to_local_iso(utc_now()),
        "report_ver": None if preview else report_ver,
        "columns": [str(column.get("label")) for column in column_specs],
        "column_specs": column_specs,
        "rows": _sort_rows(rows, order),
    }
    if preview:
        payload["preview"] = True
        payload["warnings"] = list(warnings or [])
    return payload


@router.get("/report/overview")
def overview(
    request: Request,
    category: str = Query(default="all", description="ally | rival | all（缺省 all）"),
    match_label: str | None = Query(default=None, description="只看某一场的答卷"),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    if category not in ("ally", "rival", "all"):
        raise ApiError(400, "VALIDATION_ERROR", "category 只能是 ally / rival / all", "category")
    ctx = get_ctx(request)
    payload = build_overview_payload(
        conn,
        category=category,
        match_label=match_label,
        store=ctx.config,
        report=ctx.reports.report("overview"),
        report_ver=ctx.reports.report_ver,
    )
    return json_with_etag(request, payload)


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


def _stats(
    rows: list[sqlite3.Row], bounds: dict[str, tuple[float | None, float | None]] | None = None
) -> dict[str, Any]:
    """旧口径统计（保留给简报的 deprecated 字段与总览的 avg_score/record_count）。"""
    scores, dropped_scores = _numbers(rows, SCORE_FIELD, bounds)
    defense, _ = _rating_samples(rows, "defense_rating", bounds)
    large_rate, large_n = _rate(rows, CAN_SHOOT_FIELD)
    return {
        "avg_score": _round(_mean(scores)),
        "avg_score_n": len(scores),
        "can_shoot_large": _round(large_rate, 3),
        "can_shoot_large_sample_n": large_n,
        "avg_defense": _round(_mean(defense)),
        "avg_defense_n": len(defense),
        "record_count": len(rows),
        # 被排除的越界样本数：看板要能解释「为什么 n 比记录数少」
        "excluded_score_n": dropped_scores,
    }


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
    profile_notes: dict[str, Any] = {}
    profile_id = None
    profile_edited_by = None
    profile_updated_at = None
    if profile_row is not None:
        profile = payload_of(profile_row)
        # 契约 §10.5：profile 增 field_notes（取自最新 off_field）。
        # 前端同时读 ``profile.field_notes`` 与冗余的顶层 ``profile_field_notes``，两处都给。
        profile_notes = field_notes_of(profile_row)
        profile["field_notes"] = profile_notes
        profile_id = int(profile_row["id"])
        profile_edited_by = latest_edit_by(conn, profile_id) or profile_row["submitter"]
        profile_updated_at = to_local_iso(profile_row["updated_at"])

    # 管理员裁决（docs/03 §12.6）：只读 data/verdicts.json，不碰数据库。
    # 单队档案的 profile 字段按「off_field + match_label 为空」的裁决覆盖；同一字段有多条裁决时
    # 取 decided_at 最新的一条（newest_by_field 的固定口径）。
    store = get_ctx(request).config
    verdict_items = load_verdicts()
    team_verdicts = verdicts_for_team(verdict_items, key)
    off_newest = newest_by_field(
        verdict_items, team_key=key, form_type="off_field", only_null_match=True
    )
    for field_key, verdict in off_newest.items():
        profile[field_key] = verdict["value"]
    verdict_fields = sorted(off_newest)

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
        notes: dict[str, Any] = {}
        for row in sorted(rows, key=lambda r: (r["created_at"], r["id"])):
            notes.update(field_notes_of(row))
        matches.append(
            {
                "match_label": label,
                "record_count": len(rows),
                "record_id": int(latest["id"]),
                "avg_score": _round(_mean(scores)),
                "paths": paths,
                # 契约 §10.5：每场带 field_notes（无则 {}）
                "field_notes": notes,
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
    rp_row = team_rp(conn, key)
    derived = _derived(all_rows, bounds, float(rp_row["rp"]) if rp_row is not None else None)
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
        "profile_field_notes": profile_notes,
        "profile_id": profile_id,
        "profile_updated_at": profile_updated_at,
        "profile_edited_by": profile_edited_by,
        # 管理员裁决：该队全部裁决记录 + 本次覆盖进 profile 的字段列表。
        "verdicts": _verdicts_public(team_verdicts, store),
        "verdict_fields": verdict_fields,
        "matches": matches,
        "aggregate": {
            "matches_seen": len(matches),
            "avg_score": stats["avg_score"],
            "avg_score_n": stats["avg_score_n"],
            "can_shoot_large_rate": stats["can_shoot_large"],
            "can_shoot_large_sample_n": stats["can_shoot_large_sample_n"],
            "superseded_count": superseded_count,
            **derived,
            "pick": pick_dict(_pick_row(conn, key)),
        },
    }
    return payload


def _pick_row(conn: sqlite3.Connection, team_key: str) -> sqlite3.Row | None:
    return pick_row(conn, team_key)


# ---------------------------------------------------------------------- 战术板
def _tap_list(value: Any) -> list[dict[str, Any]]:
    """契约 §10.6：``*_zone_dots`` / ``defense_points`` 一律出成**数组** ``[{"points":[...]}]``。

    库里历史形状是单个对象 ``{"points":[...]}``（v0.1 题型），读取侧归一化成单元素数组；
    库内容不动（docs/03 §10.11 只读映射，不回写）。空/坏数据 → ``[]``。
    """
    points = extract_points(value)
    return [{"points": points}] if points else []


def _tap_list_of(value: Any) -> list[dict[str, Any]]:
    """把已合并的点集 ``[[x,y],...]`` 包成契约数组形状。"""
    return [{"points": value}] if value else []


def _verdict_label(store: Any, form_type: str, field_key: str) -> str:
    """裁决记录里的字段中文名（forms.json 的 label）；查不到时回落字段 key。"""
    if store is None:
        return field_key
    field_def = store.fields(form_type).get(field_key) or {}
    return str(field_def.get("label") or field_key)


def _verdicts_public(items: Iterable[dict[str, Any]], store: Any) -> list[dict[str, Any]]:
    """裁决记录对外形状：public_verdict 的 8 个字段 + label（供前端直接展示）。"""
    result: list[dict[str, Any]] = []
    for item in items:
        out = public_verdict(item)
        out["label"] = _verdict_label(store, item["form_type"], item["field"])
        result.append(out)
    return result


def _picks_of(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """契约 §10.6：最近 5 场逐场原始几何（不聚合），按 created_at 倒序。"""
    recent = sorted(rows, key=lambda r: (r["created_at"], r["id"]), reverse=True)[:TACTIC_PICKS_LIMIT]
    picks: list[dict[str, Any]] = []
    for row in recent:
        payload = payload_of(row)
        picks.append(
            {
                "response_id": int(row["id"]),
                "match_label": row["match_label"],
                "created_at": to_local_iso(row["created_at"]),
                # docs/03 §10.11：auto_path_id 已从表单删除，历史 payload 里的值只作路线标签读出。
                "auto_path_id": payload.get("auto_path_id"),
                "auto_paths": [{"points": points} for points in extract_path_list(payload.get("auto_paths"))],
                "teleop_paths": [
                    {"points": points} for points in extract_path_list(payload.get("teleop_paths"))
                ],
                # 契约 §10.6 示例是数组；历史对象形状由 _tap_list 归一化。
                "pollen_zone_dots": _tap_list(payload.get("pollen_zone_dots")),
                "nectar_zone_dots": _tap_list(payload.get("nectar_zone_dots")),
                "defense_points": _tap_list(payload.get("defense_points")),
                "collision_effect": payload.get("collision_effect") or [],
                "teleop_cycles": payload.get("teleop_cycles"),
            }
        )
    return picks


def _merge_points(rows: list[sqlite3.Row], fields: Iterable[str], limit: int = TACTIC_TAP_LIMIT) -> list[list[float]]:
    """把若干 tap_dots 字段的点合并成一张图（按点指纹去重）。"""
    merged: list[list[float]] = []
    seen: set[str] = set()
    for row in rows:
        payload = payload_of(row)
        for field_key in fields:
            for point in extract_points(payload.get(field_key)):
                fingerprint = json.dumps(point, sort_keys=True, ensure_ascii=False)
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                if len(merged) < limit:
                    merged.append(point)
    return merged


def _opponent_payload(
    conn: sqlite3.Connection,
    team_key: str,
    bounds: dict[str, tuple[float | None, float | None]] | None = None,
    *,
    is_ally: bool = False,
    store: Any = None,
    report_config: dict[str, Any] | None = None,
    bounds_off: dict[str, tuple[float | None, float | None]] | None = None,
    settings: dict[str, int | None] | None = None,
) -> dict[str, Any]:
    report_config = report_config if report_config is not None else default_tactic_report()
    settings = settings if settings is not None else tactic_settings(report_config)
    conflicts_limit = settings.get("conflicts_limit")
    summaries_limit = settings.get("summaries_limit")
    photos_limit = settings.get("photos_limit")
    photo_limit = -1 if photos_limit is None else int(photos_limit)
    team_row = conn.execute("SELECT * FROM team WHERE team_key = ?", (team_key,)).fetchone()
    rows = _on_field_rows(conn, team_key)
    stats = _stats(rows, bounds)
    rp_row = team_rp(conn, team_key)
    derived = _derived(rows, bounds, float(rp_row["rp"]) if rp_row is not None else None)
    image_items = [attachment_dict(row) for row in team_visible_images(conn, team_key, limit=photo_limit)]

    # 管理员裁决（docs/03 §12.6）：只读 data/verdicts.json，不碰数据库。
    # - on_field 冲突聚合了该队全部场次；同一字段只要存在裁决（多场次取 decided_at 最新）就整条移除。
    # - 热区/防守点用最新 on_field 裁决值覆盖；off_field 档案字段用「场次为空」的最新裁决覆盖。
    verdict_items = load_verdicts()
    team_verdicts = verdicts_for_team(verdict_items, team_key)
    on_newest = newest_by_field(verdict_items, team_key=team_key, form_type="on_field")
    off_newest = newest_by_field(
        verdict_items, team_key=team_key, form_type="off_field", only_null_match=True
    )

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
    # 已裁决字段不再出现在 conflicts（conflicts_total 同步调整）；未裁决的照旧。
    raw_conflicts = [item for item in raw_conflicts if item["field"] not in on_newest]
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
    all_summaries = [
        {"text": text, "count": len(set(submitters))}
        for text, submitters in sorted(
            summary_buckets.items(), key=lambda item: (-len(set(item[1])), item[0])
        )
    ]
    summaries = (
        all_summaries if summaries_limit is None else all_summaries[: int(summaries_limit)]
    )

    # 真矛盾优先占名额：merged 的条目只是「有人看得更全」，不该挤掉打架的字段。
    # 越界值（如 auto_tips 填了 7，字段声明是 0–3）不能进「多人填写不一致」：
    # 均值早已按 bounds 剔除，矛盾块却原样列出，于是同一页出现「标签写 0–3、票数写 7」，
    # 队员会以为表格或字段说明错了。这里先整条丢弃并计数、再截断，交由前端注明余量。
    real = [item for item in raw_conflicts if not item.get("merged")]
    merged_items = [item for item in raw_conflicts if item.get("merged")]
    ordered_conflicts, out_of_range_conflicts = _drop_out_of_range_conflicts(real + merged_items, bounds)
    conflicts_total = len(ordered_conflicts)
    shown_conflicts = (
        ordered_conflicts if conflicts_limit is None else ordered_conflicts[: int(conflicts_limit)]
    )
    conflicts = [
        {
            "field": item["field"],
            "values": item["values"],
            "counts": item["counts"],
            **({"merged": True} if item.get("merged") else {}),
        }
        for item in shown_conflicts
    ]

    # 契约 §10.6：最近 5 场的 flower_owned 比例 + 耐撞症状计数。
    recent = sorted(rows, key=lambda r: (r["created_at"], r["id"]), reverse=True)[:TACTIC_PICKS_LIMIT]
    flower_rate, flower_n = _rate(recent, "flower_owned")
    _collision_values, symptoms = _collision_samples(rows)

    # 契约 §10.6：notes.summary = 最近一场 summary 原文；field_notes = 这些场次并集（同 key 取最新）。
    notes_union: dict[str, Any] = {}
    latest_summary = None
    for row in sorted(rows, key=lambda r: (r["created_at"], r["id"])):
        notes_union.update(field_notes_of(row))
        text = payload_of(row).get(SUMMARY_FIELD)
        if isinstance(text, str) and text.strip():
            latest_summary = text.strip()

    profile_row = conn.execute(
        """
        SELECT * FROM raw_response
        WHERE team_key = ? AND form_type = 'off_field' AND is_superseded = 0
        ORDER BY created_at DESC, id DESC LIMIT 1
        """,
        (team_key,),
    ).fetchone()

    # 已裁决字段覆盖热区/防守点：输出形状与旧 tap_dots 数组一致（[{"points":[...]}]）。
    def _hot_or_merged(field_key: str, point_fields: tuple[str, ...]) -> list[dict[str, Any]]:
        verdict = on_newest.get(field_key)
        if verdict is not None:
            return _tap_list(verdict["value"])
        return _tap_list_of(_merge_points(rows, point_fields))

    # off_field 裁决覆盖档案字段（仍保留旧键与结构）；drivetrain 顶层字段同步覆盖。
    profile_payload = payload_of(profile_row) if profile_row is not None else {}
    for field_key, verdict in off_newest.items():
        profile_payload[field_key] = verdict["value"]
    drivetrain = _drivetrain(conn, team_key)
    verdict_drivetrain = off_newest.get("drivetrain")
    if verdict_drivetrain is not None and isinstance(verdict_drivetrain["value"], str):
        text = verdict_drivetrain["value"].strip()
        if text:
            drivetrain = text

    # 战术块（v1 报告编辑器）：用当前（或草稿）战术配置 + 本队全部 on/off field 记录计算。
    view = TeamView(
        rows=RowSet(on_field=rows, off_field=_off_field_rows(conn, team_key)),
        bounds={"on_field": bounds or {}, "off_field": bounds_off or {}},
        verdicts={field: verdict["value"] for field, verdict in on_newest.items()},
    )
    blocks = compute_blocks(report_config, view, is_ally=is_ally)

    return {
        "team_key": team_key,
        "team_name": team_row["team_name"] if team_row else None,
        "is_ally": is_ally,
        "images": [item["rel_path"] for item in image_items],
        "image_items": image_items,
        # 契约 §10.6 示例里的名字；与 image_items 同值（前端迁移期两边都在读）。
        "photos": image_items,
        # 旧键保留（契约 §10.6 标 deprecated），前端迁移期还要读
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
        "profile": profile_payload,
        # ---- v0.2 新增（契约 §10.6）----
        "picks": _picks_of(rows),
        "flower_rate": _round(flower_rate, 3),
        "flower_n": flower_n,
        "collision_score": derived["collision_score"],
        "collision_symptoms": symptoms,
        # 契约 §10.6：tap_dots 一律数组形状（[{"points":[...]}]），空则 []。
        # 已裁决时用裁决值覆盖（见 _hot_or_merged）。
        "defense_points": _hot_or_merged("defense_points", ("defense_points",)),
        "hot_zones": {
            "pollen": _hot_or_merged("pollen_zone_dots", ("pollen_zone_dots",)),
            "nectar": _hot_or_merged("nectar_zone_dots", ("nectar_zone_dots",)),
        },
        # D-141：自动路线标注发射点还没做，恒空数组（TODO(自动路线标注发射点)）。
        "auto_launch_zones": [],
        "teleop_paths": [{"points": points} for points in extract_path_list_all(rows, "teleop_paths")],
        # D-142：自动路径只给队友；对手恒空（别把对手的自动路线白送出去）。
        "auto_paths": (
            [{"points": points} for points in extract_path_list_all(rows, "auto_paths")] if is_ally else []
        ),
        "notes": {"summary": latest_summary, "field_notes": notes_union},
        "defense_score": derived["defense_score"],
        "speed_score": derived["speed_score"],
        "interference_score": derived["interference_score"],
        "auto_stability": derived["auto_stability"],
        "avg_teleop_cycles": derived["avg_teleop_cycles"],
        "last60_flower_rate": derived["last60_flower_rate"],
        "record_count": stats["record_count"],
        "photo": _photo(conn, team_key),
        "drivetrain": drivetrain,
        # 管理员裁决：该队全部裁决记录（含 label，供战术简报「已裁决」区展示）。
        "verdicts": _verdicts_public(team_verdicts, store),
        "pick": pick_dict(_pick_row(conn, team_key)),
        # v1 报告编辑器：按战术块配置计算的数据（以块 id 为键；旧字段全部保留）
        "blocks": blocks,
    }


def extract_path_list_all(rows: list[sqlite3.Row], field_key: str) -> list[list[list[float]]]:
    """把多份记录里某个路径字段的所有路径摊平（简报要「所有见过的路线」）。"""
    collected: list[list[list[float]]] = []
    seen: set[str] = set()
    for row in rows:
        for points in extract_path_list(payload_of(row).get(field_key)):
            fingerprint = json.dumps(points, sort_keys=True, ensure_ascii=False)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            collected.append(points)
    return collected


def build_tactic_payload(
    conn: sqlite3.Connection,
    *,
    match_label: str | None = None,
    store: Any = None,
    report: dict[str, Any] | None = None,
    bounds: dict[str, dict[str, tuple[float | None, float | None]]] | None = None,
    report_ver: str | None = None,
    preview: bool = False,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """战术简报数据（正式接口与编辑器预览共用；旧字段全保留，新增 block_specs/blocks）。"""
    report = report if report is not None else default_tactic_report()
    bounds_by_form = bounds if bounds is not None else _bounds_by_form(store)
    on_bounds = bounds_by_form.get("on_field", {})
    off_bounds = bounds_by_form.get("off_field", {})
    settings = tactic_settings(report)
    block_specs = visible_blocks(report)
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
        payload: dict[str, Any] = {
            "next_match": None,
            "opponents": [],
            "note": (
                "没有找到我方（" + ", ".join(mine) + "）的下一场比赛；请导入赛程 CSV、检查 app_config.my_team_keys"
                if mine
                else "app_config.my_team_keys 为空，无法判断哪场是我方比赛"
            ),
            "report_ver": None if preview else report_ver,
            "block_specs": block_specs,
        }
        if preview:
            payload["preview"] = True
            payload["warnings"] = list(warnings or [])
        return payload
    relation = match_relation(match_row, mine)
    # FTC 2v2：同色是同盟，异色才是对手。opponents 只放真对手（D-027 修正）。
    opponent_keys = [key for key, rel in relation.items() if rel == "opponent"]
    ally_keys = [key for key, rel in relation.items() if rel == "ally"]
    schedule = match_dict(match_row)
    payload = {
        "next_match": {
            **schedule,
            "opponents": opponent_keys,
            "allies": ally_keys,
            "relation": relation,
        },
        "opponents": [
            _opponent_payload(
                conn,
                key,
                on_bounds,
                store=store,
                report_config=report,
                bounds_off=off_bounds,
                settings=settings,
            )
            for key in opponent_keys
        ],
        "allies": [
            _opponent_payload(
                conn,
                key,
                on_bounds,
                is_ally=True,
                store=store,
                report_config=report,
                bounds_off=off_bounds,
                settings=settings,
            )
            for key in ally_keys
        ],
        "report_ver": None if preview else report_ver,
        "block_specs": block_specs,
    }
    if preview:
        payload["preview"] = True
        payload["warnings"] = list(warnings or [])
    return payload


@router.get("/report/tactic")
def tactic_report(
    request: Request,
    match_label: str | None = None,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    ctx = get_ctx(request)
    return build_tactic_payload(
        conn,
        match_label=match_label,
        store=ctx.config,
        report=ctx.reports.report("tactic"),
        report_ver=ctx.reports.report_ver,
    )


# ---------------------------------------------------------------------- 建议选盟
PICK_STATUSES = ("candidate", "picked", "excluded")
PICK_NOTE_MAX_LENGTH = 500


@router.put("/report/pick/{team_key}")
def update_pick(
    team_key: str,
    body: PickUpdate,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """契约 §10.7：人工「建议选盟」标记。幂等 upsert；三键全空 = 清除该行。"""
    row = conn.execute("SELECT team_key FROM team WHERE team_key = ?", (team_key,)).fetchone()
    if row is None:
        raise ApiError(404, "team_not_found", f"队号 {team_key} 不在队伍库里", "team_key")
    key = row["team_key"]

    status = body.status
    if status is not None:
        status = status.strip() or None
    if status is not None and status not in PICK_STATUSES:
        raise ApiError(
            400,
            "invalid_status",
            f"status 只能是 {' / '.join(PICK_STATUSES)} 或 null（收到 {body.status!r}）",
            "status",
        )
    stars = body.stars
    if stars is not None and (isinstance(stars, bool) or not isinstance(stars, int) or not 1 <= stars <= 5):
        raise ApiError(400, "invalid_stars", f"stars 只能是 1–5 的整数或 null（收到 {body.stars!r}）", "stars")
    note = body.note
    if note is not None:
        note = note.strip() or None
    if note is not None and len(note) > PICK_NOTE_MAX_LENGTH:
        raise ApiError(
            400,
            "note_too_long",
            f"note 最多 {PICK_NOTE_MAX_LENGTH} 字（收到 {len(note)} 字）",
            "note",
        )
    updated_by = (body.updated_by or "").strip() or None

    with transaction(conn):
        if status is None and stars is None and note is None:
            conn.execute("DELETE FROM team_pick WHERE team_key = ?", (key,))
            return {"team_key": key, "pick": None}
        conn.execute(
            """
            INSERT INTO team_pick (team_key, status, stars, note, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            ON CONFLICT(team_key) DO UPDATE SET
                status = excluded.status,
                stars = excluded.stars,
                note = excluded.note,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (key, status, stars, note, updated_by),
        )
    return {"team_key": key, "pick": pick_dict(_pick_row(conn, key))}
