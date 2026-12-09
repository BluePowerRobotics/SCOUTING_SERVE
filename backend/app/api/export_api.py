"""CSV 导出（契约 §6）：``GET /api/export/responses.csv``。

要点：

- **UTF-8 BOM**：Excel 打开中文才不乱码（``core/csvio.build_csv`` 统一负责换行与 BOM）。
- 列顺序：固定元信息列 → 该表单在 ``forms.json`` 里的字段顺序 → 兜底追加 payload 里多出来的键。
- 默认导出**全部流水**（含已作废），因为赛场上事后复盘要看"当时谁填了什么"；
  ``only_current=1`` 可只要当前有效的那些。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from ..core.csvio import build_csv, cell
from ..core.timeutil import to_local_iso
from ..db.rows import parse_payload
from .deps import check_team_key_format, get_ctx, get_db
from ..core.errors import ApiError

router = APIRouter(prefix="/api", tags=["export"])

META_HEADERS = ["记录ID", "表单类型", "队号", "队名", "场次", "提交者", "提交时间", "是否作废"]
VALID_FORM_TYPES = ("on_field", "off_field", "direct")


def _field_order(ctx: Any, form_type: str | None) -> list[str]:
    """按 forms.json 中声明的顺序收集 payload 列，保证两次导出列稳定。"""
    order: list[str] = []
    for key, form in ctx.config.forms.items():
        if form_type and key != form_type:
            continue
        for field in form.get("fields", []):
            field_key = field.get("key")
            if field_key and field_key not in order:
                order.append(field_key)
    return order


@router.get("/export/responses.csv")
def export_responses(
    request: Request,
    form_type: str | None = None,
    team_key: str | None = None,
    match_label: str | None = None,
    only_current: int = 0,
    conn: sqlite3.Connection = Depends(get_db),
    ctx: Any = Depends(get_ctx),
) -> Response:
    if form_type is not None and form_type not in VALID_FORM_TYPES:
        raise ApiError(400, "VALIDATION_ERROR", f"form_type 只能是 {'/'.join(VALID_FORM_TYPES)}", field="form_type")
    if team_key is not None and team_key != "":
        team_key = check_team_key_format(team_key)

    clauses: list[str] = []
    params: list[Any] = []
    if form_type:
        clauses.append("r.form_type = ?")
        params.append(form_type)
    if team_key:
        clauses.append("r.team_key = ?")
        params.append(team_key)
    if match_label:
        clauses.append("r.match_label = ?")
        params.append(match_label)
    if only_current:
        clauses.append("r.is_superseded = 0")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT r.*, t.team_name FROM raw_response r
        LEFT JOIN team t ON t.team_key = r.team_key
        {where}
        ORDER BY r.created_at, r.id
    """
    rows = conn.execute(sql, params).fetchall()

    form_order: list[str] = _field_order(ctx, form_type)
    payload_keys: set[str] = set()
    for row in rows:
        payload_keys.update(parse_payload(row["payload"]).keys())
    extra: list[str] = sorted(key for key in payload_keys if key not in form_order)
    headers = META_HEADERS + form_order + extra

    out_rows: list[list[Any]] = []
    for row in rows:
        payload = parse_payload(row["payload"])
        meta = [
            row["id"],
            row["form_type"],
            row["team_key"],
            row["team_name"],
            row["match_label"] or "",
            row["submitter"],
            to_local_iso(row["created_at"]),
            "是" if row["is_superseded"] else "否",
        ]
        out_rows.append(meta + [cell(payload.get(key)) for key in form_order + extra])

    body = build_csv(headers, out_rows)
    stamp = to_local_iso(__import__("datetime").datetime.now(__import__("datetime").timezone.utc).replace(microsecond=0))
    stamp = stamp.replace(":", "").replace("-", "").replace("+", "_")
    filename = f"responses-{stamp}.csv"
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(len(rows)),
            "Cache-Control": "no-store",
        },
    )
