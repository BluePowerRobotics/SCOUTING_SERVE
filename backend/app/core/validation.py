"""payload 校验（D-009 / D-063 / D-066 / D-088）。

三条铁律：

1. **未知字段**（不在 forms.json 里）→ 400 ``PAYLOAD_UNKNOWN_FIELD``，字段名写进 error.field。
2. **不可能值**（数字字段给负数、给非数字、坐标出 0~1）→ 400 ``OUT_OF_RANGE`` / ``VALIDATION_ERROR``。
3. **可疑值**（超出 forms.json 声明的范围、选项不在 options 里、文本超长）→
   **不拒绝**，返还 ``flag_reason``，由调用方写 ``raw_response.flagged=1``（D-063：宁可标黄也不要丢数据）。

另外：``None`` 与空串都表示「未观察」，POST 时从 payload 里剔除（D-009：绝不写 0/""/false）。
"""

from __future__ import annotations

import math
from typing import Any

from .config_store import ConfigStore
from .errors import ApiError


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if (isinstance(value, float) and not math.isfinite(value)) else float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _point(value: Any) -> tuple[float, float] | None:
    """接受 [x,y] 或 {x,y}；坐标必须是 0~1 的归一化值（D-088）。"""
    if isinstance(value, dict):
        x, y = value.get("x"), value.get("y")
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        x, y = value[0], value[1]
    else:
        return None
    fx, fy = _num(x), _num(y)
    if fx is None or fy is None:
        return None
    if not (0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
        return None
    return fx, fy


def validate_payload(
    store: ConfigStore,
    form_type: str,
    payload: Any,
    *,
    partial: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """校验并规范化 payload。

    返回 ``(clean_payload, flag_reasons)``；结构性错误抛 ``ApiError(400)``。
    ``partial=True``（PATCH）时允许 ``None``（表示删除该 key）。
    """
    if not isinstance(payload, dict):
        raise ApiError(400, "VALIDATION_ERROR", "payload 必须是 JSON 对象（字段名 → 值的扁平映射）", "payload")

    fields = store.fields(form_type)
    if not fields:
        raise ApiError(400, "FORM_TYPE_INVALID", f"未知表单类型：{form_type}", "form_type")

    clean: dict[str, Any] = {}
    flags: list[str] = []
    for key, value in payload.items():
        field_def = fields.get(key)
        if field_def is None:
            raise ApiError(
                400,
                "PAYLOAD_UNKNOWN_FIELD",
                f"字段 {key!r} 不在 {form_type} 的字段表里；请检查是否有拼写错误或前端硬编码了旧字段",
                key,
            )
        if value is None:
            if partial:
                clean[key] = None  # PATCH：显式 null = 删除这个 key（D-084）
            continue
        if isinstance(value, str) and not value.strip():
            continue  # 空串等同未观察，不落库（D-009）
        normalized = _validate_value(field_def, value, flags)
        if normalized is not None:
            clean[key] = normalized
    return clean, flags


def _validate_value(field_def: dict[str, Any], value: Any, flags: list[str]) -> Any:
    key = field_def["key"]
    label = field_def.get("label") or key
    ftype = field_def["type"]

    if ftype == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要 true/false，收到 {value!r}", key)

    if ftype == "number":
        number = _num(value)
        if number is None:
            raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要数字，收到 {value!r}", key)
        lo, hi = field_def.get("min"), field_def.get("max")
        if number < 0 and (lo is None or lo >= 0):
            raise ApiError(
                400,
                "OUT_OF_RANGE",
                f"字段「{label}」不能为负数（收到 {number:g}）",
                key,
            )
        if hi is not None and number > hi:
            flags.append(f"{key} 超出范围 {lo if lo is not None else 0}~{hi}（实际 {number:g}）")
        elif lo is not None and number < lo:
            flags.append(f"{key} 超出范围 {lo}~{hi if hi is not None else '∞'}（实际 {number:g}）")
        # 整数字段保持 int，避免库里出现 3.0 这种值
        return int(number) if float(number).is_integer() else number

    if ftype in ("single_choice", "multi_choice"):
        options = field_def.get("options") or []
        allowed = {str(o.get("key")) for o in options}
        if ftype == "single_choice":
            if not isinstance(value, str):
                raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要一个选项 key 字符串", key)
            if allowed and value not in allowed:
                flags.append(f"{key} 选项不在表单里：{value}")
            return value
        items = value
        if isinstance(value, str):
            items = [part.strip() for part in value.split(",") if part.strip()]
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要选项 key 数组", key)
        deduped = list(dict.fromkeys(items))
        unknown = [i for i in deduped if allowed and i not in allowed]
        if unknown:
            flags.append(f"{key} 有不在表单里的选项：{', '.join(unknown)}")
        return deduped

    if ftype == "text":
        if not isinstance(value, str):
            raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要文本", key)
        limit = field_def.get("max_length")
        if limit and len(value) > limit:
            flags.append(f"{key} 文本超长（{len(value)}>{limit} 字符）")
        return value

    if ftype == "image":
        # 图片走后端专用接口：这里只接受已上传的相对路径（字符串或数组）
        if isinstance(value, str):
            return [value]
        if isinstance(value, list) and all(isinstance(i, str) for i in value):
            return value
        raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要图片相对路径字符串或数组", key)

    if ftype == "path_list":
        return _validate_path_list(field_def, value, flags)

    if ftype == "tap_dots":
        return _validate_tap_dots(field_def, value, flags)

    raise ApiError(400, "FORM_TYPE_INVALID", f"字段「{label}」的题型 {ftype} 未知", key)


def _validate_path_list(field_def: dict[str, Any], value: Any, flags: list[str]) -> list[list[list[float]]]:
    """path_list = 路径数组；每条路径是点数组。首次写入也允许只给一条路径的点数组。"""
    key = field_def["key"]
    label = field_def.get("label") or key
    if not isinstance(value, list):
        raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要路径数组", key)

    # 形态判定：[[x,y],...] → 一条路径；[[[x,y],...],...] → 多条路径
    if value and all(isinstance(p, (list, tuple)) and len(p) == 2 for p in value):
        raw_paths: list[Any] = [value]
    else:
        raw_paths = value

    paths: list[list[list[float]]] = []
    for idx, raw_path in enumerate(raw_paths):
        if not isinstance(raw_path, (list, tuple)):
            raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」第 {idx + 1} 条路径必须是点数组", key)
        points: list[list[float]] = []
        for point in raw_path:
            parsed = _point(point)
            if parsed is None:
                raise ApiError(
                    400,
                    "OUT_OF_RANGE",
                    f"字段「{label}」第 {idx + 1} 条路径有非法坐标：{point!r}（需 0~1 的 [x,y]）",
                    key,
                )
            points.append([parsed[0], parsed[1]])
        if not points:
            raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」第 {idx + 1} 条路径没有任何点", key)
        max_points = field_def.get("max_points_per_path")
        if max_points and len(points) > max_points:
            flags.append(f"{key} 第 {idx + 1} 条路径点数 {len(points)} 超过 {max_points}")
        paths.append(points)

    if not field_def.get("allow_multiple_paths", False) and len(paths) > 1:
        raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」只允许 1 条路径，收到 {len(paths)} 条", key)
    max_paths = field_def.get("max_paths")
    if max_paths and len(paths) > max_paths:
        raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」最多 {max_paths} 条路径，收到 {len(paths)} 条", key)
    return paths


def _validate_tap_dots(field_def: dict[str, Any], value: Any, flags: list[str]) -> list[list[float]]:
    """tap_dots = **无序点集**（D-088），不排序、不连线，点顺序即录入顺序。"""
    key = field_def["key"]
    label = field_def.get("label") or key
    if not isinstance(value, list):
        raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要点数组", key)
    points: list[list[float]] = []
    for point in value:
        parsed = _point(point)
        if parsed is None:
            raise ApiError(
                400,
                "OUT_OF_RANGE",
                f"字段「{label}」有非法坐标：{point!r}（需 0~1 的 [x,y]）",
                key,
            )
        points.append([parsed[0], parsed[1]])
    max_points = field_def.get("max_points")
    if max_points and len(points) > max_points:
        flags.append(f"{key} 点数 {len(points)} 超过 {max_points}")
    return points


def shallow_merge(old: dict[str, Any], new: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """PATCH 浅合并：new 里显式 null 的 key 被删除（D-084），返回 (合并结果, 实际变化字段)。"""
    merged = dict(old)
    changed: list[str] = []
    for key, value in new.items():
        if value is None:
            if key in merged:
                del merged[key]
                changed.append(key)
        elif merged.get(key) != value:
            merged[key] = value
            changed.append(key)
    return merged, changed
