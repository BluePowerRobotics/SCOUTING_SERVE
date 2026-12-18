"""报告编辑器默认配置（docs/03 §14、docs/30、D-182）。

``backend/config/reports.json`` 缺失时使用这里的**内置默认**；仓库里的
``reports.json`` 就是本模块 ``build_default_reports_doc()`` 的落盘版本，
两者逐项等价（测试会比对）。

默认配置必须复刻改造前 ``app/api/reports.py`` 的硬编码口径：
16 个总览列、6 个战术块，列 id / 块 id 见 docs/30 §6。
"""

from __future__ import annotations

import copy
from typing import Any

DEFAULT_REPORT_VER = "1.0.0"

#: 默认总览 16 列的显示顺序（与旧 OVERVIEW_COLUMNS 逐项对应）
DEFAULT_OVERVIEW_LABELS = (
    "队号",
    "照片",
    "底盘类型",
    "自动稳定",
    "循环数",
    "末60s花区",
    "小球命中率",
    "大球命中率",
    "总命中率",
    "耐撞(1-5)",
    "防守强度(1-5)",
    "速度印象(1-5)",
    "RP贡献",
    "建议选盟",
    "近端命中",
    "远端命中",
)

#: 默认战术 6 块 id（顺序即展示顺序）
DEFAULT_TACTIC_BLOCK_IDS = (
    "hot_zones",
    "flower",
    "collision",
    "defense_points",
    "teleop_paths",
    "auto_paths",
)

#: 战术固定附加块的默认展示上限（D-183）
DEFAULT_TACTIC_SETTINGS: dict[str, Any] = {
    "conflicts_limit": 10,
    "summaries_limit": 10,
    "photos_limit": 6,
}


def _src(id: str, form: str, key: str, label: str | None = None, color: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"id": id, "form": form, "key": key}
    if label is not None:
        item["label"] = label
    if color is not None:
        item["color"] = color
    return item


def _default_columns() -> list[dict[str, Any]]:
    return [
        {"id": "team_key", "label": "队号", "kind": "team_key", "visible": True},
        {"id": "photo", "label": "照片", "kind": "photo", "visible": True},
        {
            "id": "drivetrain",
            "label": "底盘类型",
            "kind": "metric",
            "visible": True,
            "format": "text",
            "show_n": False,
            "sources": [
                _src("off_drivetrain", "off_field", "drivetrain", "场下"),
                _src("on_drivetrain", "on_field", "drivetrain", "场上"),
            ],
            "processor": {"type": "first_non_empty"},
        },
        {
            "id": "auto_stability",
            "label": "自动稳定",
            "kind": "metric",
            "visible": True,
            "format": "score",
            "show_n": True,
            "sources": [
                _src("park", "on_field", "auto_park", "自动泊车"),
                _src("balls", "on_field", "auto_balls", "自动球数"),
                _src("attempts", "on_field", "auto_shot_attempts", "自动尝试数"),
            ],
            "processor": {"type": "builtin", "name": "auto_stability"},
        },
        {
            "id": "avg_teleop_cycles",
            "label": "循环数",
            "kind": "metric",
            "visible": True,
            "format": "number",
            "show_n": True,
            "sources": [_src("cycles", "on_field", "teleop_cycles")],
            "processor": {"type": "mean", "source": "cycles", "dropOutOfRange": True},
        },
        {
            "id": "last60_flower",
            "label": "末60s花区",
            "kind": "metric",
            "visible": True,
            "format": "boolean",
            "show_n": False,
            "sources": [_src("score_focus", "on_field", "score_focus")],
            "processor": {"type": "builtin", "name": "last60_flower"},
        },
        {
            "id": "avg_pollen_accuracy",
            "label": "小球命中率",
            "kind": "metric",
            "visible": True,
            "format": "percent",
            "show_n": True,
            "sources": [_src("pollen_accuracy", "on_field", "pollen_accuracy")],
            "processor": {"type": "mean", "source": "pollen_accuracy", "dropOutOfRange": True},
        },
        {
            "id": "avg_nectar_accuracy",
            "label": "大球命中率",
            "kind": "metric",
            "visible": True,
            "format": "percent",
            "show_n": True,
            "sources": [_src("nectar_accuracy", "on_field", "nectar_accuracy")],
            "processor": {"type": "mean", "source": "nectar_accuracy", "dropOutOfRange": True},
        },
        {
            "id": "avg_total_accuracy",
            "label": "总命中率",
            "kind": "metric",
            "visible": True,
            "format": "percent",
            "show_n": True,
            "sources": [_src("total_accuracy", "on_field", "total_accuracy")],
            "processor": {"type": "mean", "source": "total_accuracy", "dropOutOfRange": True},
        },
        {
            "id": "collision_score",
            "label": "耐撞(1-5)",
            "kind": "metric",
            "visible": True,
            "format": "score",
            "show_n": True,
            "sources": [_src("collision_effect", "on_field", "collision_effect")],
            "processor": {"type": "builtin", "name": "collision_score"},
        },
        {
            "id": "defense_score",
            "label": "防守强度(1-5)",
            "kind": "metric",
            "visible": True,
            "format": "score",
            "show_n": True,
            "sources": [_src("defense_rating", "on_field", "defense_rating")],
            "processor": {
                "type": "mean",
                "source": "defense_rating",
                "dropOutOfRange": True,
                "legacyRating": True,
            },
        },
        {
            "id": "speed_score",
            "label": "速度印象(1-5)",
            "kind": "metric",
            "visible": True,
            "format": "score",
            "show_n": True,
            "sources": [_src("speed_rating", "on_field", "speed_rating")],
            "processor": {
                "type": "mean",
                "source": "speed_rating",
                "dropOutOfRange": True,
                "legacyRating": True,
            },
        },
        {"id": "rp_estimate", "label": "RP贡献", "kind": "rp", "visible": True},
        {"id": "pick", "label": "建议选盟", "kind": "pick", "visible": True},
        {
            "id": "avg_near_accuracy",
            "label": "近端命中",
            "kind": "metric",
            "visible": True,
            "format": "percent",
            "show_n": True,
            "sources": [],
            "processor": {"type": "mean", "dropOutOfRange": True},
        },
        {
            "id": "avg_far_accuracy",
            "label": "远端命中",
            "kind": "metric",
            "visible": True,
            "format": "percent",
            "show_n": True,
            "sources": [],
            "processor": {"type": "mean", "dropOutOfRange": True},
        },
    ]


def _default_blocks() -> list[dict[str, Any]]:
    return [
        {
            "id": "hot_zones",
            "kind": "tap_dots",
            "title": "① 热区",
            "visible": True,
            "sources": [
                _src("pollen", "on_field", "pollen_zone_dots", "小球", "#0f9d58"),
                _src("nectar", "on_field", "nectar_zone_dots", "大球", "#f29900"),
            ],
            "processor": {"type": "merge_dedup", "limit": 30, "verdictOverride": True},
        },
        {
            "id": "flower",
            "kind": "rate",
            "title": "② 是否做花朵",
            "visible": True,
            "sources": [_src("flower_owned", "on_field", "flower_owned", "做花")],
            "processor": {
                "type": "rate",
                "window": {"mode": "latest", "count": 5},
                "dropOutOfRange": True,
            },
        },
        {
            "id": "collision",
            "kind": "collision",
            "title": "③ 耐撞性",
            "visible": True,
            "sources": [_src("collision_effect", "on_field", "collision_effect", "耐撞症状")],
            "processor": {
                "type": "collision_score",
                "mapping": {"tip_over": 1, "drop": 2, "yaw": 2, "fine": 4},
                "limit": None,
            },
        },
        {
            "id": "defense_points",
            "kind": "tap_dots",
            "title": "④ 防守位置",
            "visible": True,
            "sources": [_src("defense_points", "on_field", "defense_points", "防守", "#1a73e8")],
            "processor": {"type": "merge_dedup", "limit": 30, "verdictOverride": True},
        },
        {
            "id": "teleop_paths",
            "kind": "paths",
            "title": "⑤ 手动路径",
            "visible": True,
            "sources": [_src("teleop_paths", "on_field", "teleop_paths", "手动路径", "#0b57d0")],
            "processor": {"type": "dedup_all", "limit": None},
        },
        {
            "id": "auto_paths",
            "kind": "paths",
            "title": "⑥ 自动路径",
            "visible": True,
            "allyOnly": True,
            "sources": [_src("auto_paths", "on_field", "auto_paths", "自动路径", "#059669")],
            "processor": {"type": "dedup_all", "limit": None},
        },
    ]


def default_overview_report() -> dict[str, Any]:
    """内置默认总览报告配置（深拷贝，调用方可随意修改）。"""
    return {"columns": copy.deepcopy(_default_columns())}


def default_tactic_report() -> dict[str, Any]:
    """内置默认战术简报配置（深拷贝，调用方可随意修改）。"""
    return {
        "blocks": copy.deepcopy(_default_blocks()),
        "settings": copy.deepcopy(DEFAULT_TACTIC_SETTINGS),
    }


def default_reports() -> dict[str, Any]:
    return {"overview": default_overview_report(), "tactic": default_tactic_report()}


def default_reports_doc() -> dict[str, Any]:
    """内置默认的完整 reports.json 文档（含 report_ver；不含 _comment）。"""
    return {"report_ver": DEFAULT_REPORT_VER, "reports": default_reports()}
