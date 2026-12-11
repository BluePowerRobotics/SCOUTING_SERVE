"""payload 校验（D-009 / D-063 / D-066 / D-088）。

三条铁律：

1. **未知字段**（不在 forms.json 里）→ 400 ``PAYLOAD_UNKNOWN_FIELD``，字段名写进 error.field。
2. **不可能值**（数字字段给负数、给非数字、坐标出 0~1）→ 400 ``OUT_OF_RANGE`` / ``VALIDATION_ERROR``。
3. **可疑值**（超出 forms.json 声明的范围、选项不在 options 里、文本超长）→
   **不拒绝**，返还 ``flag_reason``，由调用方写 ``raw_response.flagged=1``（D-063：宁可标黄也不要丢数据）。

另外：``None`` 与空串都表示「未观察」，POST 时从 payload 里剔除（D-009：绝不写 0/""/false）。

**几何字段的入库形状**（t5 起统一；与 ``docs/04-数据库设计.md`` §4 的契约示例一致）：

- ``path_list`` → ``[{"points": [[x, y], ...]}, ...]``（每条路径一个对象）
- ``tap_dots``  → ``{"points": [[x, y], ...]}``（点集是对象，以后要加落点标记也不用改形状）

校验层同时接受历史的裸点数组形状（``[[x,y],...]`` = 一条路径 / ``[[[x,y],...],...]`` = 多条路径、
tap_dots 的 ``[[x,y],...]``），写库前一律归一化成上面的契约形状。读取侧请用
``extract_path_list`` / ``extract_points``，它们对两种形状都容错。
"""

from __future__ import annotations

import math
import re
from typing import Any

from .config_store import ConfigStore
from .errors import ApiError

# image 字段只认上传接口写出的路径：uploads/<YYYYMM>/<32位hex>[_thumb].jpg
# （与 core/images.py: store_upload 的落盘格式一一对应；D-126）
_IMAGE_REL_PATH_RE = re.compile(r"^uploads/\d{6}/[0-9a-f]{32}(?:_thumb)?\.jpg$")

# docs/04 §13.1 / 契约 §10.2：每题补充文字单条上限（字符数）。
FIELD_NOTE_MAX_LENGTH = 2000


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


def validate_field_notes(
    store: ConfigStore,
    form_type: str,
    field_notes: Any,
    *,
    partial: bool = False,
) -> dict[str, Any]:
    """校验「每题 + 补充文字」（docs/04 §13.1 / 契约 §10.2 §10.3 / D-139）。

    返回可直接浅合并进 ``raw_response.field_notes`` 的 dict：
    ``{key: "文字"}`` 写入；``{key: None}`` 表示删除该 key（PATCH 的显式 null、
    或 POST/PATCH 给了空串）。空串按「删掉」处理，绝不落一个空字符串。

    与 payload 严格分开：不参与任何聚合、排序、CSV 列。
    """
    if field_notes is None:
        return {}
    if not isinstance(field_notes, dict):
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "field_notes 必须是 JSON 对象（字段名 → 补充文字）",
            "field_notes",
        )
    fields = store.fields(form_type)
    clean: dict[str, Any] = {}
    for key, value in field_notes.items():
        if key not in fields:
            raise ApiError(
                400,
                "unknown_field_key",
                f"字段 {key!r} 不在 {form_type} 的字段表里，不能给它加补充文字",
                key,
            )
        if value is None:
            if partial:
                clean[key] = None
            continue
        if not isinstance(value, str):
            raise ApiError(
                400,
                "VALIDATION_ERROR",
                f"字段 {key!r} 的补充文字必须是字符串",
                f"field_notes.{key}",
            )
        text = value.strip()
        if not text:
            clean[key] = None  # 契约 §10.2：空串等同删除
            continue
        if len(text) > FIELD_NOTE_MAX_LENGTH:
            raise ApiError(
                400,
                "note_too_long",
                f"字段 {key!r} 的补充文字 {len(text)} 字，超过上限 {FIELD_NOTE_MAX_LENGTH} 字",
                f"field_notes.{key}",
            )
        clean[key] = text
    return clean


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
        # 图片走后端专用接口：这里只接受已上传的相对路径（字符串或数组）。
        # 部署到公网后这条字段是唯一能往库里塞字符串的自由入口，必须收窄成
        # 上传接口实际写出的格式（core/images.py: store_upload），否则前端
        # 拿到什么就会被当成 <img src> / 外链用。
        paths = value if isinstance(value, list) else [value] if isinstance(value, str) else None
        if paths is None or not all(isinstance(i, str) for i in paths):
            raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」需要图片相对路径字符串或数组", key)
        bad = [p for p in paths if not _IMAGE_REL_PATH_RE.match(p)]
        if bad:
            raise ApiError(
                400,
                "VALIDATION_ERROR",
                f"字段「{label}」的图片路径不合法：{bad[0][:80]}（只能是本站上传接口写出的路径）",
                key,
            )
        return paths

    if ftype == "path_list":
        return _validate_path_list(field_def, value, flags)

    if ftype == "tap_dots":
        return _validate_tap_dots(field_def, value, flags)

    raise ApiError(400, "FORM_TYPE_INVALID", f"字段「{label}」的题型 {ftype} 未知", key)


def _is_point_pair(value: Any) -> bool:
    """判断「一个坐标点」：长度为 2、两个分量都是数字。

    不能只看长度 2：``[[x,y], [x,y]]`` 既可能是「一条含 2 个点的路径」，
    也可能是「两条各含 1 个点的路径」。这里要求分量是数字，避免把嵌套数组误判成点。
    """
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value)
    )


def _parse_points(raw_points: Any, label: str, key: str, path_no: int | None = None) -> list[list[float]]:
    """逐点校验并把坐标归一化成 ``[[x,y],...]``；坐标越界直接 400，不静默修值。"""
    where = f"第 {path_no} 条路径" if path_no is not None else ""
    points: list[list[float]] = []
    for point in raw_points:
        parsed = _point(point)
        if parsed is None:
            raise ApiError(
                400,
                "OUT_OF_RANGE",
                f"字段「{label}」{where}有非法坐标：{point!r}（需 0~1 的 [x,y]）",
                key,
            )
        points.append([parsed[0], parsed[1]])
    return points


def _validate_path_list(
    field_def: dict[str, Any], value: Any, flags: list[str]
) -> list[dict[str, list[list[float]]]]:
    """path_list = 路径数组；入库恒为 ``[{"points": [[x,y],...]}, ...]``。

    契约/前端发送形状是 ``[{"points":[...]}]``（docs/04 §4、frontend/src/lib/fields.ts）；
    同时兼容历史裸点数组 ``[[x,y],...]``（一条路径）与 ``[[[x,y],...],...]``（多条路径）。
    """
    key = field_def["key"]
    label = field_def.get("label") or key
    if not isinstance(value, list):
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"字段「{label}」需要路径数组（[{{\"points\": [[x,y], ...]}}]）",
            key,
        )
    if not value:
        return []

    # 形态判定：整份 value 就是一串点 → 一条路径的裸数组；否则按「路径条目」逐个判断
    if all(_is_point_pair(item) for item in value):
        raw_paths: list[Any] = [value]
    else:
        raw_paths = list(value)

    paths: list[dict[str, list[list[float]]]] = []
    for idx, raw_path in enumerate(raw_paths):
        if isinstance(raw_path, dict):
            if "points" not in raw_path:
                raise ApiError(
                    400,
                    "VALIDATION_ERROR",
                    f"字段「{label}」第 {idx + 1} 条路径缺少 points（需 {{\"points\": [[x,y], ...]}}）",
                    key,
                )
            raw_points = raw_path["points"]
            if not isinstance(raw_points, (list, tuple)):
                raise ApiError(
                    400, "VALIDATION_ERROR", f"字段「{label}」第 {idx + 1} 条路径的 points 必须是点数组", key
                )
        elif isinstance(raw_path, (list, tuple)):
            raw_points = raw_path
        else:
            raise ApiError(
                400,
                "VALIDATION_ERROR",
                f"字段「{label}」第 {idx + 1} 条路径必须是点数组或 {{\"points\": [...]}} 对象",
                key,
            )

        points = _parse_points(raw_points, label, key, idx + 1)
        if not points:
            raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」第 {idx + 1} 条路径没有任何点", key)
        max_points = field_def.get("max_points_per_path")
        if max_points and len(points) > max_points:
            flags.append(f"{key} 第 {idx + 1} 条路径点数 {len(points)} 超过 {max_points}")
        paths.append({"points": points})

    if not field_def.get("allow_multiple_paths", False) and len(paths) > 1:
        raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」只允许 1 条路径，收到 {len(paths)} 条", key)
    max_paths = field_def.get("max_paths")
    if max_paths and len(paths) > max_paths:
        raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」最多 {max_paths} 条路径，收到 {len(paths)} 条", key)
    return paths


def _validate_tap_dots(field_def: dict[str, Any], value: Any, flags: list[str]) -> dict[str, list[list[float]]]:
    """tap_dots = **无序点集**（D-088），不排序、不连线，点顺序即录入顺序。

    入库恒为 ``{"points": [[x,y],...]}``；契约/前端形状 ``{"points":[...]}`` 与历史裸点数组都接受。
    """
    key = field_def["key"]
    label = field_def.get("label") or key
    if isinstance(value, dict):
        if "points" not in value:
            raise ApiError(
                400, "VALIDATION_ERROR", f"字段「{label}」需要 {{\"points\": [[x,y], ...]}}", key
            )
        raw_points = value["points"]
        if not isinstance(raw_points, (list, tuple)):
            raise ApiError(400, "VALIDATION_ERROR", f"字段「{label}」的 points 必须是点数组", key)
    elif isinstance(value, (list, tuple)):
        raw_points = value
    else:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"字段「{label}」需要点集 {{\"points\": [[x,y], ...]}} 或点数组",
            key,
        )

    points = _parse_points(raw_points, label, key)
    max_points = field_def.get("max_points")
    if max_points and len(points) > max_points:
        flags.append(f"{key} 点数 {len(points)} 超过 {max_points}")
    return {"points": points}


def extract_path_list(value: Any) -> list[list[list[float]]]:
    """读取侧：把任意历史形状的 path_list 还原成 ``[[[x,y],...],...]``（坏数据跳过，不抛错）。"""
    if not isinstance(value, (list, tuple)) or not value:
        return []
    entries: list[Any] = [value] if all(_is_point_pair(item) for item in value) else list(value)
    paths: list[list[list[float]]] = []
    for entry in entries:
        raw_points = entry.get("points") if isinstance(entry, dict) else entry
        if not isinstance(raw_points, (list, tuple)):
            continue
        points: list[list[float]] = []
        ok = True
        for point in raw_points:
            parsed = _point(point)
            if parsed is None:
                ok = False
                break
            points.append([parsed[0], parsed[1]])
        if ok and points:
            paths.append(points)
    return paths


def extract_points(value: Any) -> list[list[float]]:
    """读取侧：把任意历史形状的 tap_dots 还原成 ``[[x,y],...]``（坏数据返回空列表）。"""
    if isinstance(value, dict):
        value = value.get("points")
    if not isinstance(value, (list, tuple)):
        return []
    points: list[list[float]] = []
    for point in value:
        parsed = _point(point)
        if parsed is None:
            return []
        points.append([parsed[0], parsed[1]])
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
