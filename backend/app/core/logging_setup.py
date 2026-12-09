"""日志（日志只记元数据 + 用户裁决的 payload 正文，E-30）。

落盘路径：``<运行时根>/logs/app-YYYYMMDD.log``（docs/04 §12）。
日志目录不可写时退化为 stderr，**绝不让日志故障造成 500**——现场优先保业务。
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import date
from pathlib import Path
from typing import Any

LOGGER_NAME = "scouting"
_DATE_FMT = "%Y-%m-%d %H:%M:%S"


class DailyFileHandler(logging.Handler):
    """按自然日换文件的 handler（logs/app-YYYYMMDD.log）。"""

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.directory = directory
        self._stream_date: str | None = None
        self._stream = None
        self._warned = False

    def _open(self) -> None:
        today = date.today().strftime("%Y%m%d")
        if self._stream is not None and self._stream_date == today:
            return
        self._close_stream()
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._stream = open(  # noqa: SIM115 - 长生命周期句柄，close 在 close()
                self.directory / f"app-{today}.log",
                "a",
                encoding="utf-8",
            )
            self._stream_date = today
        except OSError as exc:
            if not self._warned:
                print(f"[warn] 无法写日志文件（{self.directory}）：{exc}；后续只输出到 stderr", file=sys.stderr)
                self._warned = True
            self._stream = None

    def emit(self, record: logging.LogRecord) -> None:
        self._open()
        if self._stream is None:
            return
        try:
            self._stream.write(self.format(record) + "\n")
            self._stream.flush()
        except OSError:  # pragma: no cover - 磁盘满等
            self._close_stream()

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            finally:
                self._stream = None
                self._stream_date = None

    def close(self) -> None:
        self._close_stream()
        super().close()


_configured_file: Path | None = None


def configure_logging(logs_dir: Path, level: int = logging.INFO) -> Path:
    """初始化根日志：文件（按日）+ stderr。重复调用会复用同一文件。"""
    global _configured_file
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    if _configured_file is not None and str(_configured_file).startswith(str(logs_dir)):
        return _configured_file

    for handler in list(logger.handlers):
        logger.removeHandler(handler)

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", _DATE_FMT)
    file_handler = DailyFileHandler(logs_dir)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(formatter)
    logger.addHandler(console)

    _configured_file = logs_dir / f"app-{date.today():%Y%m%d}.log"
    return _configured_file


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def log_event(event: str, **fields: Any) -> None:
    """结构化一行日志（元数据 + 显式传入的 payload）。"""
    payload: dict[str, Any] = {"event": event}
    payload.update(fields)
    get_logger().info(json.dumps(payload, ensure_ascii=False, default=str))
