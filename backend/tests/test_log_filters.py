"""D-112：客户端超时断连（WinError 10054）不进日志。

压测里 2 秒超时的客户端会留下一行 ConnectionResetError 回调栈；
它不是服务端故障，留着只会让人误判「服务端崩了」。
"""

from __future__ import annotations

import logging

from app.main import _BenignDisconnectFilter, install_log_filters


def _record(exc: BaseException) -> logging.LogRecord:
    return logging.LogRecord(
        "asyncio", logging.ERROR, __file__, 1, "boom", None, (type(exc), exc, None)
    )


def test_connection_reset_10054_is_filtered():
    assert _BenignDisconnectFilter().filter(_record(ConnectionResetError(10054, "reset"))) is False


def test_other_errors_stay_in_log():
    filt = _BenignDisconnectFilter()
    assert filt.filter(_record(ValueError("boom"))) is True
    assert filt.filter(_record(ConnectionResetError(104, "other"))) is True


def test_install_log_filters_is_idempotent():
    install_log_filters()
    install_log_filters()
    for name in ("asyncio", "uvicorn.error"):
        filters = [
            item
            for item in logging.getLogger(name).filters
            if isinstance(item, _BenignDisconnectFilter)
        ]
        assert len(filters) == 1
