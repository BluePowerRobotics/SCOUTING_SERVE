"""时钟漂移（D-077）：现场手机/电脑时间不准会让「下一场」判断错。

只在设置了 ``SCOUTING_CLOCK_CHECK_URL``（例如 https://www.cloudflare.com/cdn-cgi/trace
或任意返回 Date 头的地址）时才联网比对；没设置就返回 0，不拖慢 /api/health。
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.request import Request, urlopen


def clock_drift_seconds(url: str | None = None, timeout: float = 2.0) -> int:
    target = url if url is not None else os.environ.get("SCOUTING_CLOCK_CHECK_URL", "")
    if not target:
        return 0
    try:
        request = Request(target, method="HEAD", headers={"User-Agent": "scouting-serve/health"})
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - 地址来自部署环境变量
            header = response.headers.get("Date")
        if not header:
            return 0
        server_time = parsedate_to_datetime(header)
        if server_time.tzinfo is None:
            server_time = server_time.replace(tzinfo=timezone.utc)
        return int(abs((datetime.now(timezone.utc) - server_time).total_seconds()))
    except Exception:  # noqa: BLE001 - 联网失败不该影响健康检查
        return 0
