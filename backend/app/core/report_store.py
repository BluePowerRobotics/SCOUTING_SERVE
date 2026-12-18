"""报告配置存储（docs/03 §14.1 / §14.2，D-182）。

- 文件：``backend/config/reports.json``（遵循 ``SCOUTING_CONFIG_DIR``），与 forms.json 独立。
- 缺失文件 → 使用内置默认（``report_defaults``，版本 1.0.0）。
- 文件存在但非法 → 抛 ``ReportError``（启动/加载失败，不静默回退）。
- ``raw_doc`` 保留 ``_comment``、另一报告与未知顶层键，供同步写回时原样保留。
"""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any

from ..paths import config_dir
from .config_store import ConfigError
from .report_config import REPORT_TYPES, validate_reports_doc
from .report_defaults import DEFAULT_REPORT_VER, default_reports_doc


class ReportError(ConfigError):
    """reports.json 读取/校验失败；errors 为中文错误列表。"""


def _default_doc() -> dict[str, Any]:
    return default_reports_doc()


class ReportStore:
    """reports.json + report_ver 的内存快照（线程安全读、原子重载）。"""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory: Path = Path(directory) if directory is not None else config_dir()
        self.path: Path = self.directory / "reports.json"
        self._lock = threading.Lock()
        self._doc: dict[str, Any] = _default_doc()
        self.report_ver: str = DEFAULT_REPORT_VER
        self.reports: dict[str, Any] = copy.deepcopy(self._doc["reports"])
        self.reload_count = 0
        self.using_default = True
        self.load()

    # ------------------------------------------------------------------ 读
    def _read_doc(self) -> dict[str, Any]:
        if not self.path.exists():
            return _default_doc()
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            raise ReportError([f"reports.json 无法读取：{exc}"]) from None
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ReportError(["reports.json 不是合法的 UTF-8 文本"]) from None
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ReportError([f"reports.json 不是合法 JSON：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}"]) from None
        errors = validate_reports_doc(doc)
        if errors:
            raise ReportError(errors)
        return doc

    def load(self) -> None:
        """读盘 + 校验。失败抛 ReportError，且不修改当前对象状态。"""
        doc = self._read_doc()
        with self._lock:
            self._doc = doc
            self.report_ver = str(doc["report_ver"])
            self.reports = {report_type: copy.deepcopy(doc["reports"][report_type]) for report_type in REPORT_TYPES}
            self.using_default = not self.path.exists()
            self.reload_count += 1

    def reload(self) -> "ReportStore":
        """原子重载：校验通过才替换；失败抛 ReportError，旧配置继续生效。"""
        fresh = ReportStore(self.directory)
        with self._lock:
            self._doc = fresh._doc
            self.report_ver = fresh.report_ver
            self.reports = fresh.reports
            self.using_default = fresh.using_default
            self.reload_count += 1
        return self

    # ------------------------------------------------------------------ 对外快照（深拷贝）
    def report(self, report_type: str) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.reports[report_type])

    def raw_doc(self) -> dict[str, Any]:
        """完整文档（含 _comment/未知顶层键），供同步构造候选。"""
        with self._lock:
            return copy.deepcopy(self._doc)

    def public_doc(self) -> dict[str, Any]:
        """GET /api/config/reports 响应体：不含顶层 _comment（调用方拿到的是深拷贝）。"""
        with self._lock:
            return {
                "report_ver": self.report_ver,
                "reports": {report_type: copy.deepcopy(self.reports[report_type]) for report_type in REPORT_TYPES},
            }

    def replace_doc(self, doc: dict[str, Any]) -> None:
        """写入成功后直接用已校验的文档更新内存（不读盘）；仍做一次完整校验。"""
        errors = validate_reports_doc(doc)
        if errors:
            raise ReportError(errors)
        with self._lock:
            self._doc = copy.deepcopy(doc)
            self.report_ver = str(doc["report_ver"])
            self.reports = {report_type: copy.deepcopy(doc["reports"][report_type]) for report_type in REPORT_TYPES}
            self.using_default = False
            self.reload_count += 1
