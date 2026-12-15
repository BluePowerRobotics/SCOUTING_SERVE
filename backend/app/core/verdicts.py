"""冲突裁决存储（2026-12-15 用户裁决）：独立 JSON，**不写数据库**、不改 raw_response。

文件：``<data_root>/data/verdicts.json``（``paths.verdicts_path()``，受 SCOUTING_DATA_ROOT 控制）

.. code-block:: json

    {
      "version": 1,
      "items": [
        {"team_key": "19725", "form_type": "on_field", "match_label": "资格赛3",
         "field": "pollen_zone_dots", "value": {"points": [[0.5, 0.5]]},
         "custom": false, "decided_by": "管理员", "decided_at": "2026-12-15T06:00:00Z"}
      ]
    }

口径：
- 唯一键 ``(team_key, form_type, match_label, field)``；match_label 空串 / 空白 / null 等价（统一存 null）。
  同键 PUT 覆盖 = 改判（保留首次出现的列表位置，字段值整体替换）。
- 文件缺失 = 暂无裁决（空列表）；文件损坏 / 形状不对 = **显式报 500 ``VERDICTS_CORRUPT``**，
  消息里给出文件路径与修复办法（修好 JSON，或改名/删除后重设），不静默吞掉。
- 原子写：同目录临时文件 + fsync + ``os.replace``；读写都在模块级 RLock 内（uvicorn 单进程多线程；
  多 worker 同时写不在支持范围，现场默认单进程）。
- ``decided_at`` 文件里存 UTC 带 Z（与库内时间口径一致）；出接口前用 ``public_verdict()``
  转成项目统一的本地时区 ISO8601（与 raw_response.created_at 一致）。
- 「多场次裁决」：同一 (队, 表单, 字段) 可有多条（match_label 不同）；报告侧按 ``decided_at``
  最新的一条覆盖（同一秒并列时，具体场次优先于全局 null 那条；再按 match_label / decided_at 字符串定序）。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..paths import verdicts_path
from .errors import ApiError
from .timeutil import parse_datetime, to_local_iso, utc_now

VERDICTS_VERSION = 1

#: 裁决记录对外的 8 个键（文件里也只存这 8 个）
VERDICT_FIELDS = (
    "team_key",
    "form_type",
    "match_label",
    "field",
    "value",
    "custom",
    "decided_by",
    "decided_at",
)

_LOCK = threading.RLock()


def canonical_match_label(value: Any) -> str | None:
    """场次名归一化：null / 空串 / 纯空白 → None；其余去首尾空白保留。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def verdict_key(team_key: str, form_type: str, match_label: Any, field: str) -> tuple[str, str, str, str]:
    """裁决唯一键（match_label 用空串代表 null，空串/null 等价）。"""
    return (str(team_key), str(form_type), canonical_match_label(match_label) or "", str(field))


# ---------------------------------------------------------------------- 读 / 写
def _corrupt(path: Path, detail: str) -> ApiError:
    return ApiError(
        500,
        "VERDICTS_CORRUPT",
        f"裁决文件 {path} 无法读取：{detail}。裁决数据独立于数据库，不会影响答卷；"
        "请把该文件改成合法 JSON，或改名/删除后重新在后台设置裁决。",
    )


def _normalize_item(raw: Any, index: int, path: Path) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise _corrupt(path, f"items[{index}] 不是对象")
    for key in ("team_key", "form_type", "field", "decided_at"):
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise _corrupt(path, f"items[{index}].{key} 缺失或不是非空字符串")
    if "value" not in raw or raw["value"] is None:
        raise _corrupt(path, f"items[{index}].value 缺失或为 null（未观察不能作为裁决）")
    match_label = raw.get("match_label")
    if match_label is not None and not isinstance(match_label, str):
        raise _corrupt(path, f"items[{index}].match_label 必须是字符串或 null")
    custom = raw.get("custom", False)
    if not isinstance(custom, bool):
        raise _corrupt(path, f"items[{index}].custom 必须是 true/false")
    decided_by = raw.get("decided_by", "")
    if not isinstance(decided_by, str):
        raise _corrupt(path, f"items[{index}].decided_by 必须是字符串")
    return {
        "team_key": raw["team_key"].strip(),
        "form_type": raw["form_type"].strip(),
        "match_label": canonical_match_label(match_label),
        "field": raw["field"].strip(),
        "value": raw["value"],
        "custom": custom,
        "decided_by": decided_by,
        "decided_at": raw["decided_at"].strip(),
    }


def load_verdicts() -> list[dict[str, Any]]:
    """读全部裁决（文件缺失 → []）。结构不合法 / JSON 损坏 → 500 VERDICTS_CORRUPT。"""
    path = verdicts_path()
    with _LOCK:
        if not path.exists():
            return []
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as exc:  # pragma: no cover - 权限/磁盘故障路径
            raise ApiError(
                500,
                "VERDICTS_CORRUPT",
                f"裁决文件 {path} 读取失败（{exc.__class__.__name__}: {exc}）。"
                "裁决数据独立于数据库，不会影响答卷；请检查文件权限后重试。",
            ) from exc
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as exc:
            raise _corrupt(path, f"JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}）") from exc
        if not isinstance(doc, dict):
            raise _corrupt(path, "顶层必须是对象 {version, items}")
        version = doc.get("version")
        if version != VERDICTS_VERSION:
            raise _corrupt(path, f"不支持的 version={version!r}（本程序只认 {VERDICTS_VERSION}）")
        items = doc.get("items")
        if not isinstance(items, list):
            raise _corrupt(path, "items 必须是数组")
        result: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str, str]] = set()
        for index, raw in enumerate(items):
            item = _normalize_item(raw, index, path)
            key = verdict_key(item["team_key"], item["form_type"], item["match_label"], item["field"])
            if key in seen:
                raise _corrupt(
                    path,
                    f"items[{index}] 与前面的裁决重复（同一队/表单/场次/字段只能有一条）",
                )
            seen.add(key)
            result.append(item)
        return result


def save_verdicts(items: list[dict[str, Any]]) -> None:
    """原子写 verdicts.json（临时文件 + fsync + os.replace）。"""
    path = verdicts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"version": VERDICTS_VERSION, "items": items}
    payload = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    with _LOCK:
        fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        finally:
            # os.replace 成功后临时文件已不存在；失败/异常时清掉，不把半成品留在 data/ 里
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:  # pragma: no cover - 清理失败不掩盖原始错误
                    pass


def set_verdict(
    *,
    team_key: str,
    form_type: str,
    match_label: Any,
    field: str,
    value: Any,
    custom: bool,
    decided_by: str,
    decided_at: str | None = None,
) -> dict[str, Any]:
    """写入/覆盖一条裁决（同键即改判），返回落盘后的记录（decided_at 为 UTC Z）。"""
    key = verdict_key(team_key, form_type, match_label, field)
    stored = {
        "team_key": key[0],
        "form_type": key[1],
        "match_label": canonical_match_label(match_label),
        "field": key[3],
        "value": value,
        "custom": bool(custom),
        "decided_by": str(decided_by),
        "decided_at": decided_at or utc_now(),
    }
    with _LOCK:
        items = load_verdicts()
        for index, item in enumerate(items):
            if verdict_key(item["team_key"], item["form_type"], item["match_label"], item["field"]) == key:
                items[index] = stored
                break
        else:
            items.append(stored)
        save_verdicts(items)
    return dict(stored)


def remove_verdict(team_key: str, form_type: str, match_label: Any, field: str) -> bool:
    """撤销一条裁决；幂等：本来就没有 → False（不写文件）。"""
    key = verdict_key(team_key, form_type, match_label, field)
    with _LOCK:
        items = load_verdicts()
        kept = [
            item
            for item in items
            if verdict_key(item["team_key"], item["form_type"], item["match_label"], item["field"]) != key
        ]
        if len(kept) == len(items):
            return False
        save_verdicts(kept)
        return True


# ---------------------------------------------------------------------- 查询 helper（报告用）
def public_verdict(item: dict[str, Any]) -> dict[str, Any]:
    """接口形状：8 个键不变，decided_at 转本地时区 ISO8601（与 raw_response.created_at 口径一致）。"""
    return {
        "team_key": item["team_key"],
        "form_type": item["form_type"],
        "match_label": item.get("match_label"),
        "field": item["field"],
        "value": item.get("value"),
        "custom": bool(item.get("custom", False)),
        "decided_by": str(item.get("decided_by") or ""),
        "decided_at": to_local_iso(item.get("decided_at")),
    }


def _decided_ts(item: dict[str, Any]) -> float:
    dt = parse_datetime(item.get("decided_at"))
    if dt is None:
        return float("-inf")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _freshness_key(item: dict[str, Any]) -> tuple[float, int, str, str]:
    """「最新」排序键：decided_at → 具体场次优先于 null → match_label → decided_at 原串。"""
    return (
        _decided_ts(item),
        1 if item.get("match_label") else 0,
        str(item.get("match_label") or ""),
        str(item.get("decided_at") or ""),
    )


def verdicts_for_team(items: Iterable[dict[str, Any]], team_key: str) -> list[dict[str, Any]]:
    """该队全部裁决（确定性排序：form_type → field → match_label → decided_at）。"""
    wanted = str(team_key)
    selected = [item for item in items if item["team_key"] == wanted]
    return sorted(
        selected,
        key=lambda item: (
            item["form_type"],
            item["field"],
            item["match_label"] or "",
            item["decided_at"],
        ),
    )


def newest_by_field(
    items: Iterable[dict[str, Any]],
    *,
    team_key: str,
    form_type: str,
    only_null_match: bool = False,
) -> dict[str, dict[str, Any]]:
    """按字段挑最新裁决：{field: verdict}。

    - ``only_null_match=True`` 只认 match_label 为 null 的裁决（off_field 档案没有场次）。
    - 同一 (队, 表单, 字段) 多条时按 ``decided_at`` 最新；同秒并列见 ``_freshness_key``。
    """
    wanted = str(team_key)
    newest: dict[str, dict[str, Any]] = {}
    for item in items:
        if item["team_key"] != wanted or item["form_type"] != form_type:
            continue
        if only_null_match and item.get("match_label") is not None:
            continue
        field = item["field"]
        current = newest.get(field)
        if current is None or _freshness_key(item) > _freshness_key(current):
            newest[field] = item
    return newest


def newest_verdict(
    items: Iterable[dict[str, Any]],
    *,
    team_key: str,
    form_type: str,
    field: str,
    only_null_match: bool = False,
) -> dict[str, Any] | None:
    """单个字段的最新裁决（没有 → None）。"""
    return newest_by_field(
        items, team_key=team_key, form_type=form_type, only_null_match=only_null_match
    ).get(field)
