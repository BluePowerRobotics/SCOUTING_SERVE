"""进程内限流（A4）：滑动窗口计数，不新增依赖。

设计约束：

- 场馆 Wi-Fi 下全场 20 台手机可能共用同一个出口 IP，**写接口阈值必须给足**；
- 只有登录失败按 IP 计数并清零，其余桶只限制速率，不锁人；
- 隧道模式下真实客户端 IP 在 ``CF-Connecting-IP``：只有连接来自本机回环
  （cloudflared 与后端同机）时才信它，局域网直连时伪造该头无效。
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque

from fastapi import Request

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def client_ip(request: Request) -> str:
    """真实客户端 IP：回环连接看 CF-Connecting-IP，其余直接看 socket 对端。"""
    host = request.client.host if request.client else ""
    if host in _LOOPBACK_HOSTS:
        forwarded = (request.headers.get("cf-connecting-ip") or "").strip()
        if forwarded:
            return forwarded
    return host or "unknown"


class SlidingWindowLimiter:
    """``key -> 时间戳队列``；所有方法线程安全（uvicorn 单进程也会有多线程）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    def _prune(self, key: str, window: float, now: float) -> deque[float]:
        events = self._events.setdefault(key, deque())
        cutoff = now - window
        while events and events[0] <= cutoff:
            events.popleft()
        if not events:
            self._events.pop(key, None)
            return deque()
        return events

    def hit(self, key: str, limit: int, window: float, *, now: float | None = None) -> tuple[bool, int]:
        """记一次尝试；返回 ``(是否放行, 需等待秒数)``。"""
        current = time.time() if now is None else now
        with self._lock:
            events = self._prune(key, window, current)
            if len(events) >= limit:
                return False, _retry_after(events, window, current)
            self._events[key] = events
            events.append(current)
            return True, 0

    def blocked(self, key: str, limit: int, window: float, *, now: float | None = None) -> tuple[bool, int]:
        """只看不记（登录失败预检）。"""
        current = time.time() if now is None else now
        with self._lock:
            events = self._prune(key, window, current)
            if len(events) >= limit:
                return True, _retry_after(events, window, current)
            return False, 0

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


def _retry_after(events: deque[float], window: float, now: float) -> int:
    if not events:
        return 1
    return max(1, int(math.ceil(window - (now - events[0]))))


LIMITER = SlidingWindowLimiter()
