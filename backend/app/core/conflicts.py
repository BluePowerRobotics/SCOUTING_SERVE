"""管理员冲突列表的冲突枚举（2026-12-15 用户裁决）。

与 ``repo.field_conflicts``（D-082，报告/答卷列表用）**分开实现、互不影响**：

- 旧 ``field_conflicts``：排除 ``CONFLICT_EXCLUDE``（自由文本、路径、热区打点等），
  多选子集合并，输出 ``values / counts / submitters``。
- 这里（后台冲突裁决用）：字段范围 = **forms.json 里该表单定义的全部字段且 type != "image"**
  （所以 ``pollen_zone_dots`` / ``nectar_zone_dots`` / ``defense_points`` 这些热区打点字段
  也参与冲突枚举），至少 2 个不同非空取值才算冲突；多选子集合并（merged）语义沿用旧规则
  （合并值作为单个选项，``merged: true``）；每个选项给值、去重人数、提交人，并附已裁决信息。

取值一律 **原样保留**（历史裸点数组 / 契约对象形状都不改写），只用规范化 JSON token 判等：
``json.dumps(value, ensure_ascii=False, sort_keys=True)``。
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from .verdicts import canonical_match_label, public_verdict, verdict_key


def is_empty_value(value: Any) -> bool:
    """「未观察」的空值：null / 空白字符串 / 空数组 / 空对象 / 空打点 ``{"points": []}``。"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple)):
        return len(value) == 0
    if isinstance(value, dict):
        if not value:
            return True
        if "points" in value and len(value) == 1 and isinstance(value["points"], list):
            return len(value["points"]) == 0
    return False


def _subset_union(values: list[Any]) -> list[Any] | None:
    """多选数组「包含关系」：全为非空数组且某个集合包含其余所有集合 → 返回并集；否则 None。

    与 ``repo._is_subset_family`` 同口径（[["garden"], ["garden","flower"]] 不是矛盾，是有人看得更全）。
    """
    sets: list[set[str]] = []
    for value in values:
        if not isinstance(value, list) or not value:
            return None
        sets.append({json.dumps(item, ensure_ascii=False, sort_keys=True) for item in value})
    if len(sets) < 2:
        return None
    biggest = max(sets, key=len)
    if not all(other <= biggest for other in sets):
        return None
    merged: list[Any] = []
    for value in values:
        for item in value:
            if item not in merged:
                merged.append(item)
    return merged


def conflict_entry(
    field_key: str,
    field_def: dict[str, Any],
    buckets: dict[str, dict[str, Any]],
    verdict: dict[str, Any] | None,
) -> dict[str, Any]:
    """一个冲突字段的对外条目。

    buckets：``token -> {"value": 原值, "submitters": [去重后的提交人，按首次出现序]}``，
    按 token 排序后输出，保证确定性。
    """
    tokens = sorted(buckets)
    values = [buckets[token]["value"] for token in tokens]
    merged_value = _subset_union(values)
    verdict_repr = None
    if verdict is not None:
        full = public_verdict(verdict)
        verdict_repr = {
            "value": full["value"],
            "custom": full["custom"],
            "decided_by": full["decided_by"],
            "decided_at": full["decided_at"],
        }
    if merged_value is not None:
        all_submitters: list[str] = []
        for token in tokens:
            for submitter in buckets[token]["submitters"]:
                if submitter not in all_submitters:
                    all_submitters.append(submitter)
        options = [
            {"value": merged_value, "count": len(all_submitters), "submitters": all_submitters}
        ]
        merged = True
    else:
        options = [
            {
                "value": buckets[token]["value"],
                "count": len(buckets[token]["submitters"]),
                "submitters": list(buckets[token]["submitters"]),
            }
            for token in tokens
        ]
        merged = False
    return {
        "field": field_key,
        "label": str(field_def.get("label") or field_key),
        "type": str(field_def.get("type") or ""),
        "options": options,
        "merged": merged,
        "verdict": verdict_repr,
    }


def collect_conflict_groups(
    rows: Iterable[dict[str, Any]],
    fields_by_form: dict[str, dict[str, dict[str, Any]]],
    verdicts: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """按 (team_key, form_type, match_label) 分组枚举冲突，只返回**至少有一个冲突字段**的组。

    rows：{team_key, form_type, match_label, payload(dict), submitter}（调用方只传非作废行）。
    输出：[{team_key, form_type, match_label, fields: [conflict_entry, ...]}]；
    组内字段按 forms.json 字段定义顺序；组本身顺序未定义（调用方按视角排序）。
    """
    verdict_map: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for item in verdicts:
        verdict_map[verdict_key(item["team_key"], item["form_type"], item["match_label"], item["field"])] = item

    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        form_type = str(row.get("form_type") or "")
        fields = fields_by_form.get(form_type)
        if not fields:
            # 历史/未知表单（如已删除的 direct）：没有字段定义，不枚举
            continue
        team_key = str(row.get("team_key") or "")
        match_label = canonical_match_label(row.get("match_label"))
        key = (team_key, form_type, match_label or "")
        group = groups.get(key)
        if group is None:
            group = {
                "team_key": team_key,
                "form_type": form_type,
                "match_label": match_label,
                "buckets": {},
            }
            groups[key] = group
        payload = row.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        submitter = str(row.get("submitter") or "")
        for field_key, field_def in fields.items():
            if field_def.get("type") == "image":
                continue
            value = payload.get(field_key)
            if is_empty_value(value):
                continue
            token = json.dumps(value, ensure_ascii=False, sort_keys=True)
            buckets = group["buckets"].setdefault(field_key, {})
            bucket = buckets.get(token)
            if bucket is None:
                bucket = {"value": value, "submitters": []}
                buckets[token] = bucket
            if submitter and submitter not in bucket["submitters"]:
                bucket["submitters"].append(submitter)

    result: list[dict[str, Any]] = []
    for group in groups.values():
        fields_map = fields_by_form[group["form_type"]]
        entries: list[dict[str, Any]] = []
        for field_key, field_def in fields_map.items():
            if field_def.get("type") == "image":
                continue
            buckets = group["buckets"].get(field_key)
            if not buckets or len(buckets) < 2:
                continue
            verdict = verdict_map.get(
                verdict_key(group["team_key"], group["form_type"], group["match_label"], field_key)
            )
            entries.append(conflict_entry(field_key, field_def, buckets, verdict))
        if entries:
            result.append(
                {
                    "team_key": group["team_key"],
                    "form_type": group["form_type"],
                    "match_label": group["match_label"],
                    "fields": entries,
                }
            )
    return result
