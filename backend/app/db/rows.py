"""SQLite 行 → 接口 JSON（契约字段名在这里统一，别在路由里各自拼字符串）。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..core.timeutil import to_local_iso


def parse_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _flag(value: Any) -> bool:
    return bool(int(value or 0))


def parse_notes(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """docs/04 §13.1：``raw_response.field_notes`` 是 JSON 对象文本，NULL / '{}' 都表示无补充。

    老库（v1）升级上来的行这一列是 NULL，也要能安全读出来。
    """
    try:
        raw = row["field_notes"]
    except (IndexError, KeyError):
        return {}
    return parse_payload(raw)


def team_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        "team_key": row["team_key"],
        "team_name": row["team_name"],
        "city": row["city"],
        "organization": row["organization"],
        "is_ally": _flag(row["is_ally"]),
        "is_rival": _flag(row["is_rival"]),
        "note": row["note"],
    }


def match_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        "match_label": row["match_label"],
        "match_no": row["match_no"],
        "scheduled_at": to_local_iso(row["scheduled_at"]),
        "red_1": row["red_1"],
        "red_2": row["red_2"],
        "blue_1": row["blue_1"],
        "blue_2": row["blue_2"],
        "status": row["status"],
    }


def response_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "form_type": row["form_type"],
        "team_key": row["team_key"],
        "match_label": row["match_label"],
        "submitter": row["submitter"],
        "payload": parse_payload(row["payload"]),
        # docs/04 §13.1（v0.2）：每题补充文字，与 payload 分开返回；无补充时是 {}。
        "field_notes": parse_notes(row),
        "is_superseded": _flag(row["is_superseded"]),
        "pending_media": _flag(row["pending_media"]),
        "flagged": _flag(row["flagged"]),
        "flag_reason": row["flag_reason"],
        "created_at": to_local_iso(row["created_at"]),
        "updated_at": to_local_iso(row["updated_at"]),
    }


def attachment_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    rel_path = row["rel_path"]
    thumb = row["thumb_rel_path"]
    return {
        "id": row["id"],
        "response_id": row["response_id"],
        "rel_path": rel_path,
        "thumb_rel_path": thumb,
        "url": f"/{rel_path}" if rel_path else None,
        "thumb_url": f"/{thumb}" if thumb else None,
        "width": row["width"],
        "height": row["height"],
        "bytes": row["bytes"],
        "mime": row["mime"],
        "sort_order": row["sort_order"],
    }
