#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公网服务守护进程（仅标准库，Windows 为主）。

职责（对应现场要求：服务器常开、临时隧道常开、持续看日志/认人/防攻击）：

1. 托管后端 ``uvicorn app.main:app`` 与 ``cloudflared`` Quick Tunnel；
2. 把 uvicorn 的访问日志按日写到 ``logs/access-YYYYMMDD.log``
   （原先后端是孤儿进程，访问日志没有落盘，无法事后追查）；
3. 每 10 秒读一次 app 日志与访问日志，统计「谁在用、用了什么、有没有人试探」；
4. 攻击迹象写入 ``logs/security-alerts.log`` 并显示在状态里；
5. 定时产出 ``logs/who-is-online.txt``（给人看）与 ``logs/guard-status.json``（给机器看）；
6. 本机 / 公网健康检查，后端或隧道挂了自动重启；重启隧道后把新地址写回
   ``deploy/tunnel-url.txt``（临时隧道换进程就会换地址，这是 Quick Tunnel 的固有行为）；
7. 守护进程本身由计划任务 ``SCOUTING_SERVE_GUARD`` 以 SYSTEM 开机拉起。

启动：``python scripts/serve_guard.py``
查看：``python scripts/serve_guard.py --status``

设计纪律：
- 不改后端代码、不改数据库结构，只做进程托管 + 旁路读日志；
- 任何一次日志/统计失败都不许影响服务本身（和 E-30 同一原则）；
- 只告警不自动封 IP：现场 IP 可能共用（手机热点、场馆 NAT），误封代价高于挨几下扫描。
"""

from __future__ import annotations

import json
import os
import queue
import re
import signal
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

# ---------------------------------------------------------------- 路径与常量

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable or "python"
CLOUDFLARED = ROOT / "deploy" / "cloudflared" / "cloudflared.exe"
LOGS = ROOT / "logs"
DEPLOY = ROOT / "deploy"
DATA = ROOT / "data"

# 公网临时关闭开关：文件存在时守护进程不启动 cloudflared（局域网照常）。
# 删除该文件并重启守护任务即恢复公网。比赛日前的“先不开公网”就靠它。
TUNNEL_OFF_FLAG = DEPLOY / "tunnel-off.flag"

GUARD_LOG = LOGS / "guard.log"
ALERT_LOG = LOGS / "security-alerts.log"
STATUS_JSON = LOGS / "guard-status.json"
WHO_TXT = LOGS / "who-is-online.txt"
TUNNEL_LOG = LOGS / "tunnel-quick.log"
URL_FILES = (DEPLOY / "tunnel-url.txt", LOGS / "tunnel-url.txt")

PORT = 8000
LOCAL_HEALTH = f"http://127.0.0.1:{PORT}/api/health"

CHECK_LOCAL_SECONDS = 10
CHECK_PUBLIC_SECONDS = 30
STATUS_SECONDS = 15
HEARTBEAT_SECONDS = 60
ONLINE_WINDOW_SECONDS = 30 * 60
FAIL_LOGIN_WINDOW_SECONDS = 10 * 60

PUBLIC_FAILS_BEFORE_TUNNEL_RESTART = 6      # 6 × 30s ≈ 3 分钟
LOCAL_FAILS_BEFORE_SERVER_RESTART = 3

WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000 if WINDOWS else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if WINDOWS else 0

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
ACCESS_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2})?)\s+")
ACCESS_RE = re.compile(r'^INFO:\s+(?P<client>.+?)\s+-\s+"(?P<request>[^"]*)"\s+(?P<status>\d{3})\b')
APP_RE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (?P<level>[A-Z]+) (?P<body>\{.*\})\s*$")

# 扫描器特征（只匹配路径，不动正文）。自家接口没有 .php / .git / wp 这些东西。
SCANNER_RE = re.compile(
    r"(?:^|/)("
    r"\.env(?:\.[a-z0-9]+)?|\.git(?:/|$)|\.svn(?:/|$)|\.ds_store|"
    r"wp-admin|wp-login\.php|wp-config\.php|wordpress|xmlrpc\.php|"
    r"phpmyadmin|pma(?:/|$)|adminer|myadmin|"
    r"actuator|server-status|server-info|cgi-bin|boaform|hnap1|setup\.cgi|"
    r"vendor/phpunit|config\.json|backup\.(?:zip|sql|tar|gz)|"
    r"\.aws(?:/|$)|solr(?:/|$)|manager/html|jmx-console|webconsole|"
    r"owa/auth|autodiscover|remote/login|druid/index\.html|"
    r"administrator(?:/|$)|typo3|joomla|"
    r"\.php(?:$|\?)|\.aspx?(?:$|\?)"
    r")(?:/|$|\?|\.|-|$)",
    re.IGNORECASE,
)

UA = "SCOUTING_SERVE-guard/1.0"

# 走外网时不要让系统代理干扰健康检查；Cloudflare 的证书用系统根证书即可。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------- 小工具


def ts_text(epoch: float | None = None) -> str:
    return datetime.fromtimestamp(epoch or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def hhmmss(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%m-%d %H:%M:%S")


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_tail(path: Path, max_bytes: int = 20 * 1024 * 1024) -> str:
    """读文件尾部（大文件不整读；日志只是旁路证据，不需要无限历史）。"""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
            raw = handle.read()
        return raw.decode("utf-8", "replace")
    except OSError:
        return ""


def http_get(url: str, timeout: float = 6.0) -> tuple[int | None, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json,text/plain,*/*"})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, response.read(65536)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(65536)
        except Exception:
            body = b""
        return exc.code, body
    except urllib.error.URLError as exc:
        # 少数机器 Python 找不到系统根证书；健康检查只判断“通不通”，降级重试一次。
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(reason):
            insecure = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=ssl._create_unverified_context()),
            )
            try:
                with insecure.open(request, timeout=timeout) as response:
                    return response.status, response.read(65536)
            except Exception:
                return None, b""
        return None, b""
    except Exception:
        return None, b""


def probe_local(timeout: float = 4.0) -> bool:
    status, body = http_get(LOCAL_HEALTH, timeout=timeout)
    if status != 200:
        return False
    return b'"status"' in body and b'"ok"' in body


def probe_public(url: str, timeout: float = 8.0) -> bool:
    status, body = http_get(url.rstrip("/") + "/api/health", timeout=timeout)
    if status != 200:
        return False
    return b'"status"' in body and b'"ok"' in body


def split_client(client: str) -> str:
    """uvicorn 访问日志里是 host:port；IPv6 没有方括号，得按最后一个冒号切。"""
    client = (client or "").strip()
    if not client:
        return ""
    if client in ("127.0.0.1", "::1"):
        return client
    if client.startswith("["):
        host, _, _ = client[1:].partition("]")
        return host
    host, sep, port = client.rpartition(":")
    if sep and port.isdigit():
        return host
    return client


def is_loopback(ip: str) -> bool:
    return ip in ("127.0.0.1", "::1", "localhost") or ip.startswith("127.")


def source_label(ip: str) -> str:
    if is_loopback(ip):
        return "本机"
    if ip.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.", "172.19.",
                      "172.20.", "172.21.", "172.22.", "172.23.", "172.24.", "172.25.",
                      "172.26.", "172.27.", "172.28.", "172.29.", "172.30.", "172.31.",
                      "169.254.", "fe80:", "fc", "fd")):
        return "内网"
    return "公网"


def today_access_path() -> Path:
    return LOGS / f"access-{date.today():%Y%m%d}.log"


def app_log_path() -> Path:
    return LOGS / f"app-{date.today():%Y%m%d}.log"


def list_pids(image: str) -> list[int]:
    if not WINDOWS:
        return []
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        ).stdout.decode("mbcs", "replace")
    except Exception:
        return []
    return [int(pid) for pid in re.findall(r'"%s","(\d+)"' % re.escape(image), out, re.IGNORECASE)]


def pid_image(pid: int) -> str:
    if not WINDOWS:
        return ""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        ).stdout.decode("mbcs", "replace")
    except Exception:
        return ""
    match = re.search(r'"([^"]+)","%d"' % pid, out)
    return match.group(1) if match else ""


def taskkill(pid: int) -> None:
    if not WINDOWS:
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        pass


def listen_pid(port: int) -> int | None:
    if not WINDOWS:
        return None
    try:
        out = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        ).stdout.decode("mbcs", "replace")
    except Exception:
        return None
    pattern = re.compile(rf":{port}\s+\S+\s+LISTENING\s+(\d+)")
    for line in out.splitlines():
        match = pattern.search(line)
        if match:
            return int(match.group(1))
    return None


def wait_port_free(port: int, seconds: float = 15.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if listen_pid(port) is None:
            return True
        time.sleep(0.4)
    return listen_pid(port) is None


# ---------------------------------------------------------------- 日志/状态


class GuardLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()

    def __call__(self, message: str, level: str = "INFO") -> None:
        line = f"{ts_text()} [{level}] {message}"
        with self.lock:
            try:
                if self.path.exists() and self.path.stat().st_size > 20 * 1024 * 1024:
                    os.replace(self.path, self.path.with_name("guard.1.log"))
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError:
                pass
        try:
            print(line, flush=True)
        except Exception:
            pass


class PipeReader(threading.Thread):
    """把子进程 stdout/stderr 落盘，并把行交给主循环解析。"""

    def __init__(self, stream, source: str, out_queue: queue.Queue, path_fn, log: GuardLog) -> None:
        super().__init__(daemon=True, name=f"pipe-{source}")
        self.stream = stream
        self.source = source
        self.queue = out_queue
        self.path_fn = path_fn
        self.log = log
        self._handle = None
        self._handle_day = None

    def _file_for_day(self) -> None:
        day = date.today().strftime("%Y%m%d")
        if self._handle is not None and self._handle_day == day:
            return
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None
        path = self.path_fn()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = path.open("a", encoding="utf-8", buffering=1)
            self._handle_day = day
        except OSError as exc:
            self.log(f"无法写 {path}: {exc}", "ERROR")

    def _write(self, line: str) -> None:
        self._file_for_day()
        if self._handle is None:
            return
        try:
            self._handle.write(f"{datetime.now().isoformat(timespec='seconds')} {line}\n")
        except OSError:
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None

    def run(self) -> None:
        stream = self.stream
        if stream is None:
            return
        while True:
            try:
                raw = stream.readline()
            except Exception:
                break
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line.strip():
                continue
            self._write(line)
            try:
                self.queue.put_nowait((self.source, line))
            except queue.Full:
                pass


class FileTail:
    """按偏移量增量读一个按日滚动的日志文件。"""

    def __init__(self, path_fn, start_at_end: bool = False) -> None:
        self.path_fn = path_fn
        self.path: Path | None = None
        self.offset = 0
        self.partial = ""
        self.start_at_end = start_at_end

    def poll(self) -> list[str]:
        path = self.path_fn()
        if path != self.path:
            self.path = path
            self.partial = ""
            try:
                self.offset = path.stat().st_size if self.start_at_end else 0
            except OSError:
                self.offset = 0
            self.start_at_end = False
        try:
            size = path.stat().st_size
        except OSError:
            return []
        if size < self.offset:
            self.offset = 0
            self.partial = ""
        if size == self.offset:
            return []
        try:
            with path.open("rb") as handle:
                handle.seek(self.offset)
                chunk = handle.read()
        except OSError:
            return []
        self.offset += len(chunk)
        text = self.partial + chunk.decode("utf-8", "replace")
        lines = text.split("\n")
        self.partial = lines.pop()
        return [line.rstrip("\r") for line in lines if line.strip()]


# ---------------------------------------------------------------- 统计模型


@dataclass
class IpStat:
    first_seen: float
    last_seen: float
    requests: int = 0
    statuses: Counter = field(default_factory=Counter)
    paths: Counter = field(default_factory=Counter)
    recent: deque = field(default_factory=lambda: deque(maxlen=600))
    failed_logins: deque = field(default_factory=lambda: deque(maxlen=200))
    last_path: str = ""
    last_status: int = 0
    member: str = ""
    alerted: dict = field(default_factory=dict)


class Guard:
    def __init__(self) -> None:
        self.log = GuardLog(GUARD_LOG)
        self.identities: dict[str, str] = {}
        self.ips: dict[str, IpStat] = {}
        self.totals: Counter = Counter()
        self.alerts: deque = deque(maxlen=200)
        self.recent_logins: deque = deque(maxlen=60)
        self.recent_events: deque = deque(maxlen=60)
        self.app_errors: deque = deque(maxlen=20)
        self.line_queue: queue.Queue = queue.Queue()
        self.app_tail = FileTail(app_log_path, start_at_end=True)
        self.day = date.today()

        self.start_monotonic = time.monotonic()
        self.started_text = ts_text()

        self.server_proc: subprocess.Popen | None = None
        self.tunnel_proc: subprocess.Popen | None = None
        self.server_pid: int | None = None
        self.tunnel_pid: int | None = None
        self.server_started_at = 0.0
        self.tunnel_started_at = 0.0
        self.next_server_start = 0.0
        self.next_tunnel_start = 0.0
        self.next_tunnel_probe = 0.0
        self.server_backoff = 3.0
        self.tunnel_backoff = 5.0
        self.server_ok = False
        self.public_ok = False
        self.local_fails = 0
        self.public_fails = 0
        self.server_restarts = 0
        self.tunnel_restarts = 0
        self.url: str | None = None
        self.last_heartbeat = 0.0
        self.stop = False

    # ------------------------------ 初始化

    def load_identities(self) -> None:
        try:
            payload = json.loads((DATA / "identities.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        members = payload.get("members") if isinstance(payload, dict) else None
        if not isinstance(members, dict):
            return
        for key, item in members.items():
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                if name:
                    self.identities[str(key)] = name

    def prune_access_logs(self, keep_days: int = 30) -> None:
        cutoff = date.today() - timedelta(days=keep_days)
        for path in LOGS.glob("access-*.log"):
            match = re.match(r"access-(\d{8})\.log$", path.name)
            if not match:
                continue
            try:
                day = datetime.strptime(match.group(1), "%Y%m%d").date()
            except ValueError:
                continue
            if day < cutoff:
                try:
                    path.unlink()
                except OSError:
                    pass

    # ------------------------------ 统计写入

    def _ip(self, ip: str, when: float) -> IpStat | None:
        if not ip or is_loopback(ip):
            return None
        stat = self.ips.get(ip)
        if stat is None:
            stat = IpStat(first_seen=when, last_seen=when)
            self.ips[ip] = stat
        else:
            if when < stat.first_seen:
                stat.first_seen = when
            if when > stat.last_seen:
                stat.last_seen = when
        return stat

    def _recent_count(self, stat: IpStat, seconds: float, predicate, now: float) -> int:
        cutoff = now - seconds
        return sum(1 for item in stat.recent if item[0] >= cutoff and predicate(item[1], item[2]))

    def raise_alert(self, ip: str, kind: str, severity: str, message: str, when: float) -> None:
        stat = self.ips.get(ip)
        if stat is not None:
            last = stat.alerted.get(kind, 0.0)
            if when - last < 600:
                return
            stat.alerted[kind] = when
        item = {
            "time": ts_text(when),
            "ip": ip,
            "source": source_label(ip),
            "kind": kind,
            "severity": severity,
            "message": message,
        }
        self.alerts.appendleft(item)
        try:
            if ALERT_LOG.exists() and ALERT_LOG.stat().st_size > 10 * 1024 * 1024:
                os.replace(ALERT_LOG, ALERT_LOG.with_name("security-alerts.1.log"))
            with ALERT_LOG.open("a", encoding="utf-8") as handle:
                handle.write(f"{item['time']}\t{severity}\t{ip}\t{message}\n")
        except OSError:
            pass
        self.log(f"告警[{severity}] {ip}（{source_label(ip)}）{message}", "WARNING")

    def note_request(self, ip: str, method: str, path: str, status: int, when: float, replay: bool = False) -> None:
        self.totals["requests"] += 1
        if status >= 500:
            self.totals["server_5xx"] += 1
        elif status == 401:
            self.totals["unauthorized_401"] += 1
        elif status == 404:
            self.totals["not_found_404"] += 1
        elif status == 413:
            self.totals["payload_413"] += 1
        elif status == 429:
            self.totals["ratelimited_429"] += 1
        stat = self._ip(ip, when)
        if stat is None:
            return
        stat.requests += 1
        stat.statuses[status] += 1
        stat.paths[path[:100]] += 1
        stat.last_path = path
        stat.last_status = status
        stat.recent.append((when, status, path))
        if replay:
            return

        now = when
        low = path.lower()
        decoded = urllib.parse.unquote(low)
        if ".." in decoded or SCANNER_RE.search(low):
            self.raise_alert(ip, "scanner", "HIGH", f"扫描器探测 {method} {path[:120]}", now)
        if status == 429:
            self.raise_alert(ip, "ratelimit", "LOW", f"触发平台限流（{method} {path[:80]}）", now)
        elif status == 413:
            self.raise_alert(ip, "payload", "MEDIUM", f"超大请求体探测（{method} {path[:80]}）", now)
        elif status == 401:
            count = self._recent_count(stat, 300, lambda code, _: code == 401, now)
            if count >= 8:
                self.raise_alert(ip, "unauthorized", "MEDIUM", f"5 分钟内未授权访问 {count} 次", now)
        elif status == 404:
            count = self._recent_count(stat, 300, lambda code, _: code == 404, now)
            if count >= 25:
                self.raise_alert(ip, "scan404", "MEDIUM", f"5 分钟内 404 共 {count} 次（疑似路径扫描）", now)

        count_60 = self._recent_count(stat, 60, lambda *_: True, now)
        if count_60 >= 40:
            self.raise_alert(ip, "highrate", "LOW", f"1 分钟内请求 {count_60} 次（高频）", now)

    def note_app_line(self, line: str, replay: bool = False) -> None:
        match = APP_RE.match(line)
        if not match:
            return
        try:
            when = datetime.strptime(match.group("ts"), "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            return
        level = match.group("level")
        try:
            event = json.loads(match.group("body"))
        except ValueError:
            return
        name = str(event.get("event") or "")

        if name == "login_ok":
            ip = str(event.get("ip") or "")
            member_key = event.get("member")
            who = self.identities.get(str(member_key), str(member_key)) if member_key else "公用口令"
            self.totals["login_ok"] += 1
            self.recent_logins.appendleft({"time": hhmmss(when), "who": who, "ip": ip, "when": when})
            stat = self._ip(ip, when)
            if stat is not None:
                stat.member = who
                stat.last_seen = max(stat.last_seen, when)
            if not replay:
                self.log(f"登录成功：{who} @ {ip}", "INFO")
        elif name == "login_failed":
            ip = str(event.get("ip") or "")
            self.totals["login_failed"] += 1
            stat = self._ip(ip, when)
            if stat is not None:
                stat.failed_logins.append(when)
                stat.last_seen = max(stat.last_seen, when)
            self.recent_logins.appendleft({"time": hhmmss(when), "who": "口令错误", "ip": ip, "when": when})
            if not replay:
                self.log(f"登录失败：{ip}", "WARNING")
                stat = self.ips.get(ip)
                if stat is not None:
                    cutoff = when - FAIL_LOGIN_WINDOW_SECONDS
                    count = sum(1 for item in stat.failed_logins if item >= cutoff)
                    if count >= 5:
                        self.raise_alert(ip, "bruteforce", "MEDIUM",
                                         f"10 分钟内登录失败 {count} 次（疑似猜码/猜口令）", when)
        elif name in ("response_create", "response_update", "memo_created", "memo_updated"):
            label = {"response_create": "提交", "response_update": "改提交",
                     "memo_created": "备忘", "memo_updated": "改备忘"}.get(name, name)
            submitter = str(event.get("submitter") or event.get("member_name") or "")
            extra = ""
            if event.get("team_key"):
                extra = f" 队{event.get('team_key')}"
            if event.get("match_id"):
                extra += f" 场次{event.get('match_id')}"
            detail = f"{label}{extra}"
            if submitter:
                detail = f"{submitter} {detail}"
            self.recent_events.appendleft({"time": hhmmss(when), "detail": detail, "when": when})
            self.totals[name] += 1
        elif level in ("WARNING", "ERROR", "CRITICAL"):
            self.totals["app_" + level.lower()] += 1
            self.app_errors.appendleft({"time": hhmmss(when), "level": level, "text": match.group("body")[:500]})

    # ------------------------------ 解析

    def parse_access_line(self, line: str, replay: bool = False) -> None:
        when = time.time()
        text = line.strip()
        match_ts = ACCESS_TS_RE.match(text)
        if match_ts:
            try:
                when = datetime.fromisoformat(match_ts.group(1)).timestamp()
            except ValueError:
                pass
            text = text[match_ts.end():]
        match = ACCESS_RE.match(text)
        if not match:
            return
        request = match.group("request")
        parts = request.split()
        if len(parts) < 2:
            return
        method = parts[0].upper()
        target = parts[1]
        try:
            path = urllib.parse.urlsplit(target).path or "/"
        except ValueError:
            path = target
        if path == "/api/health":
            self.totals["health_checks"] += 1
            return
        self.note_request(split_client(match.group("client")), method, path, int(match.group("status")), when, replay)

    def parse_tunnel_line(self, line: str) -> None:
        for url in URL_RE.findall(line):
            if url != self.url:
                self.set_url(url)
        if "Registered tunnel connection" in line:
            self.totals["tunnel_registered"] += 1

    def drain_lines(self) -> None:
        while True:
            try:
                source, line = self.line_queue.get_nowait()
            except queue.Empty:
                break
            if source == "server":
                self.parse_access_line(line)
            else:
                self.parse_tunnel_line(line)

    def drain_app_log(self) -> None:
        for line in self.app_tail.poll():
            self.note_app_line(line)

    # ------------------------------ 重建（守护进程重启后统计不丢）

    def rebuild(self) -> None:
        self.ips.clear()
        self.totals.clear()
        self.alerts.clear()
        self.recent_logins.clear()
        self.recent_events.clear()
        self.app_errors.clear()
        access = today_access_path()
        for line in read_tail(access).splitlines():
            self.parse_access_line(line, replay=True)
        for line in read_tail(app_log_path()).splitlines():
            self.note_app_line(line, replay=True)
        self.log(f"统计重建：今日请求 {self.totals['requests']} 次，登录 {self.totals['login_ok']} 次，"
                 f"失败 {self.totals['login_failed']} 次")

    # ------------------------------ 状态输出

    def online_rows(self) -> list[dict]:
        now = time.time()
        rows = []
        for ip, stat in self.ips.items():
            if now - stat.last_seen > ONLINE_WINDOW_SECONDS:
                continue
            rows.append({
                "ip": ip,
                "source": source_label(ip),
                "last_seen": hhmmss(stat.last_seen),
                "requests": stat.requests,
                "member": stat.member or "-",
                "failed": sum(1 for item in stat.failed_logins if now - item <= FAIL_LOGIN_WINDOW_SECONDS),
                "last_status": stat.last_status,
                "last_path": stat.last_path,
            })
        rows.sort(key=lambda item: item["last_seen"], reverse=True)
        return rows

    def write_who(self) -> None:
        rows = self.online_rows()
        total_requests = self.totals["requests"]
        tunnel_text = "（已按开关关闭）" if TUNNEL_OFF_FLAG.exists() else (self.url or "（等待隧道）")
        lines = [
            "# 公网接入实时使用人（每 15 秒自动刷新）",
            f"# 生成时间：{ts_text()}    公网地址：{tunnel_text}",
            f"# 后端：{'健康' if self.server_ok else '异常'}   公网：{'连通' if self.public_ok else '未连通/未知'}   "
            f"在线：{len(rows)} 人（30 分钟内）  今日请求：{total_requests} 次",
            "#",
            "# 来源      IP                 最近活动           请求   身份/备注",
        ]
        for row in rows[:40]:
            note = row["member"]
            if row["failed"]:
                note += f"（失败{row['failed']}次）"
            lines.append(
                f"{row['source']:<6} {row['ip']:<20} {row['last_seen']:<16} {row['requests']:<5} {note}"
            )
        if not rows:
            lines.append("（近 30 分钟没有非健康检查请求）")
        lines.append("")
        lines.append("# 最近登录")
        if self.recent_logins:
            for item in list(self.recent_logins)[:10]:
                lines.append(f"{item['time']}  {item['who']:<10} @ {item['ip']}")
        else:
            lines.append("（今天还没有登录记录）")
        lines.append("")
        lines.append("# 最近提交/备忘")
        if self.recent_events:
            for item in list(self.recent_events)[:10]:
                lines.append(f"{item['time']}  {item['detail']}")
        else:
            lines.append("（今天还没有提交记录）")
        if self.app_errors:
            lines.append("")
            lines.append("# 最近应用错误（最近 5 条）")
            for item in list(self.app_errors)[:5]:
                lines.append(f"{item['time']} [{item['level']}] {item['text'][:200]}")
        try:
            write_atomic(WHO_TXT, "\n".join(lines) + "\n")
        except OSError:
            pass

    def write_status(self) -> None:
        rows = self.online_rows()
        payload = {
            "updated": ts_text(),
            "guard": {"pid": os.getpid(), "started": self.started_text,
                       "uptime_seconds": int(time.monotonic() - self.start_monotonic)},
            "server": {"ok": self.server_ok, "pid": self.server_pid, "restarts": self.server_restarts},
            "tunnel": {
                "ok": self.public_ok,
                "pid": self.tunnel_pid,
                "url": self.url,
                "restarts": self.tunnel_restarts,
                "public_fails": self.public_fails,
            },
            "counts": dict(self.totals),
            "online": rows,
            "alerts": list(self.alerts)[:10],
        }
        try:
            write_atomic(STATUS_JSON, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        except OSError:
            pass

    def log_heartbeat(self) -> None:
        self.log(
            f"心跳：后端 {'健康' if self.server_ok else '异常'} pid={self.server_pid} | "
            f"隧道 {'连通' if self.public_ok else '未连通'} pid={self.tunnel_pid} url={self.url or '-'} | "
            f"在线 {len(self.online_rows())} 人 | 今日请求 {self.totals['requests']} | "
            f"登录 {self.totals['login_ok']} / 失败 {self.totals['login_failed']} | 告警 {len(self.alerts)}",
            "INFO",
        )

    # ------------------------------ 子进程托管

    def _open_server(self) -> None:
        self.log("启动后端：uvicorn app.main:app --host 0.0.0.0 --port 8000", "INFO")
        if not wait_port_free(PORT, 10):
            pid = listen_pid(PORT)
            if pid:
                self.log(f"端口 {PORT} 仍被 pid={pid}（{pid_image(pid) or '未知进程'}）占用，强制结束", "WARNING")
                taskkill(pid)
            if not wait_port_free(PORT, 5):
                self.log("端口 8000 无法释放，10 秒后重试", "ERROR")
                self.next_server_start = time.monotonic() + 10
                return
        env = os.environ.copy()
        env.update({"APP_ENV": "prod", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
        args = [PYTHON, "-m", "uvicorn", "app.main:app", "--app-dir", "backend",
                "--host", "0.0.0.0", "--port", str(PORT)]
        try:
            proc = subprocess.Popen(
                args,
                cwd=str(ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
        except OSError as exc:
            self.log(f"后端启动失败：{exc}", "ERROR")
            self.next_server_start = time.monotonic() + 10
            return
        self.server_proc = proc
        self.server_pid = proc.pid
        self.server_started_at = time.time()
        self.server_restarts += 1
        self.local_fails = 0
        self.server_ok = False
        PipeReader(proc.stdout, "server", self.line_queue, today_access_path, self.log).start()
        self.log(f"后端已拉起 pid={proc.pid}（第 {self.server_restarts} 次）", "INFO")

    def stop_server(self) -> None:
        pids: set[int] = set()
        if self.server_pid:
            pids.add(self.server_pid)
        listening = listen_pid(PORT)
        if listening:
            pids.add(listening)
        for pid in pids:
            image = pid_image(pid)
            if image and "python" not in image.lower():
                self.log(f"端口 {PORT} 的进程 {pid}={image} 不是 Python，跳过结束", "WARNING")
                continue
            taskkill(pid)
            self.log(f"已结束后端进程 pid={pid}", "WARNING")
        self.server_proc = None
        self.server_pid = None
        self.server_ok = False
        if not wait_port_free(PORT, 12):
            self.log(f"端口 {PORT} 释放超时", "ERROR")

    def ensure_server(self, now: float) -> None:
        if self.server_proc is not None:
            code = self.server_proc.poll()
            if code is not None:
                delay = self.server_backoff
                self.server_backoff = min(60.0, self.server_backoff * 2)
                self.log(f"后端进程退出 code={code}，{delay:.0f} 秒后自动重启", "ERROR")
                self.server_proc = None
                self.server_pid = None
                self.server_ok = False
                self.next_server_start = now + delay
        if self.server_pid is None and now >= self.next_server_start:
            self._open_server()

    def _open_tunnel(self) -> None:
        self.kill_tunnel()
        if not CLOUDFLARED.exists():
            self.log(f"找不到 cloudflared：{CLOUDFLARED}", "ERROR")
            self.next_tunnel_start = time.monotonic() + 60
            return
        args = [str(CLOUDFLARED), "tunnel", "--url", f"http://127.0.0.1:{PORT}",
                "--no-autoupdate", "--protocol", "http2"]
        self.log("启动临时隧道：cloudflared tunnel --url http://127.0.0.1:8000", "INFO")
        try:
            proc = subprocess.Popen(
                args,
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            self.log(f"隧道启动失败：{exc}", "ERROR")
            self.next_tunnel_start = time.monotonic() + 15
            return
        self.tunnel_proc = proc
        self.tunnel_pid = proc.pid
        self.tunnel_started_at = time.time()
        self.tunnel_restarts += 1
        self.url = None
        self.public_ok = False
        self.public_fails = 0
        PipeReader(proc.stdout, "tunnel", self.line_queue, lambda: TUNNEL_LOG, self.log).start()
        self.log(f"隧道进程已拉起 pid={proc.pid}（第 {self.tunnel_restarts} 次），等待分配地址", "INFO")

    def kill_tunnel(self) -> None:
        pids = set(list_pids("cloudflared.exe"))
        if self.tunnel_pid:
            pids.add(self.tunnel_pid)
        for pid in pids:
            taskkill(pid)
            self.log(f"已结束 cloudflared pid={pid}", "WARNING")
        self.tunnel_proc = None
        self.tunnel_pid = None
        self.public_ok = False

    def ensure_tunnel(self, now: float) -> None:
        if TUNNEL_OFF_FLAG.exists():
            if self.tunnel_proc is not None or self.tunnel_pid is not None:
                self.log("检测到 deploy/tunnel-off.flag：关闭公网临时隧道（局域网不受影响）", "WARNING")
                self.kill_tunnel()
                self.url = None
                note = "（公网已关闭：deploy/tunnel-off.flag 存在；删除该文件并重启守护任务即可恢复公网）\n"
                for path in URL_FILES:
                    try:
                        write_atomic(path, note)
                    except OSError:
                        pass
            self.public_ok = False
            return
        if self.tunnel_proc is not None:
            code = self.tunnel_proc.poll()
            if code is not None:
                delay = self.tunnel_backoff
                self.tunnel_backoff = min(60.0, self.tunnel_backoff * 2)
                self.log(f"隧道进程退出 code={code}，{delay:.0f} 秒后自动重启（地址会变）", "ERROR")
                self.tunnel_proc = None
                self.tunnel_pid = None
                self.url = None
                self.public_ok = False
                self.next_tunnel_start = now + delay
        if self.tunnel_pid is None and now >= self.next_tunnel_start:
            self._open_tunnel()
        # 接手来的 cloudflared 没有 Popen 句柄，只能定期查 PID 还在不在
        if self.tunnel_proc is None and self.tunnel_pid is not None and now >= self.next_tunnel_probe:
            self.next_tunnel_probe = now + 10
            if self.tunnel_pid not in list_pids("cloudflared.exe"):
                self.log(f"沿用的隧道进程 pid={self.tunnel_pid} 已消失，重新启动隧道", "ERROR")
                self.tunnel_pid = None
                self.url = None
                self.public_ok = False
                self.next_tunnel_start = now + 5
        # 进程在、地址一直拿不到：cloudflared 可能卡在 429/网络失败
        if self.tunnel_pid is not None and not self.url and time.time() - self.tunnel_started_at > 120:
            self.log("隧道 120 秒未分配地址，重启隧道", "ERROR")
            self.kill_tunnel()
            self.next_tunnel_start = now + 15

    def set_url(self, url: str) -> None:
        if url == self.url:
            return
        self.url = url
        self.public_fails = 0
        written = []
        for path in URL_FILES:
            try:
                write_atomic(path, url + "\n")
                written.append(str(path))
            except OSError as exc:
                self.log(f"无法写 {path}: {exc}", "ERROR")
        self.log(f"临时隧道地址：{url}（已写入 {', '.join(written) or '无'}）", "INFO")

    # ------------------------------ 健康检查

    def check_local(self) -> None:
        ok = probe_local()
        was = self.server_ok
        self.server_ok = ok
        if ok:
            self.local_fails = 0
            self.next_server_start = 0
            if not was:
                self.log("后端健康检查恢复", "INFO")
            return
        if self.server_pid is None:
            return
        if time.time() - self.server_started_at < 30:
            return
        self.local_fails += 1
        self.log(f"后端健康检查失败（第 {self.local_fails} 次）", "WARNING")
        if self.local_fails >= LOCAL_FAILS_BEFORE_SERVER_RESTART:
            self.log("后端连续 3 次健康检查失败，重启后端", "ERROR")
            self.stop_server()
            self.local_fails = 0
            self.next_server_start = time.monotonic() + 3

    def check_public(self) -> None:
        if TUNNEL_OFF_FLAG.exists():
            self.public_ok = False
            return
        if not self.url:
            self.public_ok = False
            return
        ok = probe_public(self.url)
        self.public_ok = ok
        if ok:
            if self.public_fails:
                self.log("公网健康检查恢复（临时地址仍有效）", "INFO")
            self.public_fails = 0
            return
        self.public_fails += 1
        if self.public_fails == 1 or self.public_fails % 3 == 0:
            self.log(f"公网健康检查失败（第 {self.public_fails} 次，地址 {self.url}）", "WARNING")
        if self.public_fails >= PUBLIC_FAILS_BEFORE_TUNNEL_RESTART and self.tunnel_pid is not None:
            self.log("公网连续约 3 分钟不通，重启临时隧道（地址可能变化）", "ERROR")
            self.kill_tunnel()
            self.next_tunnel_start = time.monotonic() + 10

    def read_known_url(self) -> str | None:
        for path in URL_FILES:
            try:
                text = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            for url in URL_RE.findall(text):
                return url
        for url in URL_RE.findall(read_tail(TUNNEL_LOG, 512 * 1024))[-5:]:
            return url
        return None

    # ------------------------------ 主循环

    def run(self) -> None:
        LOGS.mkdir(parents=True, exist_ok=True)
        self.load_identities()
        self.prune_access_logs()
        self.log(f"守护进程启动 pid={os.getpid()} 根目录={ROOT}")
        self.rebuild()

        if listen_pid(PORT) is not None:
            self.log("发现后端已在运行（不是本守护拉起），为让访问日志落盘，重启接管", "WARNING")
            pid = listen_pid(PORT)
            if pid:
                taskkill(pid)
            wait_port_free(PORT, 12)
        self.server_pid = None
        self.next_server_start = 0
        self.next_tunnel_start = 0

        existing_tunnel = list_pids("cloudflared.exe")
        if existing_tunnel:
            self.tunnel_pid = existing_tunnel[0]
            self.tunnel_started_at = time.time()
            self.url = self.read_known_url()
            self.log(f"发现已在运行的 cloudflared pid={self.tunnel_pid}，沿用现有隧道地址 {self.url or '（未知）'}", "WARNING")

        if TUNNEL_OFF_FLAG.exists():
            note = "（公网已关闭：deploy/tunnel-off.flag 存在；删除该文件并重启守护任务即可恢复公网）\n"
            for path in URL_FILES:
                try:
                    write_atomic(path, note)
                except OSError:
                    pass
            self.log("deploy/tunnel-off.flag 存在：本次启动不开放公网，只服务局域网", "WARNING")

        next_local = 0.0
        next_public = 0.0
        next_status = 0.0
        self.last_heartbeat = 0.0

        while not self.stop:
            now = time.monotonic()
            try:
                self.day_rollover()
                self.ensure_server(now)
                self.ensure_tunnel(now)
                self.drain_lines()
                self.drain_app_log()
                if now >= next_local:
                    self.check_local()
                    next_local = now + CHECK_LOCAL_SECONDS
                if now >= next_public:
                    self.check_public()
                    next_public = now + CHECK_PUBLIC_SECONDS
                if now >= next_status:
                    self.write_who()
                    self.write_status()
                    next_status = now + STATUS_SECONDS
                if now - self.last_heartbeat >= HEARTBEAT_SECONDS:
                    self.log_heartbeat()
                    self.last_heartbeat = now
            except Exception as exc:  # 守护进程自己绝不能因为一次异常退出
                self.log(f"主循环异常：{exc.__class__.__name__}: {exc}", "ERROR")
            time.sleep(0.5)

        self.log("守护进程退出（子进程保留运行；需要停止请手动结束 python/cloudflared）", "WARNING")

    def day_rollover(self) -> None:
        today = date.today()
        if today == self.day:
            return
        self.day = today
        self.log("跨日，重建今日统计", "INFO")
        self.rebuild()

    # ------------------------------ 只读检查

    def status_report(self) -> str:
        self.load_identities()
        self.rebuild()
        local_ok = probe_local()
        url = self.read_known_url()
        public_ok = probe_public(url) if url else False
        lines = [
            f"后端：{'健康' if local_ok else '异常'}（{LOCAL_HEALTH}）",
        ]
        if TUNNEL_OFF_FLAG.exists():
            lines.append("临时隧道：已关闭（deploy/tunnel-off.flag 存在；局域网不受影响）")
        else:
            lines.append(f"临时隧道：{url or '未找到地址'}（{'公网可达' if public_ok else '公网不可达'}）")
        lines.append(
            f"今日请求：{self.totals['requests']} 次；登录 {self.totals['login_ok']} 次；"
            f"登录失败 {self.totals['login_failed']} 次；404 {self.totals['not_found_404']} 次；"
            f"401 {self.totals['unauthorized_401']} 次；429 {self.totals['ratelimited_429']} 次"
        )
        rows = self.online_rows()
        if rows:
            lines.append("在线使用人（30 分钟内）：")
            for row in rows[:20]:
                lines.append(f"  {row['source']} {row['ip']:<20} {row['last_seen']} 请求{row['requests']}次 "
                             f"身份={row['member']} 失败={row['failed']}")
        else:
            lines.append("在线使用人：近 30 分钟无请求")
        if self.alerts:
            lines.append("最近告警：")
            for item in list(self.alerts)[:10]:
                lines.append(f"  {item['time']} [{item['severity']}] {item['ip']} {item['message']}")
        return "\n".join(lines)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    guard = Guard()
    if "--status" in sys.argv[1:]:
        print(guard.status_report())
        return 0 if probe_local() else 1

    def handle_signal(_signum, _frame):
        guard.stop = True

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        try:
            signal.signal(getattr(signal, name), handle_signal)
        except (AttributeError, ValueError, OSError):
            pass
    guard.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
