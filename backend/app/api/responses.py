"""答卷接口（契约 §4）：提交、查询、PATCH 改答案、refill。

三条最容易写错的规则（D-074 / D-084 / D-009）：

1. ``off_field`` 走「档案语义」：同一队伍只有一份有效档案，再次提交是**编辑同一行**，
   改动逐字段写 edit_log；``on_field`` / ``direct`` 走「流水语义」：每次新行，
   同（队伍, 表单, 场次, 提交者）的旧行置 ``is_superseded=1``。
2. PATCH 是**浅合并**：显式 ``null`` 删除该 key；不改 ``is_superseded``。
3. 未观察 = key 不存在 / null，**绝不写 0 / "" / false**。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from ..core.config_store import FORM_TYPES, SUBMIT_FORM_TYPES
from ..core.errors import ApiError
from ..core.logging_setup import log_event
from ..core.timeutil import to_local_iso, utc_now
from ..core.validation import shallow_merge, validate_field_notes, validate_payload
from ..db.connection import transaction
from ..db.repo import (
    edit_counts,
    field_conflicts,
    field_notes_of,
    latest_edit_by,
    payload_of,
    supersede_responses,
)
from ..db.rows import response_dict
from .deps import check_team_key_format, current_member, get_ctx, get_db, page_bounds, require_team
from .schemas import RefillRequest, ResponseCreate, ResponsePatch

router = APIRouter(prefix="/api", tags=["responses"])

READ_MODES = {"current_profile", "latest_per_submitter", "all_records"}

# 契约 §10.2 / D-129：自动 + 手动 HIVE TIP 合计上限，超出只标黄不拒绝。
TIPS_SUM_LIMIT = 20


# ---------------------------------------------------------------------- 公共小工具
def _json_or_none(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _merge_flag_reason(old_reason: str | None, new_flags: list[str]) -> str | None:
    parts: list[str] = []
    if old_reason:
        parts.append(old_reason)
    for flag in new_flags:
        if flag not in parts:
            parts.append(flag)
    return "; ".join(parts) if parts else None


def _record_edits(
    conn: sqlite3.Connection,
    response_id: int,
    edited_by: str,
    edited_at: str,
    old: dict[str, Any],
    merged: dict[str, Any],
    changed: list[str],
    *,
    prefix: str = "",
) -> None:
    for key in changed:
        conn.execute(
            """
            INSERT INTO edit_log (response_id, edited_by, edited_at, field_key, old_value, new_value)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                response_id,
                edited_by,
                edited_at,
                f"{prefix}{key}",
                _json_or_none(old.get(key)),
                _json_or_none(merged.get(key)),
            ),
        )


def _merge_field_notes(
    conn: sqlite3.Connection,
    response_id: int,
    edited_by: str,
    edited_at: str,
    old_notes: dict[str, Any],
    incoming: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """契约 §10.3：field_notes 整对象浅合并；edit_log 记 ``field_notes.<key>``。"""
    if not incoming:
        return old_notes, []
    merged, changed = shallow_merge(old_notes, incoming)
    _record_edits(conn, response_id, edited_by, edited_at, old_notes, merged, changed, prefix="field_notes.")
    return merged, changed


def _tips_flag(clean: dict[str, Any]) -> list[str]:
    """契约 §10.2 / D-129：自动 + 手动 HIVE TIP 合计 >20 只标黄，不拦提交。"""
    auto = clean.get("auto_tips")
    teleop = clean.get("teleop_tips")
    if isinstance(auto, (int, float)) and isinstance(teleop, (int, float)):
        if auto + teleop > TIPS_SUM_LIMIT:
            return ["tips_sum_over_20"]
    return []


def get_response_or_404(conn: sqlite3.Connection, response_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM raw_response WHERE id = ?", (response_id,)).fetchone()
    if row is None:
        raise ApiError(404, "RESPONSE_NOT_FOUND", f"答卷 {response_id} 不存在", "id")
    return row


def _json_value(raw: Any) -> Any:
    """edit_log 里 old_value / new_value 是 JSON 文本，返回前解成 JSON 值（t18）。"""
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return raw


def _attach_edit_counts(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
    """GET /responses 的每条 item 附 ``edit_count``（t18）：一条聚合查询，不逐行查。"""
    if not items:
        return
    counts = edit_counts(conn, [int(item["id"]) for item in items])
    for item in items:
        item["edit_count"] = int(counts.get(int(item["id"]), 0))


def _log_payload(event: str, **fields: Any) -> None:
    """E-30 用户裁决：payload 正文要进日志（现场回捞靠它）。"""
    log_event(event, **fields)


def _client_meta(request: Request) -> tuple[str | None, str | None]:
    ip = request.client.host if request.client else None
    return ip, request.headers.get("user-agent")


TACTICS_MATCH_LABEL = "战术组"


def _require_known_match_label(conn: sqlite3.Connection, match_label: str) -> None:
    """场上观察的场次名必须对得上赛程（D-112）。

    赛程表为空时放行任意值：赛程 CSV 还没导入时场上仍要能随手记（降级路径）。
    「战术组」是队内演练用的虚拟场次，不在赛程里也允许。
    """
    labels = {
        str(row["match_label"])
        for row in conn.execute("SELECT DISTINCT match_label FROM event_match").fetchall()
        if row["match_label"]
    }
    if not labels or match_label in labels or match_label == TACTICS_MATCH_LABEL:
        return
    raise ApiError(
        400,
        "VALIDATION_ERROR",
        f"赛程表里没有场次「{match_label}」：请从下拉框选已有场次；队内演练请选「{TACTICS_MATCH_LABEL}」",
        "match_label",
    )


def _match_lineup(conn: sqlite3.Connection, match_label: str) -> list[tuple[str, str]]:
    """这场赛的四支队：[(位置, 队号)]，空位不返回；场次不认识返回 []。"""
    row = conn.execute(
        "SELECT red_1, red_2, blue_1, blue_2 FROM event_match WHERE match_label = ?",
        (match_label,),
    ).fetchone()
    if row is None:
        return []
    return [
        (slot, value)
        for slot, value in (
            ("红1", row["red_1"]),
            ("红2", row["red_2"]),
            ("蓝1", row["blue_1"]),
            ("蓝2", row["blue_2"]),
        )
        if value
    ]


def _require_match_participant(conn: sqlite3.Connection, match_label: str, team_key: str) -> None:
    """队号必须真在这场里（D-145）：一场固定四支队，防止「幽灵比赛」。

    赛程里查得到这一场、且至少填了一个位置时，队号必须是四个位置之一；
    否则这条记录会挂在队号根本没打过的场次上，报告和战术简报都会跟着错。
    两种数据不完整的情况放行（宁可少拦，不能在场上把人卡死）：
    - 赛程还没导入：`_require_known_match_label` 已经放行任意场次；
    - 这一场四个位置全空：导入时队伍库还没同步，没法判断。
    「战术组」是队内演练的虚拟场次，不参与配对校验。
    """
    if match_label == TACTICS_MATCH_LABEL:
        return
    lineup = _match_lineup(conn, match_label)
    if not lineup:
        return
    if any(value == team_key for _, value in lineup):
        return
    detail = " / ".join(f"{slot} {value}" for slot, value in lineup)
    raise ApiError(
        400,
        "VALIDATION_ERROR",
        f"场次「{match_label}」里没有队号 {team_key}：这场参赛的是 {detail}。"
        "请核对队号与场次；队内演练请选「战术组」",
        "team_key",
    )


# ---------------------------------------------------------------------- POST /responses
@router.post("/responses", status_code=201)
def create_response(
    body: ResponseCreate,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    ctx = get_ctx(request)
    form_type = (body.form_type or "").strip()
    # 契约 §10.1 / D-124：v0.2 起只接受 on_field / off_field；direct 已下线，
    # 提交它返回 400 unknown_form_type（历史 direct 行仍可读）。
    if form_type not in SUBMIT_FORM_TYPES:
        raise ApiError(
            400,
            "unknown_form_type",
            f"form_type 只能是 {' / '.join(SUBMIT_FORM_TYPES)}（收到 {form_type!r}）；"
            "direct 测试表单已在 v0.2 下线，历史记录仍可在报告里查看",
            "form_type",
        )
    team_key = require_team(conn, body.team_key)["team_key"]
    # D-154：队员码登录后提交人由服务端写死，前端传什么名字都不算数
    member = current_member(request)
    submitter = member["name"] if member else (body.submitter or "").strip()
    if not submitter:
        raise ApiError(400, "VALIDATION_ERROR", "submitter（提交人）不能为空", "submitter")
    match_label = (body.match_label or "").strip() or None
    if form_type == "on_field" and not match_label:
        raise ApiError(400, "VALIDATION_ERROR", "现场记录必须先选场次（match_label）", "match_label")
    if form_type == "on_field" and match_label is not None:
        _require_known_match_label(conn, match_label)
        _require_match_participant(conn, match_label, team_key)

    clean, flags = validate_payload(ctx.config, form_type, body.payload)
    if form_type == "on_field" and not clean:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "现场记录不能提交空 payload：至少勾选/填写一个字段（未观察的字段请不要出现在 payload 里）",
            "payload",
        )
    notes = validate_field_notes(ctx.config, form_type, body.field_notes)
    notes = {key: value for key, value in notes.items() if value is not None}
    flags = flags + _tips_flag(clean)

    pending_media = 1 if (body.expect_images or body.pending_media) else 0
    client_ip, user_agent = _client_meta(request)
    now = utc_now()

    with transaction(conn):
        if form_type == "off_field":
            existing = conn.execute(
                """
                SELECT * FROM raw_response
                WHERE team_key = ? AND form_type = 'off_field' AND is_superseded = 0
                ORDER BY created_at DESC, id DESC LIMIT 1
                """,
                (team_key,),
            ).fetchone()
            if existing is not None:
                old = payload_of(existing)
                merged, changed = shallow_merge(old, clean)
                _record_edits(conn, existing["id"], submitter, now, old, merged, changed)
                old_notes = field_notes_of(existing)
                merged_notes, notes_changed = _merge_field_notes(
                    conn, existing["id"], submitter, now, old_notes, notes
                )
                reason = _merge_flag_reason(existing["flag_reason"], flags)
                conn.execute(
                    """
                    UPDATE raw_response
                    SET payload = ?, field_notes = ?, flag_reason = ?, flagged = ?, pending_media = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        json.dumps(merged, ensure_ascii=False, sort_keys=True),
                        _json_or_none(merged_notes or None),
                        reason,
                        1 if reason else 0,
                        max(int(existing["pending_media"]), pending_media),
                        now,
                        existing["id"],
                    ),
                )
                _log_payload(
                    "response_edit_profile",
                    id=existing["id"],
                    form_type=form_type,
                    team_key=team_key,
                    submitter=submitter,
                    changed=changed,
                    payload=merged,
                )
                return {
                    "id": existing["id"],
                    "mode": "edit",
                    "created_at": to_local_iso(existing["created_at"]),
                    "updated_at": to_local_iso(now),
                    "saved": True,
                    "pending_media": bool(max(int(existing["pending_media"]), pending_media)),
                    "superseded_ids": [],
                    "updated_fields": changed,
                    "flagged": bool(reason),
                    "flag_reason": reason,
                    "updated_field_notes": notes_changed,
                }

        cursor = conn.execute(
            """
            INSERT INTO raw_response
                (form_type, team_key, match_label, submitter, payload, field_notes, pending_media,
                 flagged, flag_reason, client_ip, user_agent, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                form_type,
                team_key,
                match_label,
                submitter,
                json.dumps(clean, ensure_ascii=False, sort_keys=True),
                _json_or_none(notes or None),
                pending_media,
                1 if flags else 0,
                _merge_flag_reason(None, flags),
                client_ip,
                user_agent,
                now,
                now,
            ),
        )
        new_id = int(cursor.lastrowid)
        superseded: list[int] = []
        if form_type == "on_field":
            superseded = supersede_responses(
                conn,
                team_key=team_key,
                form_type=form_type,
                match_label=match_label,
                submitter=submitter,
                keep_id=new_id,
            )

    reason = _merge_flag_reason(None, flags)
    _log_payload(
        "response_create",
        id=new_id,
        form_type=form_type,
        team_key=team_key,
        match_label=match_label,
        submitter=submitter,
        flagged=bool(flags),
        flag_reason=reason,
        superseded_ids=superseded,
        payload=clean,
    )
    return {
        "id": new_id,
        "mode": "new",
        "created_at": to_local_iso(now),
        "updated_at": to_local_iso(now),
        "saved": True,
        "pending_media": bool(pending_media),
        "superseded_ids": superseded,
        "updated_fields": sorted(clean),
        "flagged": bool(flags),
        "flag_reason": reason,
        "updated_field_notes": sorted(notes),
    }


# ---------------------------------------------------------------------- GET /responses
def _filters(
    team_key: str | None,
    form_type: str | None,
    match_label: str | None,
    submitter: str | None = None,
    flagged: bool | None = None,
    superseded: bool | None = None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if team_key:
        clauses.append("team_key = ?")
        params.append(check_team_key_format(team_key))
    if form_type:
        if form_type not in FORM_TYPES:
            raise ApiError(400, "FORM_TYPE_INVALID", f"未知表单类型：{form_type}", "form_type")
        clauses.append("form_type = ?")
        params.append(form_type)
    if match_label:
        clauses.append("match_label = ?")
        params.append(match_label)
    if submitter:
        clauses.append("submitter = ?")
        params.append(submitter)
    # flagged / superseded 是「筛出异常记录」的入口：赛场上想复核存疑数据时用。
    # 用布尔而不是字符串，避免 ?flagged=0 这种"看起来筛了其实没筛"的歧义。
    if flagged is not None:
        clauses.append("flagged = ?")
        params.append(1 if flagged else 0)
    if superseded is not None:
        clauses.append("is_superseded = ?")
        params.append(1 if superseded else 0)
    return clauses, params


@router.get("/responses")
def list_responses(
    mode: str = Query(..., description="current_profile | latest_per_submitter | all_records"),
    team_key: str | None = Query(default=None),
    form_type: str | None = Query(default=None),
    match_label: str | None = Query(default=None),
    submitter: str | None = Query(default=None, description="只看某个人填的"),
    flagged: bool | None = Query(default=None, description="只看被标记的存疑记录"),
    superseded: bool | None = Query(default=None, description="只看已作废的记录"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    if mode not in READ_MODES:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"mode 只能是 {' / '.join(sorted(READ_MODES))}（收到 {mode!r}）；契约要求显式指定读法，避免把流水当档案",
            "mode",
        )
    limit, offset = page_bounds(limit, offset)
    clauses, params = _filters(team_key, form_type, match_label, submitter, flagged, superseded)

    if mode == "current_profile":
        if form_type and form_type != "off_field":
            return {"mode": mode, "total": 0, "items": [], "record_count": 0}
        # current_profile 的定义就是「每队最新的非作废档案」，
        # 所以 superseded=true 在这个读法下是自相矛盾的：给空集，而不是悄悄忽略。
        if superseded is True:
            return {"mode": mode, "total": 0, "items": [], "record_count": 0}
        extra = ["r.form_type = 'off_field'", "r.is_superseded = 0"]
        where = " AND ".join(["1=1", *extra, *(c.replace("team_key", "r.team_key") for c in clauses)])
        rows = conn.execute(
            f"""
            SELECT r.* FROM raw_response r
            WHERE {where}
              AND r.id = (
                SELECT x.id FROM raw_response x
                WHERE x.team_key = r.team_key AND x.form_type = 'off_field' AND x.is_superseded = 0
                ORDER BY x.created_at DESC, x.id DESC LIMIT 1
              )
            ORDER BY r.team_key
            """,
            params,
        ).fetchall()
        total = len(rows)
        page = rows[offset : offset + limit]
        items = []
        for row in page:
            item = response_dict(row)
            item["edited_by"] = latest_edit_by(conn, int(row["id"]))
            items.append(item)
        _attach_edit_counts(conn, items)
        return {"mode": mode, "total": total, "items": items, "record_count": total}

    if mode == "latest_per_submitter":
        # 同上：这个读法本身就排除作废行，superseded=true 只会得到空集。
        if superseded is True:
            return {"mode": mode, "total": 0, "items": [], "record_count": 0}
        extra = ["is_superseded = 0"]
        where = " AND ".join(["1=1", *extra, *clauses]) if (extra or clauses) else "1=1"
        rows = conn.execute(
            f"SELECT * FROM raw_response WHERE {where} ORDER BY created_at DESC, id DESC", params
        ).fetchall()
        seen: set[tuple[Any, ...]] = set()
        deduped: list[sqlite3.Row] = []
        for row in rows:
            key = (row["team_key"], row["form_type"], row["match_label"], row["submitter"])
            if key in seen:
                continue
            seen.add(key)
            deduped.append(row)
        total = len(deduped)
        items = []
        for row in deduped[offset : offset + limit]:
            item = response_dict(row)
            item["edited_by"] = latest_edit_by(conn, int(row["id"]))
            items.append(item)
        _attach_edit_counts(conn, items)
        return {"mode": mode, "total": total, "items": items, "record_count": total}

    # all_records：全部流水（含已作废），附带冲突信息
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total = int(conn.execute(f"SELECT count(*) FROM raw_response{where}", params).fetchone()[0])
    rows = conn.execute(
        f"SELECT * FROM raw_response{where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    # 冲突按（队伍, 表单, 场次）分组、只看非作废行
    group_filters: list[str] = ["is_superseded = 0"]
    group_params: list[Any] = []
    if team_key:
        group_filters.append("team_key = ?")
        group_params.append(check_team_key_format(team_key))
    if form_type:
        group_filters.append("form_type = ?")
        group_params.append(form_type)
    if match_label:
        group_filters.append("match_label = ?")
        group_params.append(match_label)
    live_rows = conn.execute(
        f"SELECT * FROM raw_response WHERE {' AND '.join(group_filters)}", group_params
    ).fetchall()
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in live_rows:
        key = (row["team_key"], row["form_type"], row["match_label"])
        groups.setdefault(key, []).append(
            {"payload": payload_of(row), "submitter": row["submitter"]}
        )
    conflicts_by_group = {key: field_conflicts(rows_) for key, rows_ in groups.items()}

    items = []
    for row in rows:
        item = response_dict(row)
        item["edited_by"] = latest_edit_by(conn, int(row["id"]))
        item["record_count"] = total
        item["field_conflicts"] = conflicts_by_group.get(
            (row["team_key"], row["form_type"], row["match_label"]), []
        )
        items.append(item)
    _attach_edit_counts(conn, items)
    all_conflicts = field_conflicts(
        [{"payload": payload_of(row), "submitter": row["submitter"]} for row in live_rows]
    )
    return {
        "mode": mode,
        "total": total,
        "items": items,
        "record_count": total,
        "field_conflicts": all_conflicts,
    }


# ---------------------------------------------------------------------- PATCH /responses/{id}
@router.patch("/responses/{response_id}")
def patch_response(
    response_id: int,
    body: ResponsePatch,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    ctx = get_ctx(request)
    row = get_response_or_404(conn, response_id)  # 存在性检查 + 拿 form_type 做校验
    form_type = row["form_type"]
    clean, flags = validate_payload(ctx.config, form_type, body.payload, partial=True)
    incoming_notes = validate_field_notes(ctx.config, form_type, body.field_notes, partial=True)
    if not clean and not incoming_notes:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "payload 里没有任何字段（PATCH 至少给一个 key，null 表示删除该字段）",
            "payload",
        )
    member = current_member(request)
    edited_by = member["name"] if member else ((body.edited_by or "").strip() or row["submitter"])
    now = utc_now()

    with transaction(conn):
        # t11：合并基准必须是拿到写锁后重读的 payload。事务外读的旧快照会让并发 PATCH
        # 互相覆盖（甲改 A、乙改 B，乙用旧快照回写只剩 B），edit_log 还会记假账。
        current = get_response_or_404(conn, response_id)
        old = payload_of(current)
        merged, changed = shallow_merge(old, clean)
        old_notes = field_notes_of(current)
        merged_notes, notes_changed = _merge_field_notes(
            conn, response_id, edited_by, now, old_notes, incoming_notes
        )
        reason = _merge_flag_reason(current["flag_reason"], flags + _tips_flag(merged))
        _record_edits(conn, response_id, edited_by, now, old, merged, changed)
        conn.execute(
            """
            UPDATE raw_response
            SET payload = ?, field_notes = ?, flag_reason = ?, flagged = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(merged, ensure_ascii=False, sort_keys=True),
                _json_or_none(merged_notes or None),
                reason,
                1 if reason else 0,
                now,
                response_id,
            ),
        )

    _log_payload(
        "response_patch",
        id=response_id,
        form_type=form_type,
        team_key=current["team_key"],
        edited_by=edited_by,
        updated=changed,
        payload=merged,
    )
    return {
        "id": response_id,
        "updated": changed,
        "edited_at": to_local_iso(now),
        "changed_fields": sorted(changed),
        "updated_field_notes": notes_changed,
        "flagged": bool(reason),
        "flag_reason": reason,
    }


# ---------------------------------------------------------------------- refill
@router.post("/responses/{response_id}/refill", status_code=201)
def refill_response(
    response_id: int,
    request: Request,
    body: RefillRequest | None = None,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """D-069 / D-074：按 form_type 分流。

    - ``off_field`` → ``mode=edit``：改的是同一份档案（同一行 id）。
    - ``on_field`` → ``mode=new``：新开一条流水，同提交者旧行作废。
    - 历史 ``direct`` 行（v0.2 已下线）仍按流水语义 refill，保证老数据能救。
    """
    ctx = get_ctx(request)
    row = get_response_or_404(conn, response_id)  # 存在性检查 + 拿 form_type 分流
    form_type = row["form_type"]
    override = (body.payload if body else None) or {}
    now = utc_now()
    member = current_member(request)

    if form_type == "off_field":
        with transaction(conn):
            # t11：锁内重读，合并基准必须是拿到写锁后的最新 payload（与 PATCH 同因）
            current = get_response_or_404(conn, response_id)
            submitter = member["name"] if member else (
                ((body.submitter if body else None) or current["submitter"]).strip() or current["submitter"]
            )
            old = payload_of(current)
            old_notes = field_notes_of(current)
            flags: list[str] = []
            merged = old
            changed: list[str] = []
            notes_changed: list[str] = []
            if override:
                clean, flags = validate_payload(ctx.config, form_type, override, partial=True)
                merged, changed = shallow_merge(old, clean)
            incoming_notes = validate_field_notes(
                ctx.config, form_type, (body.field_notes if body else None), partial=True
            )
            merged_notes, notes_changed = _merge_field_notes(
                conn, response_id, submitter, now, old_notes, incoming_notes
            )
            _record_edits(conn, response_id, submitter, now, old, merged, changed)
            conn.execute(
                "UPDATE raw_response SET payload = ?, field_notes = ?, updated_at = ? WHERE id = ?",
                (
                    json.dumps(merged, ensure_ascii=False, sort_keys=True),
                    _json_or_none(merged_notes or None),
                    now,
                    response_id,
                ),
            )

        _log_payload(
            "response_refill_edit",
            id=response_id,
            form_type=form_type,
            team_key=current["team_key"],
            submitter=submitter,
            changed=changed,
        )
        return {
            "id": response_id,
            "mode": "edit",
            "form_type": form_type,
            "payload": merged,
            "field_notes": merged_notes,
            "updated": changed,
            "updated_field_notes": notes_changed,
            "updated_at": to_local_iso(now),
        }

    with transaction(conn):
        # t11：新流水同样在锁内重读来源行，避免拿到旧 payload / 旧场次快照
        current = get_response_or_404(conn, response_id)
        submitter = member["name"] if member else (
            ((body.submitter if body else None) or current["submitter"]).strip() or current["submitter"]
        )
        old = payload_of(current)
        old_notes = field_notes_of(current)
        flags = []
        merged = old
        if override:
            clean, flags = validate_payload(ctx.config, form_type, override, partial=True)
            merged, _changed = shallow_merge(old, clean)
        incoming_notes = validate_field_notes(
            ctx.config, form_type, (body.field_notes if body else None), partial=True
        )
        merged_notes, _notes_changed = shallow_merge(old_notes, incoming_notes)
        cursor = conn.execute(
            """
            INSERT INTO raw_response
                (form_type, team_key, match_label, submitter, payload, field_notes, pending_media,
                 flagged, flag_reason, client_ip, user_agent, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
            """,
            (
                form_type,
                current["team_key"],
                current["match_label"],
                submitter,
                json.dumps(merged, ensure_ascii=False, sort_keys=True),
                _json_or_none(merged_notes or None),
                1 if flags else 0,
                _merge_flag_reason(None, flags),
                None,
                None,
                now,
                now,
            ),
        )
        new_id = int(cursor.lastrowid)
        superseded = supersede_responses(
            conn,
            team_key=current["team_key"],
            form_type=form_type,
            match_label=current["match_label"],
            submitter=submitter,
            keep_id=new_id,
        )
    _log_payload(
        "response_refill_new",
        id=new_id,
        from_id=response_id,
        form_type=form_type,
        team_key=current["team_key"],
        match_label=current["match_label"],
        submitter=submitter,
        superseded_ids=superseded,
        payload=merged,
    )
    return {
        "id": new_id,
        "mode": "new",
        "from_id": response_id,
        "form_type": form_type,
        "superseded_ids": superseded,
        "created_at": to_local_iso(now),
    }


# ---------------------------------------------------------------------- GET /responses/{id}/edits
@router.get("/responses/{response_id}/edits")
def list_response_edits(
    response_id: int,
    limit: int = Query(default=200, description="最多返回多少条（默认 200）；超过 1000 按 1000 截断"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """D-047 的只读留痕：谁在什么时候把哪个字段从什么改成了什么。

    ``old_value`` / ``new_value`` 在库里是 JSON 文本，这里**解成 JSON 值**返回
    （null / 字符串 / 数组 / 对象原样）；新的在前（``edited_at DESC, id DESC``）。
    ``limit`` 越界不报错：< 1 当 1，> 1000 当 1000。
    """
    get_response_or_404(conn, response_id)  # 不存在 → 404 RESPONSE_NOT_FOUND
    capped = 1 if limit < 1 else min(limit, 1000)
    rows = conn.execute(
        """
        SELECT field_key, old_value, new_value, edited_by, edited_at
        FROM edit_log
        WHERE response_id = ?
        ORDER BY edited_at DESC, id DESC
        LIMIT ?
        """,
        (response_id, capped),
    ).fetchall()
    items = [
        {
            "field_key": row["field_key"],
            "old_value": _json_value(row["old_value"]),
            "new_value": _json_value(row["new_value"]),
            "edited_by": row["edited_by"],
            "edited_at": to_local_iso(row["edited_at"]),
        }
        for row in rows
    ]
    return {"response_id": response_id, "items": items, "count": len(items)}
