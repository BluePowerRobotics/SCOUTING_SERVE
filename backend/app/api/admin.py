"""管理端点（契约 §7）：重载配置、备份数据库、导入官方 RP、队员管理、填写日志。

**整个 router 仅管理员可用**（2026-12-15 用户裁决）：``require_admin`` 要求令牌身份
``member.key == "admin"``（沿用 ``data/identities.json`` 里的 admin 登录码）；
公共口令与普通队员码一律 403 ``FORBIDDEN``。

这几个接口是「现场救火」用的：

- ``POST /api/admin/reload-config``：改完 forms.json / members.json 不用重启；
  校验不过就 400，**旧配置继续生效**（不能因为手滑改坏 JSON 让全队填不了表）。
- ``POST /api/admin/backup``：VACUUM INTO 快照 + uploads.tar，比赛开始前点一下。
- ``POST /api/admin/import-rp``：上传官方场均 RP（FTCScout 排行榜导出 CSV），
  覆盖式写入 ``team_rp``；报告里的「RP贡献」列立刻有值（D-164）。
- ``GET/POST /api/admin/members``、``PATCH /api/admin/members/{key}``：队员名单与
  登录码（手输改码；**只加不删**；管理员 admin 码不能在这里改）。名单落
  ``data/members.json``、码落 ``data/identities.json``，**不动数据库**。
- ``GET /api/admin/submissions``：队员表单填写日志（只读分页 + 精确筛选）。
- ``GET /api/admin/conflicts``：冲突枚举（按队伍 / 按场次两种视角，含热区字段）。
- ``PUT/DELETE /api/admin/verdicts``：写入/改判/撤销冲突裁决；裁决独立存
  ``data/verdicts.json``（``paths.verdicts_path()``），**不写数据库、不改 raw_response**
  （2026-12-15 用户裁决：保留过去冲突数据用于测试）。
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from fastapi import APIRouter, Body, Depends, File, Form, Query, UploadFile

from ..core import auth as auth_mod
from ..core import identities as identities_mod
from ..core.backup import perform_backup
from ..core.config_store import FORM_TYPES, ConfigError
from ..core.conflicts import collect_conflict_groups, is_empty_value
from ..core.csvio import parse_rp_csv
from ..core.errors import ApiError
from ..core.logging_setup import log_event
from ..core.timeoffset import (
    MAX_OFFSET_SECONDS,
    get_offset_seconds,
    logical_iso_now,
    real_iso_now,
    set_offset_seconds,
)
from ..core.timeutil import local_iso_now, to_local_iso
from ..core.validation import validate_payload
from ..core.verdicts import (
    canonical_match_label,
    load_verdicts,
    public_verdict,
    remove_verdict,
    set_verdict,
)
from ..db.connection import transaction
from ..db.repo import field_notes_of, payload_of
from ..db.schema import SCHEMA_VER
from ..paths import local_members_path
from .deps import (
    check_team_key_format,
    get_ctx,
    get_db,
    page_bounds,
    require_admin,
    require_team,
)
from .schemas import MemberCreate, MemberUpdate, VerdictSet

router = APIRouter(
    prefix="/api/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)

ADMIN_KEY = "admin"
ADMIN_NAME = "管理员"


@router.post("/reload-config")
def reload_config(
    conn: sqlite3.Connection = Depends(get_db),
    ctx: Any = Depends(get_ctx),
) -> dict[str, Any]:
    try:
        store = ctx.config.reload()
    except ConfigError as exc:
        log_event("config_reload_failed", errors=exc.errors)
        raise ApiError(
            400,
            "CONFIG_INVALID",
            "配置校验失败，已保留上一次可用配置（逐条修好再试）",
            extra={"errors": exc.errors},
        )
    # 配置版本落库，/api/health 与备份清单读它
    conn.execute(
        "UPDATE app_config SET config_ver = ?, schema_ver = ? WHERE id = 1",
        (store.config_ver, SCHEMA_VER),
    )
    form_types = list(store.forms.keys())
    result = {
        "ok": True,
        "reloaded_at": local_iso_now(),
        "schema_ver": SCHEMA_VER,
        "config_ver": store.config_ver,
        "forms_count": len(form_types),
        "form_types": form_types,
        "members_count": len(store.members),
    }
    log_event("config_reloaded", **{k: v for k, v in result.items() if k != "ok"})
    return result


@router.post("/backup")
def backup(
    conn: sqlite3.Connection = Depends(get_db),
    ctx: Any = Depends(get_ctx),
) -> dict[str, Any]:
    cfg = conn.execute("SELECT * FROM app_config WHERE id = 1").fetchone()
    config_ver = cfg["config_ver"] if cfg else ctx.config.config_ver
    manifest = perform_backup(
        db_file=ctx.db_file,
        uploads_dir=ctx.uploads,
        backups_dir=ctx.backups,
        schema_ver=SCHEMA_VER,
        config_ver=config_ver,
    )
    manifest = {"ok": True, **manifest}
    log_event("backup_done", backup_dir=manifest.get("backup_dir"), verified=manifest.get("verified"))
    return manifest


def _time_offset_payload() -> dict[str, Any]:
    return {
        "offset_seconds": get_offset_seconds(),
        "time": logical_iso_now(),
        "real_time": real_iso_now(),
        "max_offset_seconds": MAX_OFFSET_SECONDS,
    }


@router.get("/time-offset")
def get_time_offset() -> dict[str, Any]:
    """P5 逻辑时间偏移（演练用）：当前偏移与逻辑/真实时间。

    偏移只存在进程内存，重启归零；不是「校准电脑时钟」，真实时钟不对请用 Windows 对时。
    """
    return _time_offset_payload()


@router.put("/time-offset")
def set_time_offset(
    body: dict[str, Any] = Body(..., description='{"offset_seconds": 7200}'),
) -> dict[str, Any]:
    """设置逻辑时间偏移；``offset_seconds=0`` 即清零。

    范围 ±7 天。正数把系统时间往后拨（「以为现在是两小时后」），负数往前拨。
    """
    unknown = [key for key in body if key != "offset_seconds"]
    if unknown:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"不支持的字段：{', '.join(unknown)}；本接口只支持 offset_seconds",
            unknown[0],
        )
    if "offset_seconds" not in body:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            '请求体缺少 offset_seconds（例如 {"offset_seconds": 7200}；0 = 清零）',
            "offset_seconds",
        )
    raw = body["offset_seconds"]
    # bool 是 int 的子类，必须单独挡掉（JSON true 不该被当成 1 秒）
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "offset_seconds 必须是整数秒（正数=把系统时间往后拨，负数=往前拨）",
            "offset_seconds",
        )
    if abs(raw) > MAX_OFFSET_SECONDS:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "偏移最多 ±7 天（604800 秒）",
            "offset_seconds",
        )
    value = set_offset_seconds(raw)
    log_event(
        "time_offset_set",
        offset_seconds=value,
        logical_time=logical_iso_now(),
        real_time=real_iso_now(),
    )
    return {"ok": True, **_time_offset_payload()}


@router.post("/import-rp")
async def import_rp(
    file: UploadFile = File(..., description="官方场均 RP 的 CSV 导出（FTCScout 排行榜）"),
    event_code: str | None = Form(default=None, description="赛事代码，例如 CNSHQ4；缺省用 CSV 里的 event_code 列"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """导入官方场均 RP（D-164，docs/04 §14）。

    语义：**覆盖快照**，不是流水。同一队重复导入只保留最新一次；队伍库里没有的队号
    跳过并写进 warnings（外键不允许凭空造队）；从未导入过的队 rp_estimate 仍是 null。
    """
    data = await file.read()
    if not data.strip():
        raise ApiError(400, "CSV_INVALID", "上传的 CSV 是空文件", "file")
    rows, skipped, warnings = parse_rp_csv(data)
    code = (event_code or "").strip()
    if not code:
        code = next((row["event_code"] for row in rows if row["event_code"]), "")

    known = {row["team_key"] for row in conn.execute("SELECT team_key FROM team")}
    existing = {row["team_key"] for row in conn.execute("SELECT team_key FROM team_rp")}
    imported = updated = 0
    with transaction(conn):
        for row in rows:
            if row["team_key"] not in known:
                warnings.append(f"队号 {row['team_key']} 不在队伍库，已跳过（先导入队伍 CSV 再导 RP）")
                continue
            if row["team_key"] in existing:
                updated += 1
            else:
                imported += 1
            conn.execute(
                """
                INSERT INTO team_rp (team_key, event_code, rank, rp, matches_played, source, updated_at)
                VALUES (?, ?, ?, ?, ?, 'ftcscout', strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                ON CONFLICT(team_key) DO UPDATE SET
                    event_code = excluded.event_code,
                    rank = excluded.rank,
                    rp = excluded.rp,
                    matches_played = excluded.matches_played,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (row["team_key"], code, row["rank"], row["rp"], row["matches_played"]),
            )
    log_event(
        "rp_imported",
        event_code=code,
        imported=imported,
        updated=updated,
        skipped=len(skipped),
        warnings=len(warnings),
    )
    return {
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "warnings": warnings,
        "total_rows": len(rows),
        "event_code": code,
    }


# ---------------------------------------------------------------------- 队员管理
# 数据只在两个本地文件里（不改数据库、不删队员）：
#   data/members.json    —— 名单（key, name），同 D-155；缺失时以当前生效名单为基底创建
#   data/identities.json —— key -> {name, code}（D-154，每次登录现读，改码立即生效）
def _member_entries(ctx: Any) -> list[dict[str, str]]:
    """按 members.json 顺序列出名单；admin 始终在列（名单里没有就补在末尾）。

    admin 是固定管理账号（登录码在 identities.json），即使占位名单没写它，
    后台也要能看到这一行（``is_admin=true``）。
    """
    entries = [
        {"key": str(item.get("key") or ""), "name": str(item.get("name") or "")}
        for item in ctx.config.members
    ]
    entries = [item for item in entries if item["key"] and item["name"]]
    if not any(item["key"] == ADMIN_KEY for item in entries):
        admin = identities_mod.load_identities().get(ADMIN_KEY) or {}
        entries.append({"key": ADMIN_KEY, "name": str(admin.get("name") or ADMIN_NAME)})
    return entries


def _member_item(key: str, name: str, records: dict[str, dict[str, str]]) -> dict[str, Any]:
    """接口里的队员形状：code 明文返回（前端默认隐藏，需要时点显示）；缺码给空串。"""
    return {
        "key": key,
        "name": name,
        "code": str((records.get(key) or {}).get("code") or ""),
        "is_admin": key == ADMIN_KEY,
    }


def _member_name_error(name: str, entries: list[dict[str, str]]) -> None:
    if not name:
        raise ApiError(400, "VALIDATION_ERROR", "name（队员姓名）不能为空", "name")
    if any(entry["name"] == name for entry in entries):
        raise ApiError(400, "VALIDATION_ERROR", f"姓名「{name}」已在名单里，不能重复添加", "name")


def _member_code_error(
    raw: str | None, records: dict[str, dict[str, str]], *, own_key: str | None = None
) -> str:
    """归一化并校验登录码：非空、不与任何现有码重复（含 admin，排除自己）。"""
    code = identities_mod.normalize_code(raw)
    if not code:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "code（登录码）不能为空（去掉空格/连字符后必须还有字符）",
            "code",
        )
    if any(other != own_key and item["code"] == code for other, item in records.items()):
        raise ApiError(400, "VALIDATION_ERROR", "这个登录码已被其他队员使用，请换一个", "code")
    return code


def _new_member_key(taken: set[str]) -> str:
    while True:
        key = "member_" + secrets.token_hex(4)  # 8 位小写 hex
        if key not in taken:
            return key


def _write_local_members(entries: list[dict[str, str]]) -> None:
    """写 data/members.json（真实姓名不进公开仓库；SCOUTING_DATA_ROOT 控制测试路径）。"""
    target = local_members_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


@router.get("/members")
def list_members(ctx: Any = Depends(get_ctx)) -> dict[str, Any]:
    """全部队员（按名单顺序，含 admin）；``code`` 明文返回。"""
    entries = _member_entries(ctx)
    records = identities_mod.load_identities()
    return {"items": [_member_item(e["key"], e["name"], records) for e in entries]}


@router.post("/members", status_code=201)
def create_member(body: MemberCreate, ctx: Any = Depends(get_ctx)) -> dict[str, Any]:
    """新增一名队员（只加不删）：写名单 + 写码，最后 ``ctx.config.reload()`` 刷新内存名单。"""
    entries = _member_entries(ctx)
    records = identities_mod.load_identities()

    name = (body.name or "").strip()
    _member_name_error(name, entries)
    code = _member_code_error(body.code, records)

    taken = {entry["key"] for entry in entries} | set(records)
    key = _new_member_key(taken)
    # 首次写入时以当前生效名单（effective_members_path()）为基底，后续在其上追加
    base = [
        {"key": str(item.get("key") or ""), "name": str(item.get("name") or "")}
        for item in ctx.config.members
        if item.get("key") and item.get("name")
    ]
    base.append({"key": key, "name": name})
    _write_local_members(base)

    records[key] = {"name": name, "code": code}
    identities_mod.save_identities(records)
    ctx.config.reload()
    log_event("member_created", key=key, name=name)
    return {"member": _member_item(key, name, records)}


@router.patch("/members/{key}")
def update_member(
    key: str,
    body: MemberUpdate,
    ctx: Any = Depends(get_ctx),
) -> dict[str, Any]:
    """管理员手输改队员登录码；改完撤销该成员已签发令牌（旧码旧令牌立即作废）。

    admin 自己的码不能在这里改（400）；名单与 identities 都没有这个 key → 404。
    不提供 DELETE：队员只加不删。
    """
    member_key = (key or "").strip()
    if member_key == ADMIN_KEY:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "管理员（admin）口令不能在这里修改；管理员口令沿用现有登录码",
            "key",
        )
    entries = _member_entries(ctx)
    records = identities_mod.load_identities()
    entry = next((item for item in entries if item["key"] == member_key), None)
    if entry is None and member_key not in records:
        raise ApiError(404, "NOT_FOUND", f"队员 {member_key} 不存在", "key")

    code = _member_code_error(body.code, records, own_key=member_key)
    name = entry["name"] if entry is not None else records[member_key]["name"]
    records[member_key] = {"name": name, "code": code}
    identities_mod.save_identities(records)
    revoked = auth_mod.TOKENS.revoke_member(member_key)
    log_event("member_code_changed", key=member_key, revoked_tokens=revoked)
    return {"member": _member_item(member_key, name, records)}


# ---------------------------------------------------------------------- 填写日志
@router.get("/submissions")
def list_submissions(
    submitter: str | None = Query(default=None, description="按提交人精确筛选"),
    match_label: str | None = Query(default=None, description="按场次精确筛选"),
    team_key: str | None = Query(default=None, description="按队号精确筛选"),
    form_type: str | None = Query(default=None, description="按表单类型精确筛选"),
    limit: int = Query(default=50, description="每页条数，默认 50，上限 500"),
    offset: int = Query(default=0, description="跳过条数"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """队员表单填写日志（只读）：全部 ``raw_response`` 流水，含已作废行。

    按 ``created_at DESC, id DESC`` 排序；筛选一律精确匹配。``team_name`` 走
    LEFT JOIN（队伍被删/未导入时也保留日志行，不因 JOIN 丢记录）。
    """
    limit, offset = page_bounds(limit, offset)
    clauses: list[str] = []
    params: list[Any] = []
    if team_key:
        clauses.append("r.team_key = ?")
        params.append(check_team_key_format(team_key))
    if form_type:
        if form_type not in FORM_TYPES:
            raise ApiError(400, "FORM_TYPE_INVALID", f"未知表单类型：{form_type}", "form_type")
        clauses.append("r.form_type = ?")
        params.append(form_type)
    if match_label:
        clauses.append("r.match_label = ?")
        params.append(match_label)
    if submitter:
        clauses.append("r.submitter = ?")
        params.append(submitter)

    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    total = int(
        conn.execute(f"SELECT count(*) FROM raw_response r{where}", params).fetchone()[0]
    )
    rows = conn.execute(
        f"""
        SELECT r.id, r.created_at, r.form_type, r.team_key, t.team_name,
               r.match_label, r.submitter, r.is_superseded, r.payload, r.field_notes
        FROM raw_response r
        LEFT JOIN team t ON t.team_key = r.team_key
        {where}
        ORDER BY r.created_at DESC, r.id DESC
        LIMIT ? OFFSET ?
        """,
        [*params, limit, offset],
    ).fetchall()
    items = [
        {
            "id": int(row["id"]),
            "created_at": to_local_iso(row["created_at"]),
            "form_type": row["form_type"],
            "team_key": row["team_key"],
            "team_name": row["team_name"],
            "match_label": row["match_label"],
            "submitter": row["submitter"],
            "is_superseded": bool(int(row["is_superseded"] or 0)),
            "payload": payload_of(row),
            "field_notes": field_notes_of(row),
        }
        for row in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


# ---------------------------------------------------------------------- 冲突枚举
def _team_sort_key(team_key: str) -> tuple[int, int, str]:
    """队号排序：纯数字按数值，其余按字符串排在后面（保证输出顺序确定）。"""
    text = str(team_key)
    return (0, int(text), text) if text.isdigit() else (1, 0, text)


def _match_sort_key_factory(match_order: dict[str, int]):
    """场次排序：先在 event_match 里的按赛程顺位，其余非空按字符串，null（未指定场次）最后。"""

    def key(match_label: str | None) -> tuple[int, int, str]:
        if match_label is None:
            return (2, 0, "")
        if match_label in match_order:
            return (0, match_order[match_label], match_label)
        return (1, 0, match_label)

    return key


@router.get("/conflicts")
def list_conflicts(
    group_by: str = Query(default="team", description="分组视角：team（按队伍）| match（按场次）"),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: Any = Depends(get_ctx),
) -> dict[str, Any]:
    """冲突枚举（只读，仅管理员）。

    来源：所有非作废 ``raw_response`` 按 (team_key, form_type, match_label) 分组统计字段取值；
    字段范围 = forms.json 里该表单定义的全部字段且 type != image（**含 tap_dots 热区字段**）；
    至少 2 个不同非空取值才算冲突；多选子集合并沿用旧 ``field_conflicts`` 的 merged 语义。
    已裁决字段仍保留在 ``fields[].verdict`` 里，前端可看可撤销。
    """
    if group_by not in ("team", "match"):
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "group_by 只能是 team（按队伍）或 match（按场次）",
            "group_by",
        )

    rows = [
        {
            "team_key": row["team_key"],
            "form_type": row["form_type"],
            "match_label": row["match_label"],
            "submitter": row["submitter"],
            "payload": payload_of(row),
        }
        for row in conn.execute(
            "SELECT team_key, form_type, match_label, submitter, payload "
            "FROM raw_response WHERE is_superseded = 0"
        )
    ]
    fields_by_form = {form_type: ctx.config.fields(form_type) for form_type in ctx.config.forms}
    verdicts = load_verdicts()
    raw_groups = collect_conflict_groups(rows, fields_by_form, verdicts)

    team_names = {
        row["team_key"]: str(row["team_name"] or "")
        for row in conn.execute("SELECT team_key, team_name FROM team")
    }
    match_order = {
        row["match_label"]: index
        for index, row in enumerate(
            conn.execute(
                "SELECT match_label FROM event_match "
                "ORDER BY (scheduled_at IS NULL), scheduled_at, match_no, id"
            )
        )
    }
    form_order = {form_type: index for index, form_type in enumerate(ctx.config.forms)}
    match_key = _match_sort_key_factory(match_order)

    def conflict_item(group: dict[str, Any]) -> dict[str, Any]:
        return {
            "team_key": group["team_key"],
            "team_name": team_names.get(group["team_key"], ""),
            "form_type": group["form_type"],
            "match_label": group["match_label"],
            "fields": group["fields"],
        }

    buckets: dict[str, dict[str, Any]] = {}
    for group in raw_groups:
        if group_by == "team":
            key = group["team_key"]
            if key not in buckets:
                name = team_names.get(key, "")
                title = f"{key} {name}".strip()
                buckets[key] = {"key": key, "title": title, "conflicts": []}
        else:
            key = group["match_label"] or "未指定场次"
            if key not in buckets:
                buckets[key] = {
                    "key": key,
                    "title": group["match_label"] or "未指定场次",
                    "conflicts": [],
                }
        buckets[key]["conflicts"].append(conflict_item(group))

    if group_by == "team":
        ordered_keys = sorted(buckets, key=_team_sort_key)
    else:
        ordered_keys = sorted(
            buckets,
            key=lambda key: (
                match_key(None if key == "未指定场次" else key),
                key,
            ),
        )
    for bucket in buckets.values():
        bucket["conflicts"].sort(
            key=lambda item: (
                _team_sort_key(item["team_key"]),
                form_order.get(item["form_type"], len(form_order)),
                match_key(item["match_label"]),
            )
        )
    groups = [buckets[key] for key in ordered_keys]
    total_conflicts = sum(len(c["fields"]) for group in groups for c in group["conflicts"])
    return {"group_by": group_by, "total_conflicts": total_conflicts, "groups": groups}


# ---------------------------------------------------------------------- 裁决（独立 JSON）
def _validate_verdict_value(
    ctx: Any, form_type: str, field_key: str, value: Any
) -> tuple[Any, list[str]]:
    """按字段定义用现有 validation 机制校验裁决值；无效统一 400 VALIDATION_ERROR（指明 field）。

    - 空值（null / 空串 / 空数组 / 空点集）不是裁决：未观察不能当最终判决。
    - 可疑值（超出声明范围的数字等）沿用现有「标黄不丢」哲学放行，只记日志（flags）。
    - 结构性错误（类型不符、坐标越界、负数等）重新包装成 VALIDATION_ERROR 并保留原说明。
    """
    if is_empty_value(value):
        raise ApiError(400, "VALIDATION_ERROR", "裁决值不能为空（未观察不能作为裁决）", "value")
    try:
        clean, flags = validate_payload(ctx.config, form_type, {field_key: value})
    except ApiError as exc:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"裁决值不合法：{exc.message}",
            exc.field or field_key,
        ) from exc
    if field_key not in clean:
        raise ApiError(400, "VALIDATION_ERROR", "裁决值不能为空（未观察不能作为裁决）", "value")
    return clean[field_key], flags


@router.put("/verdicts")
def put_verdict(
    body: VerdictSet,
    admin: dict[str, str] = Depends(require_admin),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: Any = Depends(get_ctx),
) -> dict[str, Any]:
    """写入/改判一条冲突裁决（仅管理员）。

    - 队伍必须存在（require_team，404 TEAM_NOT_FOUND / 400 TEAM_KEY_INVALID）。
    - form_type 必须存在；field 属于该表单定义且非 image 字段。
    - value 用现有 validation 机制校验/规范化后存储；无效 400 VALIDATION_ERROR。
    - match_label 空白统一存 null；同键重复 PUT = 改判覆盖（decided_by/decided_at 更新）。
    - decided_at 落盘为 UTC 带 Z（项目库内口径），返回时经 public_verdict 转本地时区 ISO
      （与 raw_response.created_at 同口径）。
    只写 ``data/verdicts.json``，**不碰数据库**。
    """
    team_row = require_team(conn, body.team_key)
    form_type = (body.form_type or "").strip()
    if form_type not in ctx.config.forms:
        raise ApiError(400, "VALIDATION_ERROR", f"未知表单类型：{form_type}", "form_type")
    field_key = (body.field or "").strip()
    field_def = ctx.config.fields(form_type).get(field_key)
    if field_def is None:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"字段 {field_key!r} 不在 {form_type} 的表单定义里",
            "field",
        )
    if field_def.get("type") == "image":
        raise ApiError(400, "VALIDATION_ERROR", "图片字段不参与冲突裁决", "field")

    value, flags = _validate_verdict_value(ctx, form_type, field_key, body.value)
    match_label = canonical_match_label(body.match_label)
    decided_by = str(admin.get("name") or ADMIN_NAME)
    stored = set_verdict(
        team_key=team_row["team_key"],
        form_type=form_type,
        match_label=match_label,
        field=field_key,
        value=value,
        custom=bool(body.custom),
        decided_by=decided_by,
    )
    log_event(
        "verdict_set",
        team_key=stored["team_key"],
        form_type=stored["form_type"],
        match_label=stored["match_label"],
        field=stored["field"],
        custom=stored["custom"],
        decided_by=stored["decided_by"],
        flagged=len(flags),
    )
    return {"verdict": public_verdict(stored)}


@router.delete("/verdicts")
def delete_verdict(
    team_key: str = Query(..., description="队号"),
    form_type: str = Query(..., description="表单类型"),
    field: str = Query(..., description="字段 key"),
    match_label: str | None = Query(default=None, description="场次（可空；空白等价 null）"),
) -> dict[str, Any]:
    """撤销一条裁决（仅管理员，幂等）：本来没有 → removed=false，不写文件。"""
    key = str(team_key or "").strip()
    form = str(form_type or "").strip()
    field_key = str(field or "").strip()
    label = canonical_match_label(match_label)
    removed = remove_verdict(key, form, label, field_key)
    log_event(
        "verdict_removed",
        team_key=key,
        form_type=form,
        match_label=label,
        field=field_key,
        removed=removed,
    )
    return {"ok": True, "removed": removed}
