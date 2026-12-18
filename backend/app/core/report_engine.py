"""报告计算引擎（docs/03 §14.3 / docs/30 §4–§5、D-181）。

把「报告配置」翻译成数值与块结果。本模块不读文件、不写库、不开事务：调用方把
已经过滤好的答卷行（``RowSet``）、字段 bounds 与管理员裁决传进来，引擎只做纯计算，
因此总览/战术简报与编辑器预览共用同一份口径，预览天然只读。

旧口径对照（默认配置必须逐项等价，见 docs/30 §8.1）：

- 均值分母 = 填了该字段且非空的行，无样本 ``null``；
- ``mean`` 舍入 2 位（旧 ``_derived`` 的口径）；``rate`` 舍入 3 位；耐撞分保留 1 位；
- 越界剔除默认开（按 forms.json 的 min/max），旧 0–10 评分换算默认关；
- 内置计算器 ``auto_stability`` / ``collision_score`` / ``interference_score`` /
  ``last60_flower`` 与改造前 ``reports.py`` 的 helper 同口径。
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from statistics import fmean, median
from typing import Any, Mapping, Sequence

from ..db.repo import payload_of
from .report_config import (
    DEFAULT_COLLISION_MAPPING,
    INDEX_TYPES,
    STAT_TYPES,
    visible_blocks,
    visible_columns,
)
from .report_formula import AGGREGATE_FUNCS as _AGGREGATE_FUNCS
from .report_formula import evaluate_formula, parse_formula
from .validation import extract_path_list, extract_points

RATING_SCALE_MAX = 5.0
INTERFERENCE_LEGACY: dict[str, float] = {
    "no_interference": 1.0,
    "no_effect": 2.0,
    "slight": 3.0,
    "heavy": 4.0,
    "blocked": 5.0,
}
SYMPTOM_KEYS = ("yaw", "drop", "tip_over")
RATE_DIGITS = 3
MEAN_DIGITS = 2
COLLISION_DIGITS = 1


# ---------------------------------------------------------------------- 行与视图
def _row_value(row: Any, key: str) -> Any:
    try:
        return row[key]
    except (IndexError, KeyError, TypeError):
        return None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if _is_number(value):
        return float(value) != 0.0
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) > 0
    return bool(value)


def _legacy_rating(value: Any) -> float | None:
    """旧 0–10 评分 ×0.5 并四舍五入到 0.5 档；新记录（≤5）原样（D-095）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number <= RATING_SCALE_MAX:
        return number
    return round(number) / 2


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return repr(value)


@dataclass(frozen=True)
class Sample:
    """一个来源字段在某一行上的非空取值。"""

    key: tuple[str, int]
    value: Any
    row: Any

    @property
    def match_label(self) -> Any:
        return _row_value(self.row, "match_label")

    @property
    def submitter(self) -> Any:
        value = _row_value(self.row, "submitter")
        return value if isinstance(value, str) and value.strip() else None


@dataclass
class RowSet:
    """某支队伍参与计算的答卷行；顺序约定为 ``created_at, id`` 升序（旧 → 新）。"""

    on_field: Sequence[Any] = ()
    off_field: Sequence[Any] = ()

    def for_form(self, form: str) -> Sequence[Any]:
        return self.on_field if form == "on_field" else self.off_field


@dataclass
class TeamView:
    """引擎一次计算所需的全部输入（只读）。"""

    rows: RowSet
    bounds: Mapping[str, Mapping[str, tuple[float | None, float | None]]] = field(default_factory=dict)
    #: on_field 最新裁决：{field_key: value}（tap_dots 的 verdictOverride 用）
    verdicts: Mapping[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------- 取样本
def _bounds_for(view: TeamView, form: str, key: str) -> tuple[float | None, float | None]:
    return (view.bounds.get(form) or {}).get(key, (None, None))


def _out_of_range(view: TeamView, form: str, key: str, value: Any) -> bool:
    if not _is_number(value):
        return False
    lo, hi = _bounds_for(view, form, key)
    if lo is None and hi is None:
        return False
    number = float(value)
    return (lo is not None and number < lo) or (hi is not None and number > hi)


def _samples_in_rows(
    view: TeamView,
    form: str,
    key: str,
    rows: Sequence[Any],
    *,
    offset: int = 0,
    drop: bool = True,
    legacy: bool = False,
) -> list[Sample]:
    """在给定行序列里取某个字段的非空样本；``offset`` 让 ``Sample.key`` 仍指向该表单原始行号。"""
    samples: list[Sample] = []
    for index, row in enumerate(rows):
        payload = payload_of(row)
        if not isinstance(payload, dict) or key not in payload:
            continue
        value = payload[key]
        if _is_empty(value):
            continue
        if legacy:
            value = _legacy_rating(value)
            if value is None:
                continue
        if drop and _out_of_range(view, form, key, value):
            continue
        samples.append(Sample((form, index + offset), value, row))
    return samples


def source_samples(
    view: TeamView,
    source: Mapping[str, Any],
    *,
    drop: bool = True,
    legacy: bool = False,
) -> list[Sample]:
    """按行顺序取某个来源的非空样本；drop=越界剔除，legacy=旧评分换算。"""
    if not isinstance(source, Mapping):
        return []
    form = source.get("form")
    key = source.get("key")
    if form not in ("on_field", "off_field") or not isinstance(key, str):
        return []
    rows = view.rows.for_form(form)
    return _samples_in_rows(view, form, key, rows, drop=drop, legacy=legacy)


def _latest_row_value(view: TeamView, source: Mapping[str, Any]) -> Any:
    """某个来源的「最新一条答卷行」里该字段的原始值；最新行没填/为空 → ``None``。

    ``first_non_empty`` 专用：不回溯更早的答卷行。旧 ``_drivetrain`` 用
    ``latest_field_value`` 只看每张表最新一行（该行没填就换下一个来源，绝不回退到
    更早的 mecanum，见 F1 回归）。字符串按旧 ``_drivetrain`` 口径 strip 后判空。
    """
    if not isinstance(source, Mapping):
        return None
    form = source.get("form")
    key = source.get("key")
    if form not in ("on_field", "off_field") or not isinstance(key, str):
        return None
    rows = view.rows.for_form(form)
    if not rows:
        return None
    payload = payload_of(rows[-1])
    if not isinstance(payload, dict) or key not in payload:
        return None
    value = payload[key]
    if isinstance(value, str):
        value = value.strip()
    if _is_empty(value):
        return None
    return value


def _pick_source(
    processor: Mapping[str, Any], sources: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    alias = processor.get("source")
    if isinstance(alias, str):
        for source in sources:
            if isinstance(source, Mapping) and source.get("id") == alias:
                return source
        return None
    if len(sources) == 1:
        return sources[0]
    return sources[0] if sources else None


def _alias_map(sources: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {
        str(source.get("id")): source
        for source in sources
        if isinstance(source, Mapping) and isinstance(source.get("id"), str)
    }


# ---------------------------------------------------------------------- 标量 processor
def compute_scalar(
    processor: Any,
    sources: Sequence[Mapping[str, Any]],
    view: TeamView,
) -> tuple[Any, int | None]:
    """通用标量 processor → ``(value, n)``。非法/缺来源时返回 ``(None, 0)``。"""
    if not isinstance(processor, Mapping):
        return None, 0
    ptype = processor.get("type")
    sources = [s for s in (sources or []) if isinstance(s, Mapping)]

    if ptype in STAT_TYPES or ptype in INDEX_TYPES:
        source = _pick_source(processor, sources)
        if source is None:
            return None, 0
        drop = processor.get("dropOutOfRange", True)
        legacy = processor.get("legacyRating", False)
        samples = source_samples(view, source, drop=bool(drop), legacy=bool(legacy))
        values = [sample.value for sample in samples]
        if ptype == "count":
            return len(values), len(values)
        if ptype == "count_distinct":
            return len({_canonical(value) for value in values}), len(values)
        if ptype == "latest":
            return (values[-1], 1) if values else (None, 0)
        if ptype == "first":
            return (values[0], 1) if values else (None, 0)
        if ptype == "all":
            return list(values), len(values)
        if ptype == "unique_all":
            seen: set[str] = set()
            unique: list[Any] = []
            for value in values:
                fingerprint = _canonical(value)
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                unique.append(value)
            return unique, len(unique)
        numbers = [float(value) for value in values if _is_number(value)]
        if not numbers:
            return None, 0
        if ptype == "mean":
            return round(fmean(numbers), MEAN_DIGITS), len(numbers)
        if ptype == "sum":
            return sum(numbers), len(numbers)
        if ptype == "min":
            return min(numbers), len(numbers)
        if ptype == "max":
            return max(numbers), len(numbers)
        if ptype == "median":
            return median(numbers), len(numbers)
        return None, 0

    if ptype == "rate":
        source = _pick_source(processor, sources)
        if source is None:
            return None, 0
        samples = _rate_samples(view, source, processor)
        return _rate_value(samples, processor), len(samples)

    if ptype == "first_non_empty":
        # 看每个来源「最新一条答卷行」的原始值，非空即取；否则换下一个来源。
        # 不回退到更早行（旧 _drivetrain 口径：最新行没填就算没有，见 F1 回归）。
        for source in sources:
            value = _latest_row_value(view, source)
            if value is not None:
                return value, 1
        return None, 0

    if ptype == "formula":
        return _compute_formula(processor, sources, view)

    if ptype == "builtin":
        return _compute_builtin(processor, sources, view)

    return None, 0


def _rate_samples(
    view: TeamView,
    source: Mapping[str, Any],
    processor: Mapping[str, Any],
) -> list[Sample]:
    """``rate`` 的样本：先按行窗口截取，再统计非空值。

    - 带 ``window={mode:"latest", count:N}``：先在该来源表单的**全部答卷行**里取最近
      ``count`` 行（此窗口不按字段非空预过滤），再在这 N 行里按非空/布尔/equals 规则
      统计（F2 回归：旧 ``_rate`` 先把 recent 截到最近 5 行再算 ``flower_owned``；
      若先过滤非空再取最近 5 条，会在最近 5 行有空值时回退到更早的非空行，n 变大）。
    - ``window`` 缺省、``mode="all"`` 或 ``count=null``（不限）：不截断，等同旧全量口径。
    """
    if not isinstance(source, Mapping):
        return []
    form = source.get("form")
    key = source.get("key")
    if form not in ("on_field", "off_field") or not isinstance(key, str):
        return []
    rows = view.rows.for_form(form)
    offset = 0
    window = processor.get("window")
    if isinstance(window, Mapping) and window.get("mode") == "latest":
        count = window.get("count")
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            offset = max(len(rows) - count, 0)
            rows = rows[offset:]
    return _samples_in_rows(
        view,
        form,
        key,
        rows,
        offset=offset,
        drop=bool(processor.get("dropOutOfRange", True)),
    )


def _rate_value(samples: list[Sample], processor: Mapping[str, Any]) -> float | None:
    if not samples:
        return None
    if "equals" in processor:
        equals = processor["equals"]
        successes = sum(1 for sample in samples if sample.value == equals)
    else:
        successes = sum(1 for sample in samples if _truthy(sample.value))
    return round(successes / len(samples), RATE_DIGITS)


def _aggregate_aliases(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _AGGREGATE_FUNCS and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Name):
                    names.add(arg.id)
    return names


def _compute_formula(
    processor: Mapping[str, Any],
    sources: Sequence[Mapping[str, Any]],
    view: TeamView,
) -> tuple[Any, int | None]:
    formula = processor.get("formula")
    aliases = _alias_map(sources)
    if not isinstance(formula, str) or not formula.strip():
        return None, 0
    try:
        tree = parse_formula(formula, list(aliases))
    except Exception:
        return None, 0
    alias_samples: dict[str, list[Any]] = {}
    for alias, source in aliases.items():
        alias_samples[alias] = [s.value for s in source_samples(view, source, drop=True)]
    try:
        value = evaluate_formula(tree, alias_samples)
    except Exception:
        return None, 0
    used = _aggregate_aliases(tree)
    if not used:
        return value, None
    return value, min(len(alias_samples.get(alias, [])) for alias in used)


def _compute_builtin(
    processor: Mapping[str, Any],
    sources: Sequence[Mapping[str, Any]],
    view: TeamView,
) -> tuple[Any, int | None]:
    name = processor.get("name")
    by_alias = _alias_map(sources)

    def raw(alias: str) -> list[Sample]:
        source = by_alias.get(alias)
        if source is None:
            return []
        return source_samples(view, source, drop=False, legacy=False)

    if name == "auto_stability":
        park = [s for s in raw("park") if isinstance(s.value, (bool, int, float))]
        balls = {s.key: float(s.value) for s in raw("balls") if _is_number(s.value)}
        attempts = {s.key: float(s.value) for s in raw("attempts") if _is_number(s.value)}
        common = set(balls) & set(attempts)
        shots = sum(attempts[key] for key in common)
        hit_rate = (sum(balls[key] for key in common) / shots) if shots > 0 else None
        park_rate = fmean([1.0 if s.value else 0.0 for s in park]) if park else None
        components = []
        if park_rate is not None:
            components.append((0.5, park_rate))
        if hit_rate is not None:
            components.append((0.5, hit_rate))
        if not components:
            return None, 0
        weight = sum(w for w, _ in components)
        blended = sum(w * v for w, v in components) / weight
        # n 与旧口径一致：只要该行出现过 auto_park 或同时出现 balls/attempts 就计入
        park_key = (by_alias.get("park") or {}).get("key", "auto_park")
        balls_key = (by_alias.get("balls") or {}).get("key", "auto_balls")
        attempts_key = (by_alias.get("attempts") or {}).get("key", "auto_shot_attempts")
        form = (by_alias.get("park") or {}).get("form", "on_field")
        contributing = 0
        for row in view.rows.for_form(form):
            payload = payload_of(row)
            if not isinstance(payload, dict):
                continue
            if park_key in payload or (balls_key in payload and attempts_key in payload):
                contributing += 1
        return float(round(5 * blended)), contributing

    if name == "collision_score":
        mapping = processor.get("mapping")
        if not isinstance(mapping, Mapping):
            mapping = DEFAULT_COLLISION_MAPPING
        samples = raw("collision_effect")
        scores: list[float] = []
        for sample in samples:
            picked = _row_collision_sample(sample.value, mapping)[0]
            if picked is not None:
                scores.append(float(picked))
        if not scores:
            return None, 0
        return round(fmean(scores), COLLISION_DIGITS), len(scores)

    if name == "interference_score":
        score_values = {
            s.key: float(s.value)
            for s in raw("score")
            if _is_number(s.value) and 1 <= float(s.value) <= 5
        }
        legacy_values: dict[tuple[str, int], float] = {}
        for sample in raw("legacy"):
            if isinstance(sample.value, str):
                mapped = INTERFERENCE_LEGACY.get(sample.value.strip())
                if mapped is not None:
                    legacy_values[sample.key] = mapped
        values: list[float] = []
        for key in sorted(set(score_values) | set(legacy_values)):
            if key in score_values:
                values.append(score_values[key])
            else:
                values.append(legacy_values[key])
        if not values:
            return None, 0
        return round(fmean(values), MEAN_DIGITS), len(values)

    if name == "last60_flower":
        equals = processor.get("equals", "flower")
        flags: list[bool] = []
        for sample in raw("score_focus"):
            value = sample.value
            if not isinstance(value, str):
                continue
            flags.append(value.strip() == equals if isinstance(equals, str) else False)
        return (any(flags), len(flags))

    return None, 0


def _row_collision_sample(value: Any, mapping: Mapping[str, Any]) -> tuple[float | None, list[str]]:
    """一行耐撞：返回（最低有效分, 去重后的症状列表）并统计症状。"""
    effects = [value] if isinstance(value, str) else (value if isinstance(value, list) else [])
    symptoms: list[str] = []
    picked: float | None = None
    for item in effects:
        if not isinstance(item, str):
            continue
        key = item.strip()
        if not key:
            continue
        symptoms.append(key)
        score = mapping.get(key)
        if _is_number(score):
            if picked is None or float(score) < picked:
                picked = float(score)
    return picked, symptoms


# ---------------------------------------------------------------------- 列
def compute_column(
    column: Mapping[str, Any],
    view: TeamView,
    fixed: Mapping[str, Any] | None = None,
) -> tuple[Any, int | None]:
    """一列的值与 n。固定列由调用方通过 ``fixed`` 传入（team_key/photo/pick/rp）。"""
    kind = column.get("kind")
    if kind == "metric":
        return compute_scalar(column.get("processor") or {}, column.get("sources") or [], view)
    if fixed is None:
        return None, None
    return fixed.get(kind), None


def compute_metrics(
    report: Mapping[str, Any],
    view: TeamView,
    fixed: Mapping[str, Any] | None = None,
    *,
    visible_only: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """按列配置计算 ``(metrics, metric_n)``（缺省只算可见列）。"""
    columns = visible_columns(report) if visible_only else list(report.get("columns") or [])
    metrics: dict[str, Any] = {}
    metric_n: dict[str, Any] = {}
    for column in columns:
        if not isinstance(column, Mapping):
            continue
        value, n = compute_column(column, view, fixed)
        cid = column.get("id")
        if not isinstance(cid, str):
            continue
        metrics[cid] = value
        metric_n[cid] = n
    return metrics, metric_n


# ---------------------------------------------------------------------- 战术块
def _layer_meta(source: Mapping[str, Any]) -> dict[str, Any]:
    layer: dict[str, Any] = {"source_id": source.get("id")}
    label = source.get("label")
    if isinstance(label, str) and label.strip():
        layer["label"] = label
    color = source.get("color")
    if isinstance(color, str) and color:
        layer["color"] = color
    return layer


def _limit_points(points: list[Any], limit: Any) -> list[Any]:
    if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
        return points[:limit]
    return points


def compute_tap_dots(block: Mapping[str, Any], view: TeamView) -> dict[str, Any]:
    processor = block.get("processor") or {}
    ptype = processor.get("type", "merge_dedup")
    limit = processor.get("limit")
    verdict_override = bool(processor.get("verdictOverride", True))
    layers: list[dict[str, Any]] = []
    total = 0
    for source in block.get("sources") or []:
        if not isinstance(source, Mapping):
            continue
        key = source.get("key")
        base = _layer_meta(source)
        source_layers: list[dict[str, Any]] = []
        if verdict_override and isinstance(key, str) and key in view.verdicts:
            points = _limit_points(extract_points(view.verdicts.get(key)), limit)
            if points:
                layer = dict(base)
                layer.update({"match_label": None, "item_label": "管理员裁决", "points": points})
                source_layers.append(layer)
        elif ptype == "merge_dedup":
            rows = view.rows.for_form(str(source.get("form")))
            collected: list[list[float]] = []
            seen: set[str] = set()
            for row in rows:
                payload = payload_of(row)
                for point in extract_points(payload.get(key)):
                    fingerprint = _canonical(point)
                    if fingerprint in seen:
                        continue
                    seen.add(fingerprint)
                    collected.append(point)
            collected = _limit_points(collected, limit)
            if collected:
                layer = dict(base)
                layer.update({"match_label": None, "item_label": None, "points": collected})
                source_layers.append(layer)
        elif ptype == "latest":
            rows = view.rows.for_form(str(source.get("form")))
            for row in reversed(rows):
                points = extract_points(payload_of(row).get(key))
                if not points:
                    continue
                points = _limit_points(points, limit)
                layer = dict(base)
                layer.update(
                    {
                        "match_label": _row_value(row, "match_label"),
                        "item_label": _row_value(row, "submitter"),
                        "points": points,
                    }
                )
                source_layers.append(layer)
                break
        elif ptype == "all_records":
            rows = view.rows.for_form(str(source.get("form")))
            used = 0
            for row in rows:
                points = extract_points(payload_of(row).get(key))
                if not points:
                    continue
                if isinstance(limit, int) and not isinstance(limit, bool):
                    remaining = limit - used
                    if remaining <= 0:
                        break
                    points = points[:remaining]
                used += len(points)
                layer = dict(base)
                layer.update(
                    {
                        "match_label": _row_value(row, "match_label"),
                        "item_label": _row_value(row, "submitter"),
                        "points": points,
                    }
                )
                source_layers.append(layer)
        for layer in source_layers:
            total += len(layer["points"])
        layers.extend(source_layers)
    return {"kind": "tap_dots", "layers": layers, "total": total}


def _path_item(
    source: Mapping[str, Any],
    points: list[list[float]],
    row: Any,
) -> dict[str, Any]:
    item = _layer_meta(source)
    item.update(
        {
            "match_label": _row_value(row, "match_label"),
            "item_label": _row_value(row, "submitter"),
            "points": points,
        }
    )
    return item


def compute_paths(block: Mapping[str, Any], view: TeamView, *, is_ally: bool = False) -> dict[str, Any]:
    processor = block.get("processor") or {}
    ptype = processor.get("type", "dedup_all")
    limit = processor.get("limit")
    if block.get("allyOnly") and not is_ally:
        return {"kind": "paths", "items": [], "total": 0}
    items: list[dict[str, Any]] = []
    for source in block.get("sources") or []:
        if not isinstance(source, Mapping):
            continue
        key = source.get("key")
        rows = view.rows.for_form(str(source.get("form")))
        if ptype == "dedup_all":
            seen: set[str] = set()
            for row in rows:
                for points in extract_path_list(payload_of(row).get(key)):
                    fingerprint = _canonical(points)
                    if fingerprint in seen:
                        continue
                    seen.add(fingerprint)
                    items.append(_path_item(source, points, row))
        elif ptype == "all":
            for row in rows:
                for points in extract_path_list(payload_of(row).get(key)):
                    items.append(_path_item(source, points, row))
        elif ptype == "latest":
            for row in reversed(rows):
                paths = extract_path_list(payload_of(row).get(key))
                if not paths:
                    continue
                items.append(_path_item(source, paths[-1], row))
                break
    if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
        items = items[:limit]
    return {"kind": "paths", "items": items, "total": len(items)}


def compute_rate_block(block: Mapping[str, Any], view: TeamView) -> dict[str, Any]:
    sources = [s for s in (block.get("sources") or []) if isinstance(s, Mapping)]
    source = sources[0] if sources else None
    processor = block.get("processor") or {}
    if source is None:
        return {"kind": "rate", "value": None, "n": 0, "items": []}
    samples = _rate_samples(view, source, processor)
    n = len(samples)
    if n == 0:
        return {"kind": "rate", "value": None, "n": 0, "items": []}
    value = _rate_value(samples, processor)
    items = [
        {
            "label": sample.submitter or sample.match_label,
            "match_label": sample.match_label,
            "value": sample.value,
        }
        for sample in samples
    ]
    return {"kind": "rate", "value": value, "n": n, "items": items}


def compute_collision_block(block: Mapping[str, Any], view: TeamView) -> dict[str, Any]:
    sources = [s for s in (block.get("sources") or []) if isinstance(s, Mapping)]
    source = sources[0] if sources else None
    processor = block.get("processor") or {}
    mapping = processor.get("mapping")
    if not isinstance(mapping, Mapping):
        mapping = DEFAULT_COLLISION_MAPPING
    limit = processor.get("limit")
    result: dict[str, Any] = {
        "kind": "collision",
        "score": None,
        "n": 0,
        "symptoms": {key: 0 for key in SYMPTOM_KEYS},
        "items": [],
    }
    if source is None:
        return result
    samples = source_samples(view, source, drop=False)
    scores: list[float] = []
    items: list[dict[str, Any]] = []
    for sample in samples:
        picked, effects = _row_collision_sample(sample.value, mapping)
        for effect in effects:
            if effect in result["symptoms"]:
                result["symptoms"][effect] += 1
        if picked is None:
            continue
        scores.append(float(picked))
        items.append(
            {
                "label": sample.submitter or sample.match_label,
                "effects": effects,
            }
        )
    if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
        items = items[:limit]
    result["n"] = len(scores)
    result["score"] = round(fmean(scores), COLLISION_DIGITS) if scores else None
    result["items"] = items
    return result


def compute_block(block: Mapping[str, Any], view: TeamView, *, is_ally: bool = False) -> dict[str, Any]:
    kind = block.get("kind")
    if kind == "tap_dots":
        return compute_tap_dots(block, view)
    if kind == "paths":
        return compute_paths(block, view, is_ally=is_ally)
    if kind == "rate":
        return compute_rate_block(block, view)
    if kind == "collision":
        return compute_collision_block(block, view)
    if kind == "metric":
        value, n = compute_scalar(block.get("processor") or {}, block.get("sources") or [], view)
        return {"kind": "metric", "value": value, "n": n}
    return {"kind": str(kind)}


def compute_blocks(
    report: Mapping[str, Any],
    view: TeamView,
    *,
    is_ally: bool = False,
    visible_only: bool = True,
) -> dict[str, Any]:
    """按配置计算可见块：``{block.id: BlockResult}``。"""
    blocks = visible_blocks(report) if visible_only else list(report.get("blocks") or [])
    result: dict[str, Any] = {}
    for block in blocks:
        if isinstance(block, Mapping) and isinstance(block.get("id"), str):
            result[block["id"]] = compute_block(block, view, is_ally=is_ally)
    return result


__all__ = [
    "RowSet",
    "Sample",
    "TeamView",
    "source_samples",
    "compute_scalar",
    "compute_column",
    "compute_metrics",
    "compute_tap_dots",
    "compute_paths",
    "compute_rate_block",
    "compute_collision_block",
    "compute_block",
    "compute_blocks",
]
