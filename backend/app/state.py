"""进程级运行时上下文（lifespan 里建好一次，路由只读）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core.config_store import ConfigStore
from .core.report_store import ReportStore


@dataclass
class AppState:
    config: ConfigStore
    reports: ReportStore
    capability: dict[str, Any]
    env: str
    db_file: Path
    uploads: Path
    backups: Path
    log_file: Path
    started_at: str
