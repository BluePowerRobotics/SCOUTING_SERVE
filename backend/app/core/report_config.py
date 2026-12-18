"""报告配置校验、差异与警告（docs/03 §14.2 / §14.3 / §14.7，D-181/D-182）。

只做纯函数：不读写磁盘。ReportStore 与编辑器接口共用这里的规则。
"""

from __future__ import annotations

import copy
import json
import math
import re
from typing import Any

from .report_formula import validate_formula

REPORT_TYPES = ("overview", "tactic")

ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ID_MAX_LEN = 64
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

OVERVIEW_COLUMN_KINDS = ("team_key", "photo", "pick", "rp", "metric")
FIXED_COLUMN_KINDS = ("team_key", "photo", "pick", "rp")
TACTIC_BLOCK_KINDS = ("tap_dots", "paths", "rate", "collision", "metric")
TACTIC_KINDS = TACTIC_BLOCK_KINDS
REPORT_FORMATS = ("number", "percent", "score", "boolean", "text")

SCALAR_PROCESSOR_TYPES = (
    "mean",
    "sum",
    "min",
    "max",
    "median",
    "count",
    "count_distinct",
    "rate",
    "latest",
    "first",
    "all",
    "unique_all",
    "first_non_empty",
    "formula",
    "builtin",
)
STAT_TYPES = ("mean", "sum", "min", "max", "median")
INDEX_TYPES = ("count", "count_distinct", "latest", "first", "all", "unique_all")
BUILTIN_NAMES = ("auto_stability", "collision_score", "interference_score", "last60_flower")
BUILTIN_REQUIRED_ALIASES = {
    "auto_stability": ("park", "balls", "attempts"),
    "collision_score": ("collision_effect",),
    "interference_score": ("score", "legacy"),
    "last60_flower": ("score_focus",),
}

TAP_DOTS_TYPES = ("merge_dedup", "all_records", "latest")
PATHS_TYPES = ("dedup_all", "all", "latest")

DEFAULT_COLLISION_MAPPING = {"tip_over": 1, "drop": 2, "yaw": 2, "fine": 4}
COLLISION_MAPPING_KEYS = ("tip_over", "drop", "yaw", "fine")
DEFAULT_TACTIC_SETTINGS = {"conflicts_limit": 10, "summaries_limit": 10, "photos_limit": 6}
SETTINGS_KEYS = ("conflicts_limit", "summaries_limit", "photos_limit")

MAX_SOURCES = 20
MAX_LIMIT = 10000
MAX_LABEL_LEN = 60
MAX_NOTE_LEN = 500

_COLUMN_KEYS = {"id", "label", "kind", "visible", "format", "show_n", "note", "sources", "processor"}
_FIXED_COLUMN_KEYS = {"id", "label", "kind", "visible", "note"}
_BLOCK_KEYS = {"id", "kind", "title", "visible", "note", "sources", "processor", "allyOnly", "format", "show_n"}
_SOURCE_KEYS = {"id", "form", "key", "label", "color"}


def canon(value: Any) -> str:
    """稳定序列化（对象 key 排序、数组保序），用于深比较。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def same_definition(a: Any, b: Any) -> bool:
    return canon(a) == canon(b)


# ------------------------------------------------------------------ 基础校验


def _is_nonempty_str(value: Any, max_len: int | None = None) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    if max_len is not None and len(value) > max_len:
        return False
    return True


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_id(value: Any, where: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not value or len(value) > ID_MAX_LEN or not ID_RE.match(value):
        errors.append(f"{where}: id 必须匹配 ^[a-z][a-z0-9_]*$ 且长度 ≤ {ID_MAX_LEN}（当前 {value!r}）")
        return False
    return True


def _check_limit(value: Any, where: str, errors: list[str], *, label: str = "limit") -> None:
    if value is None:
        return
    if not _is_int(value) or value < 1 or value > MAX_LIMIT:
        errors.append(f"{where}: {label} 必须为 null（不限）或 1–{MAX_LIMIT} 的整数（当前 {value!r}）")


def _check_bool(value: Any, where: str, field: str, errors: list[str]) -> None:
    if not isinstance(value, bool):
        errors.append(f"{where}: {field} 必须为布尔值（当前 {value!r}）")


def _check_note(value: Any, where: str, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, str) or len(value) > MAX_NOTE_LEN:
        errors.append(f"{where}: note 必须为字符串且 ≤ {MAX_NOTE_LEN} 字")


def _check_unknown_keys(obj: dict[str, Any], allowed: set[str], where: str, errors: list[str]) -> None:
    for key in obj:
        if key not in allowed:
            errors.append(f"{where}: 未知字段 {key}")


def _validate_label(value: Any, where: str, field: str, errors: list[str]) -> None:
    if not _is_nonempty_str(value, MAX_LABEL_LEN):
        errors.append(f"{where}: {field} 必须为非空字符串且 ≤ {MAX_LABEL_LEN} 字")


def _validate_mapping(value: Any, where: str, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append(f"{where}: mapping 必须为对象")
        return
    for key, score in value.items():
        if key not in COLLISION_MAPPING_KEYS:
            errors.append(f"{where}: mapping 含未知症状键 {key}")
            continue
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)):
            errors.append(f"{where}: mapping.{key} 必须为数字（当前 {score!r}）")


def _validate_window(value: Any, where: str, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append(f"{where}: window 必须为对象或 null")
        return
    for key in value:
        if key not in {"mode", "count"}:
            errors.append(f"{where}: window 未知字段 {key}")
    mode = value.get("mode")
    if mode not in ("all", "latest"):
        errors.append(f"{where}: window.mode 必须为 all 或 latest（当前 {mode!r}）")
    _check_limit(value.get("count"), where, errors, label="window.count")


def _validate_sources(value: Any, where: str, errors: list[str], *, min_count: int, max_count: int = MAX_SOURCES) -> list[str]:
    """校验 sources；返回合法的来源 id 列表（别名）。"""
    if not isinstance(value, list):
        errors.append(f"{where}: sources 必须为数组")
        return []
    if len(value) < min_count or len(value) > max_count:
        errors.append(f"{where}: sources 数量必须在 {min_count}–{max_count} 之间（当前 {len(value)}）")
    aliases: list[str] = []
    for index, source in enumerate(value):
        item_where = f"{where}.sources[{index}]"
        if not isinstance(source, dict):
            errors.append(f"{item_where}: 必须为对象")
            continue
        _check_unknown_keys(source, _SOURCE_KEYS, item_where, errors)
        sid = source.get("id")
        if _check_id(sid, item_where, errors):
            if sid in aliases:
                errors.append(f"{item_where}: 来源 id {sid} 在同一列表内重复")
            else:
                aliases.append(sid)
        if source.get("form") not in ("on_field", "off_field"):
            errors.append(f"{item_where}: form 必须为 on_field 或 off_field（当前 {source.get('form')!r}）")
        key = source.get("key")
        if not isinstance(key, str) or not key or len(key) > ID_MAX_LEN or not ID_RE.match(key):
            errors.append(f"{item_where}: key 必须匹配 ^[a-z][a-z0-9_]*$（当前 {key!r}）")
        if "label" in source and source["label"] is not None:
            _validate_label(source["label"], item_where, "label", errors)
        if "color" in source and source["color"] is not None:
            color = source["color"]
            if not isinstance(color, str) or not COLOR_RE.match(color):
                errors.append(f"{item_where}: color 必须为 #RRGGBB（当前 {color!r}）")
    return aliases


# ------------------------------------------------------------------ 标量 processor


def validate_scalar_processor(processor: Any, aliases: list[str], where: str, errors: list[str]) -> None:
    """通用标量 processor（overview metric 列 / tactic metric 块 / formula / builtin）。"""
    if not isinstance(processor, dict):
        errors.append(f"{where}: 缺少 processor（必须为对象）")
        return
    ptype = processor.get("type")
    if ptype not in SCALAR_PROCESSOR_TYPES:
        errors.append(f"{where}: 未知 processor 类型 {ptype!r}")
        return

    alias_set = set(aliases)

    def check_source_key(allowed: bool) -> None:
        source = processor.get("source")
        if not allowed:
            if "source" in processor and source is not None:
                errors.append(f"{where}: {ptype} 不支持 source 选项")
            return
        if source is None:
            if len(aliases) > 1:
                errors.append(f"{where}: 多来源时必须用 source 指定一个来源别名")
            return
        if not isinstance(source, str) or source not in alias_set:
            errors.append(f"{where}: source 引用了未知来源别名 {source!r}")

    def check_common_options(keys: set[str]) -> None:
        for key in processor:
            if key not in keys:
                errors.append(f"{where}: 未知字段 {key}")
        if "dropOutOfRange" in processor:
            _check_bool(processor["dropOutOfRange"], where, "dropOutOfRange", errors)
        if "legacyRating" in processor:
            _check_bool(processor["legacyRating"], where, "legacyRating", errors)

    if ptype in STAT_TYPES or ptype in INDEX_TYPES:
        check_source_key(True)
        check_common_options({"type", "source", "dropOutOfRange", "legacyRating"})
        return
    if ptype == "rate":
        check_source_key(True)
        check_common_options({"type", "source", "window", "equals", "dropOutOfRange"})
        if "window" in processor:
            _validate_window(processor["window"], where, errors)
        return
    if ptype == "first_non_empty":
        check_source_key(False)
        check_common_options({"type"})
        return
    if ptype == "formula":
        check_common_options({"type", "formula"})
        formula = processor.get("formula")
        if not isinstance(formula, str):
            errors.append(f"{where}: formula 必须为字符串")
        else:
            if not formula.strip():
                errors.append(f"{where}: 公式不能为空")
            else:
                for message in validate_formula(formula, aliases):
                    errors.append(f"{where}: {message}")
        return
    if ptype == "builtin":
        name = processor.get("name")
        if name not in BUILTIN_NAMES:
            errors.append(f"{where}: 未知内置计算器 name {name!r}")
            return
        allowed = {"type", "name"}
        if name == "collision_score":
            allowed.add("mapping")
            if "mapping" in processor:
                _validate_mapping(processor["mapping"], where, errors)
        if name == "last60_flower":
            allowed.add("equals")
        check_common_options(allowed)
        for alias in BUILTIN_REQUIRED_ALIASES[name]:
            if alias not in alias_set:
                errors.append(f"{where}: 内置计算器 {name} 缺少来源别名 {alias}（请把某个 sources[].id 设为 {alias}）")
        return


# ------------------------------------------------------------------ 列 / 块


def _validate_column(column: Any, index: int, errors: list[str]) -> str | None:
    where = f"overview.columns[{index}]"
    if not isinstance(column, dict):
        errors.append(f"{where}: 列必须为对象")
        return None
    kind = column.get("kind")
    cid = column.get("id")
    if isinstance(cid, str):
        where = f"overview.columns[{index}]（{cid}）"

    if kind not in OVERVIEW_COLUMN_KINDS:
        errors.append(f"{where}: kind 必须为 {'/'.join(OVERVIEW_COLUMN_KINDS)} 之一（当前 {kind!r}）")
        return cid if isinstance(cid, str) else None

    if kind in FIXED_COLUMN_KINDS:
        _check_unknown_keys(column, _FIXED_COLUMN_KEYS, where, errors)
        for field in ("sources", "processor"):
            if field in column:
                errors.append(f"{where}: 固定列（{kind}）不允许配置 {field}")
    else:
        _check_unknown_keys(column, _COLUMN_KEYS, where, errors)

    if _check_id(cid, where, errors):
        pass
    _validate_label(column.get("label"), where, "label", errors)
    if "visible" in column:
        _check_bool(column["visible"], where, "visible", errors)
    if "note" in column:
        _check_note(column["note"], where, errors)

    if kind == "metric":
        fmt = column.get("format", "number")
        if fmt not in REPORT_FORMATS:
            errors.append(f"{where}: format 必须为 {'/'.join(REPORT_FORMATS)} 之一（当前 {fmt!r}）")
        if "show_n" in column:
            _check_bool(column["show_n"], where, "show_n", errors)
        aliases = _validate_sources(column.get("sources", []), where, errors, min_count=0)
        validate_scalar_processor(column.get("processor"), aliases, where, errors)
    return cid if isinstance(cid, str) else None


def validate_overview_report(report: Any) -> list[str]:
    """校验 overview 报告定义 `{columns:[...]}`。返回错误列表（空 = 通过）。"""
    errors: list[str] = []
    if not isinstance(report, dict):
        return ["overview 报告定义必须为对象"]
    for key in report:
        if key != "columns":
            errors.append(f"overview: 未知字段 {key}")
    columns = report.get("columns")
    if not isinstance(columns, list):
        errors.append("overview.columns 必须为数组")
        return errors
    if len(columns) < 1:
        errors.append("overview.columns 至少需要 1 列")
        return errors
    ids: list[str] = []
    team_key_count = 0
    for index, column in enumerate(columns):
        cid = _validate_column(column, index, errors)
        if cid is not None:
            if cid in ids:
                errors.append(f"overview.columns[{index}]: 列 id {cid} 重复")
            else:
                ids.append(cid)
        if isinstance(column, dict) and column.get("kind") == "team_key":
            team_key_count += 1
            if column.get("visible") is False:
                errors.append(f"overview.columns[{index}]: kind=team_key 的列不可隐藏（visible 不得为 false）")
    if team_key_count != 1:
        errors.append(f"overview.columns 必须恰好包含 1 个 kind=\"team_key\" 的列（当前 {team_key_count} 个）")
    return errors


def _validate_tactic_processor(kind: str, processor: Any, aliases: list[str], where: str, errors: list[str]) -> None:
    if not isinstance(processor, dict):
        errors.append(f"{where}: 缺少 processor（必须为对象）")
        return
    ptype = processor.get("type")

    def common(allowed: set[str]) -> None:
        for key in processor:
            if key not in allowed:
                errors.append(f"{where}: 未知字段 {key}")

    if kind == "tap_dots":
        common({"type", "limit", "verdictOverride"})
        if ptype not in TAP_DOTS_TYPES:
            errors.append(f"{where}: tap_dots 的 processor.type 必须为 {'/'.join(TAP_DOTS_TYPES)}（当前 {ptype!r}）")
        _check_limit(processor.get("limit"), where, errors)
        if "verdictOverride" in processor:
            _check_bool(processor["verdictOverride"], where, "verdictOverride", errors)
        return
    if kind == "paths":
        common({"type", "limit"})
        if ptype not in PATHS_TYPES:
            errors.append(f"{where}: paths 的 processor.type 必须为 {'/'.join(PATHS_TYPES)}（当前 {ptype!r}）")
        _check_limit(processor.get("limit"), where, errors)
        return
    if kind == "rate":
        common({"type", "window", "equals", "dropOutOfRange"})
        if ptype != "rate":
            errors.append(f"{where}: rate 块的 processor.type 必须为 rate（当前 {ptype!r}）")
        if "window" in processor:
            _validate_window(processor["window"], where, errors)
        if "dropOutOfRange" in processor:
            _check_bool(processor["dropOutOfRange"], where, "dropOutOfRange", errors)
        return
    if kind == "collision":
        common({"type", "mapping", "limit"})
        if ptype != "collision_score":
            errors.append(f"{where}: collision 块的 processor.type 必须为 collision_score（当前 {ptype!r}）")
        if "mapping" in processor:
            _validate_mapping(processor["mapping"], where, errors)
        _check_limit(processor.get("limit"), where, errors)
        return
    if kind == "metric":
        validate_scalar_processor(processor, aliases, where, errors)
        return
    # 未知 kind 已在外层报错


def _validate_block(block: Any, index: int, errors: list[str]) -> str | None:
    where = f"tactic.blocks[{index}]"
    if not isinstance(block, dict):
        errors.append(f"{where}: 块必须为对象")
        return None
    kind = block.get("kind")
    bid = block.get("id")
    if isinstance(bid, str):
        where = f"tactic.blocks[{index}]（{bid}）"
    if kind not in TACTIC_BLOCK_KINDS:
        errors.append(f"{where}: kind 必须为 {'/'.join(TACTIC_BLOCK_KINDS)} 之一（当前 {kind!r}）")
        return bid if isinstance(bid, str) else None

    allowed = set(_BLOCK_KEYS)
    if kind != "paths":
        allowed.discard("allyOnly")
    if kind != "metric":
        allowed.discard("format")
        allowed.discard("show_n")
    _check_unknown_keys(block, allowed, where, errors)

    if _check_id(bid, where, errors):
        pass
    _validate_label(block.get("title"), where, "title", errors)
    if "visible" in block:
        _check_bool(block["visible"], where, "visible", errors)
    if "note" in block:
        _check_note(block["note"], where, errors)

    if kind == "tap_dots":
        min_sources = 1
    elif kind == "paths":
        min_sources = 1
    elif kind in ("rate", "collision"):
        min_sources = 1
    else:  # metric
        min_sources = 0
    aliases = _validate_sources(block.get("sources", []), where, errors, min_count=min_sources)
    source_count = len(block.get("sources", [])) if isinstance(block.get("sources"), list) else -1
    if kind in ("rate", "collision") and source_count != 1:
        errors.append(f"{where}: {kind} 块的 sources 必须恰好 1 项（当前 {source_count}）")
    if kind == "paths" and "allyOnly" in block:
        _check_bool(block["allyOnly"], where, "allyOnly", errors)
    if kind == "metric":
        fmt = block.get("format", "number")
        if fmt not in REPORT_FORMATS:
            errors.append(f"{where}: format 必须为 {'/'.join(REPORT_FORMATS)} 之一（当前 {fmt!r}）")
        if "show_n" in block:
            _check_bool(block["show_n"], where, "show_n", errors)
    _validate_tactic_processor(kind, block.get("processor"), aliases, where, errors)
    return bid if isinstance(bid, str) else None


def validate_tactic_report(report: Any) -> list[str]:
    """校验 tactic 报告定义 `{blocks:[...], settings?}`。"""
    errors: list[str] = []
    if not isinstance(report, dict):
        return ["tactic 报告定义必须为对象"]
    for key in report:
        if key not in {"blocks", "settings"}:
            errors.append(f"tactic: 未知字段 {key}")
    blocks = report.get("blocks")
    if not isinstance(blocks, list):
        errors.append("tactic.blocks 必须为数组")
        blocks = []
    ids: list[str] = []
    for index, block in enumerate(blocks):
        bid = _validate_block(block, index, errors)
        if bid is not None:
            if bid in ids:
                errors.append(f"tactic.blocks[{index}]: 块 id {bid} 重复")
            else:
                ids.append(bid)
    settings = report.get("settings")
    if settings is not None:
        if not isinstance(settings, dict):
            errors.append("tactic.settings 必须为对象")
        else:
            for key in settings:
                if key not in SETTINGS_KEYS:
                    errors.append(f"tactic.settings: 未知字段 {key}")
            for key in SETTINGS_KEYS:
                if key in settings:
                    _check_limit(settings[key], "tactic.settings", errors, label=key)
    return errors


def validate_report_definition(report_type: str, report: Any) -> list[str]:
    if report_type == "overview":
        return validate_overview_report(report)
    if report_type == "tactic":
        return validate_tactic_report(report)
    return [f"未知报告类型 {report_type!r}（只支持 overview/tactic）"]


def validate_reports_doc(doc: Any) -> list[str]:
    """校验完整的 reports.json 文档；返回错误列表（空 = 通过）。"""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["reports.json 顶层必须为对象"]
    report_ver = doc.get("report_ver")
    if not isinstance(report_ver, str) or not report_ver.strip():
        errors.append("report_ver 必须为非空字符串")
    reports = doc.get("reports")
    if not isinstance(reports, dict):
        errors.append("reports 必须为对象且同时含 overview 与 tactic")
        return errors
    for report_type in REPORT_TYPES:
        if report_type not in reports:
            errors.append(f"reports 缺少 {report_type}")
            continue
        for message in validate_report_definition(report_type, reports[report_type]):
            errors.append(f"reports.{report_type}: {message}")
    return errors


# ------------------------------------------------------------------ 归一化辅助（引擎用）


def visible_columns(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in (report.get("columns") or []) if c.get("visible", True) is not False]


def visible_blocks(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [b for b in (report.get("blocks") or []) if b.get("visible", True) is not False]


def tactic_settings(report: dict[str, Any] | None) -> dict[str, int | None]:
    """合并缺省值：10/10/6；缺省键用默认，显式 null 保留为不限。"""
    raw = (report or {}).get("settings") or {}
    result: dict[str, int | None] = {}
    for key in SETTINGS_KEYS:
        if key in raw:
            result[key] = raw[key]
        else:
            result[key] = DEFAULT_TACTIC_SETTINGS[key]
    return result


def report_item_count(report_type: str, report: dict[str, Any]) -> int:
    if report_type == "overview":
        others = report.get("columns") or []
    else:
        others = report.get("blocks") or []
    return len(others) if isinstance(others, list) else 0


def diff_reports(report_type: str, old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """同步前→同步后：返回 (added_ids, removed_ids, changed_ids)，顺序稳定。"""
    key = "columns" if report_type == "overview" else "blocks"
    old_items = {item["id"]: item for item in (old.get(key) or []) if isinstance(item, dict) and "id" in item}
    new_items = {item["id"]: item for item in (new.get(key) or []) if isinstance(item, dict) and "id" in item}
    added = [item_id for item_id in new_items if item_id not in old_items]
    removed = [item_id for item_id in old_items if item_id not in new_items]
    changed = [
        item_id
        for item_id in new_items
        if item_id in old_items and not same_definition(old_items[item_id], new_items[item_id])
    ]
    return added, removed, changed


def collect_warnings(report_type: str, report: dict[str, Any], forms_store: Any) -> list[str]:
    """来源 key 不在当前 forms.json 字段集合中的警告（去重、保序）。"""
    warnings: list[str] = []
    seen: set[str] = set()

    def check_sources(sources: Any) -> None:
        if not isinstance(sources, list):
            return
        for source in sources:
            if not isinstance(source, dict):
                continue
            form = source.get("form")
            key = source.get("key")
            if form not in ("on_field", "off_field") or not isinstance(key, str):
                continue
            try:
                fields = forms_store.fields(form) if forms_store is not None else {}
            except Exception:  # noqa: BLE001 - 配置存储异常不应让警告函数崩
                fields = {}
            if key not in fields:
                message = f"数据来源 key {key} 不在当前表单配置中，报告中将为空"
                if message not in seen:
                    seen.add(message)
                    warnings.append(message)

    if report_type == "overview":
        for column in report.get("columns") or []:
            if isinstance(column, dict):
                check_sources(column.get("sources"))
    else:
        for block in report.get("blocks") or []:
            if isinstance(block, dict):
                check_sources(block.get("sources"))
    return warnings


def deep_copy(value: Any) -> Any:
    return copy.deepcopy(value)
