#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SCOUTING_SERVE 比赛日监测（DSH 5 分钟播报 + 本地 1 分钟偏移守护）。

DSH 计划任务每 5 分钟调用（只播报，不改偏移）：
    python scripts/event_monitor.py --tick

本地守护每 60 秒调用（只负责改偏移）：
    pythonw scripts/event_monitor.py --daemon --until 2026-12-27T20:05:00

监测内容：
  1. 本机 http://127.0.0.1:8000/api/health
  2. 公网 https://scouting.bluepowerrobotics.org.cn/api/health 与首页
  3. cloudflared 进程、隧道日志新增 error/warn、访问日志新增 5xx
  4. 新上传的表单（raw_response 新增行）：表单类型 / 提交人 / 队伍 / 场次 / 冲突
  5. 本地守护：每场赛程（含练习赛）收到 2 份有效赛中报告后，按该场赛程结束时间计算偏移并 PUT /api/admin/time-offset
  6. 本地守护：服务重启导致偏移归零时，自动恢复上次已应用的偏移

设计约束：
  - 运行日志只写到 logs/event-monitor/（已被 .gitignore 排除），不提交真实队伍数据。
  - 管理员码只在内存中从 data/identities.json 读取，不写入日志、不写进脚本。
  - 不修改赛程、不改写报告；只调用已有后台接口修改逻辑时间偏移。
  - 纯标准库，无第三方依赖。

常用命令：
    python scripts/event_monitor.py --tick      # 跑一轮并输出本轮摘要
    python scripts/event_monitor.py --status    # 看最近一轮
    python scripts/event_monitor.py --summary   # 累计汇总（收尾报告）
    python scripts/event_monitor.py --summary --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
try:
    import msvcrt
except ImportError:  # 非 Windows 上仅用于静态检查/单测
    msvcrt = None
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / "logs"
MON = LOGS / "event-monitor"
STATE_FILE = MON / "state.json"
STATUS_FILE = MON / "status.json"
CHECKS_FILE = MON / "checks.jsonl"
SUBMISSIONS_FILE = MON / "submissions.jsonl"
OFFSETS_FILE = MON / "offsets.jsonl"
ALERTS_FILE = MON / "alerts.jsonl"
LOG_FILE = MON / "monitor.log"
DAEMON_FILE = MON / "daemon.jsonl"
DAEMON_LOG = MON / "daemon.log"
DAEMON_STATUS = MON / "daemon-status.json"
DAEMON_PID = MON / "daemon.pid"
STATE_LOCK = MON / "state.lock"
DAEMON_LOCK = MON / "daemon.lock"

DB_FILE = ROOT / "data" / "scouting.db"
IDENTITIES_FILE = ROOT / "data" / "identities.json"
TUNNEL_LOG = LOGS / "tunnel-named.log"

LOCAL_BASE = "http://127.0.0.1:8000"
LOCAL_HEALTH = LOCAL_BASE + "/api/health"
PUBLIC_BASE = "https://scouting.bluepowerrobotics.org.cn"
PUBLIC_HEALTH = PUBLIC_BASE + "/api/health"
PUBLIC_HOME = PUBLIC_BASE + "/"

END_BUFFER_SECONDS = 10
DEFAULT_MATCH_MINUTES = 6
MAX_OFFSET_SECONDS = 7 * 24 * 3600
REPORT_THRESHOLD = 2  # 同一场次累计 2 份有效 on_field 表单即视为比赛结束（不要求不同队伍）
NON_MATCH_LABELS = {"战术组"}

CF_ERROR_MARKERS = (
    "Error 1033", "Error 1006", "Error 1016", "Error 522", "Error 524",
    "Error 530", "Error 502", "Error 504", "502 Bad Gateway", "504 Gateway",
    "Bad gateway", "Gateway time-out", "Just a moment...",
)
BUCKETS = (
    ("origin", ("unable to reach the origin", "origin service", "connection refused",
                "bad gateway", "context deadline exceeded", "origin connection refused")),
    ("conn", ("connection terminated", "serve tunnel error", "failed to dial",
              "no free edge addresses", "no more connections active",
              "i/o timeout", "timeout", "tls handshake", "already connected to this server",
              "failed to serve incoming request", "unable to establish connection")),
    ("dns", ("no such host", "dns", "couldn't resolve", "could not resolve", "edge discovery")),
    ("req_abort", ("incoming request ended abruptly", "context canceled")),
    ("tls", ("x509", "certificate", "tls:")),
)
BUCKET_CN = {
    "origin": "回源失败", "conn": "隧道连接", "dns": "DNS 解析",
    "req_abort": "客户端中断", "tls": "TLS/证书", "other": "其他",
}

DEFAULT_FORM_LABELS = {"on_field": "赛中观察", "off_field": "赛前观察"}


# ---------------------------------------------------------------- 基础工具
def now_local() -> datetime:
    return datetime.now().astimezone()


def now_iso() -> str:
    return now_local().isoformat(timespec="seconds")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def stamp() -> str:
    return now_local().strftime("%Y-%m-%d %H:%M:%S")


def ensure_dir() -> None:
    MON.mkdir(parents=True, exist_ok=True)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def append_line(path: Path, line: str) -> None:
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def acquire_file_lock(path: Path, timeout: float = 30.0):
    """Windows 跨进程文件锁；返回 fd，失败返回 None。"""
    ensure_dir()
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR)
    except OSError:
        return None
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"0")
        os.lseek(fd, 0, os.SEEK_SET)
        if msvcrt is None:
            return fd
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return fd
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return None
                time.sleep(0.1)
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None


def release_file_lock(fd) -> None:
    if fd is None:
        return
    try:
        if msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def parse_dt(value) -> datetime | None:
    """解析库里的 UTC Z / 带时区 ISO / 无时区本地写法。"""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        try:
            return datetime.fromisoformat(text[:-1]).replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.astimezone()


def fmt_local(value) -> str:
    dt = value if isinstance(value, datetime) else parse_dt(value)
    if dt is None:
        return str(value or "")
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def fmt_offset(seconds) -> str:
    if seconds is None:
        return "-"
    try:
        n = int(seconds)
    except (TypeError, ValueError):
        return str(seconds)
    sign = "+" if n > 0 else ""
    return f"{sign}{n}s"


def ms_since(t0: float) -> int:
    return int(round((time.perf_counter() - t0) * 1000))


# ---------------------------------------------------------------- HTTP（不抛异常）
def http_request(url: str, method: str = "GET", data=None, token: str | None = None,
                 timeout: float = 12.0) -> dict:
    headers = {"User-Agent": "scouting-event-monitor/1.0", "Cache-Control": "no-cache"}
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    t0 = time.perf_counter()
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return {"status": int(resp.status), "body": raw, "error": None,
                    "latency_ms": ms_since(t0)}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        return {"status": int(exc.code), "body": raw, "error": None,
                "latency_ms": ms_since(t0)}
    except Exception as exc:
        return {"status": None, "body": b"", "error": f"{type(exc).__name__}: {exc}",
                "latency_ms": ms_since(t0)}


def body_json(resp: dict):
    if not resp.get("body"):
        return None
    try:
        return json.loads(resp["body"].decode("utf-8", "replace"))
    except ValueError:
        return None


def body_text(resp: dict) -> str:
    return resp.get("body", b"").decode("utf-8", "replace")


# ---------------------------------------------------------------- 健康探针
def check_health(url: str, timeout: float) -> dict:
    r = http_request(url, timeout=min(timeout, 8.0))
    item = {"url": url, "status": r["status"], "latency_ms": r["latency_ms"],
            "ok": False, "error": r["error"]}
    if r["error"]:
        return item
    if r["status"] != 200:
        item["error"] = f"HTTP {r['status']}"
        return item
    data = body_json(r)
    if not isinstance(data, dict):
        item["error"] = "响应不是合法 JSON"
        return item
    item["status_field"] = data.get("status")
    item["db"] = data.get("db")
    item["config_ver"] = data.get("config_ver")
    item["schema_ver"] = data.get("schema_ver")
    item["time_offset_seconds"] = data.get("time_offset_seconds")
    item["time"] = data.get("time")
    item["real_time"] = data.get("real_time")
    if data.get("status") == "ok" and data.get("db") == "ok":
        item["ok"] = True
    else:
        item["error"] = f"健康字段异常: status={data.get('status')!r} db={data.get('db')!r}"
    return item


def check_home(url: str, timeout: float) -> dict:
    r = http_request(url, timeout=timeout)
    item = {"url": url, "status": r["status"], "latency_ms": r["latency_ms"],
            "ok": False, "error": r["error"]}
    if r["error"]:
        return item
    if r["status"] != 200:
        item["error"] = f"HTTP {r['status']}"
        return item
    body = body_text(r)
    item["bytes"] = len(r["body"])
    for marker in CF_ERROR_MARKERS:
        if marker in body:
            item["error"] = f"疑似 Cloudflare 错误页：{marker}"
            return item
    if '<div id="root">' not in body:
        item["error"] = "页面缺少前端根节点（可能是中转页或错误页）"
        return item
    item["ok"] = True
    return item


def check_cloudflared() -> dict:
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq cloudflared.exe", "/FO", "CSV", "/NH"],
            capture_output=True, timeout=10,
        )
        text = proc.stdout.decode("gbk", "replace")
        pids = []
        for line in text.splitlines():
            cols = [c.strip('"') for c in line.split('","')]
            if len(cols) >= 2 and "cloudflared.exe" in cols[0].lower():
                try:
                    pids.append(int(cols[1]))
                except ValueError:
                    pass
        return {"ok": bool(pids), "pids": pids, "error": None if pids else "cloudflared.exe 进程不存在"}
    except Exception as exc:
        return {"ok": False, "pids": [], "error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------- 日志增量
def classify(message: str, err: str) -> str:
    blob = f"{message} {err}".lower()
    for name, keys in BUCKETS:
        for key in keys:
            if key in blob:
                return name
    return "other"


def _read_new_complete(path: Path, offset: int, max_bytes: int = 8 * 1024 * 1024):
    try:
        size = path.stat().st_size
    except OSError:
        return [], offset
    if size < offset:
        offset = 0
    if offset >= size:
        return [], size
    with path.open("rb") as fh:
        fh.seek(offset)
        data = fh.read(min(max_bytes, size - offset))
    cut = data.rfind(b"\n")
    if cut < 0:
        return [], offset
    chunk = data[:cut + 1]
    return chunk.decode("utf-8", "replace").splitlines(), offset + len(chunk)


def scan_tunnel_log(state: dict):
    if not TUNNEL_LOG.exists():
        return [], [], state.get("tunnel_offset", 0), True
    first = "tunnel_offset" not in state or state.get("tunnel_offset") is None
    offset = int(state.get("tunnel_offset") or 0)
    if first:
        return [], [], TUNNEL_LOG.stat().st_size, False
    lines, new_offset = _read_new_complete(TUNNEL_LOG, offset)
    errors, warns = [], []
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        level = str(rec.get("level", "")).lower()
        if level not in ("error", "warn", "warning"):
            continue
        msg = str(rec.get("message", ""))
        err = str(rec.get("error", ""))
        entry = {"time": rec.get("time"), "level": level, "bucket": classify(msg, err),
                 "message": msg[:200], "error": err[:300]}
        (errors if level == "error" else warns).append(entry)
    return errors, warns, new_offset, False


def scan_access_log(state: dict):
    day = date.today().strftime("%Y%m%d")
    path = LOGS / f"access-{day}.log"
    path_str = str(path)
    if not path.exists():
        return [], 0, path_str, 0, True
    same = state.get("access_log_path") == path_str
    first = not same or state.get("access_offset") is None
    offset = int(state.get("access_offset") or 0) if same else 0
    if first:
        return [], 0, path_str, path.stat().st_size, False
    lines, new_offset = _read_new_complete(path, offset)
    bad = []
    for line in lines:
        m = re.search(r'"\s+(\d{3})\s', line)
        if m and 500 <= int(m.group(1)) <= 599:
            bad.append(line[:300])
    return bad, len(lines), path_str, new_offset, False


# ---------------------------------------------------------------- 管理接口
def login_admin(timeout: float = 8.0):
    try:
        data = json.loads(IDENTITIES_FILE.read_text(encoding="utf-8-sig"))
        code = str(((data.get("members") or {}).get("admin") or {}).get("code") or "").strip()
    except (OSError, ValueError) as exc:
        return None, f"读取 data/identities.json 失败：{type(exc).__name__}"
    if not code:
        return None, "data/identities.json 中没有 admin 登录码"
    r = http_request(LOCAL_BASE + "/api/auth/login", method="POST",
                     data={"password": code}, timeout=timeout)
    payload = body_json(r) if r["status"] == 200 else None
    token = (payload or {}).get("token") if isinstance(payload, dict) else None
    if r["status"] == 200 and token:
        return str(token), None
    detail = "连接失败" if r["status"] is None else f"HTTP {r['status']}"
    message = ""
    if isinstance(payload, dict):
        message = str(payload.get("message") or payload.get("detail") or "")[:160]
    elif r.get("body"):
        message = body_text(r)[:160]
    return None, f"管理员登录失败（{detail}{'：' + message if message else ''}）"


def get_config(token: str):
    """返回 (form_labels, field_defs, error)。field_defs[form_type][field_key] = field dict。"""
    r = http_request(LOCAL_BASE + "/api/config/forms", token=token, timeout=8.0)
    payload = body_json(r)
    if r["status"] != 200 or not isinstance(payload, dict):
        return None, None, f"读取 /api/config/forms 失败（HTTP {r['status'] or '-'}）"
    forms = payload.get("forms")
    if not isinstance(forms, dict):
        return None, None, "配置响应缺少 forms"
    labels, defs = {}, {}
    for form_type, form in forms.items():
        if not isinstance(form, dict):
            continue
        labels[form_type] = str(form.get("label") or form_type)
        fields = form.get("fields") or []
        defs[form_type] = {str(f.get("key")): f for f in fields if isinstance(f, dict) and f.get("key")}
    return labels, defs, None


def get_conflicts(token: str):
    """返回 (conflict_map, total_conflicts, error)。"""
    r = http_request(LOCAL_BASE + "/api/admin/conflicts?group_by=team", token=token, timeout=10.0)
    payload = body_json(r)
    if r["status"] != 200 or not isinstance(payload, dict):
        return None, None, f"读取 /api/admin/conflicts 失败（HTTP {r['status'] or '-'}）"
    cmap = {}
    for bucket in payload.get("groups") or []:
        for conflict in bucket.get("conflicts") or []:
            key = (str(conflict.get("team_key") or ""),
                   str(conflict.get("form_type") or ""),
                   str(conflict.get("match_label") or "").strip())
            cmap[key] = conflict.get("fields") or []
    return cmap, int(payload.get("total_conflicts") or 0), None


def get_time_offset(token: str, health: dict):
    """返回 (offset_payload, error)。优先后台接口，退用 health 里的偏移值。"""
    if token:
        r = http_request(LOCAL_BASE + "/api/admin/time-offset", token=token, timeout=8.0)
        payload = body_json(r)
        if r["status"] == 200 and isinstance(payload, dict):
            return payload, None
        err = f"读取 /api/admin/time-offset 失败（HTTP {r['status'] or '-'}）"
    else:
        err = "管理员未登录，无法读取时间偏移接口"
    if health.get("time_offset_seconds") is not None:
        return {"offset_seconds": health.get("time_offset_seconds"),
                "time": health.get("time"), "real_time": health.get("real_time")}, err
    return None, err


def put_time_offset(token: str, offset_seconds: int):
    r = http_request(LOCAL_BASE + "/api/admin/time-offset", method="PUT",
                     token=token, data={"offset_seconds": int(offset_seconds)}, timeout=8.0)
    payload = body_json(r)
    if r["status"] == 200 and isinstance(payload, dict):
        return payload, None
    message = ""
    if isinstance(payload, dict):
        message = str(payload.get("message") or payload.get("detail") or "")[:200]
    elif r.get("body"):
        message = body_text(r)[:200]
    return None, f"PUT /api/admin/time-offset 失败（HTTP {r['status'] or '-'}{'：' + message if message else ''}）"


# ---------------------------------------------------------------- 数据库只读
def db_connect() -> sqlite3.Connection:
    uri = f"file:{DB_FILE.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def sync_marks(current_offset) -> tuple[dict | None, str | None]:
    """按资格赛赛程自动写 team.is_ally / is_rival。

    与 HTTP 后端共用 backend/app/core/team_marks.py 的规则，避免两套口径。
    守护进程不跑在 FastAPI 里，timeoffset 的进程内存值不可用，所以这里按
    当前服务器偏移计算逻辑时间并显式传入。
    """
    try:
        backend_dir = str(ROOT / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)
        from app.core.team_marks import sync_qualification_marks
        from app.db.connection import connection as app_db_connection

        now = utc_now() + timedelta(seconds=int(current_offset or 0))
        with app_db_connection(DB_FILE) as conn:
            result = sync_qualification_marks(conn, now=now)
        return result, None
    except Exception as exc:  # noqa: BLE001 - 守护事件要带原始原因
        return None, f"自动标记失败：{type(exc).__name__}: {exc}"


def load_new_submissions(last_id: int):
    """返回 (rows, new_last_id, db_max_id, reset_detected)。"""
    with db_connect() as conn:
        max_id = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM raw_response").fetchone()[0])
        reset = max_id < int(last_id)
        query_after = 0 if reset else int(last_id)
        rows = conn.execute(
            """
            SELECT r.id, r.form_type, r.team_key, r.match_label, r.submitter,
                   r.is_superseded, r.created_at, r.updated_at,
                   COALESCE(t.team_name, '') AS team_name
            FROM raw_response r
            LEFT JOIN team t ON t.team_key = r.team_key
            WHERE r.id > ?
            ORDER BY r.id ASC
            """,
            (query_after,),
        ).fetchall()
        return [dict(row) for row in rows], max_id, max_id, reset


def load_match_state():
    """读取 event_match 并按服务端 match_end_times 的同一规则计算结束时间。"""
    try:
        with db_connect() as conn:
            rows = [dict(row) for row in conn.execute(
                """
                SELECT id, match_label, match_no, scheduled_at,
                       red_1, red_2, blue_1, blue_2, status
                FROM event_match
                ORDER BY (scheduled_at IS NULL), scheduled_at, match_no, id
                """
            ).fetchall()]
            reports = [dict(row) for row in conn.execute(
                """
                SELECT match_label, team_key
                FROM raw_response
                WHERE form_type = 'on_field'
                  AND is_superseded = 0
                  AND match_label IS NOT NULL
                  AND TRIM(match_label) <> ''
                """
            ).fetchall()]
    except sqlite3.Error as exc:
        return None, None, f"读取数据库失败：{exc}"
    starts = [parse_dt(row.get("scheduled_at")) for row in rows]
    matches = {}
    for index, row in enumerate(rows):
        start = starts[index]
        end = None
        if start is not None:
            if index + 1 < len(rows) and starts[index + 1] is not None:
                end = starts[index + 1] - timedelta(seconds=END_BUFFER_SECONDS)
            else:
                duration = (start - starts[index - 1]
                            if index > 0 and starts[index - 1] is not None
                            else timedelta(minutes=DEFAULT_MATCH_MINUTES))
                end = start + duration
        label = str(row.get("match_label") or "").strip()
        teams = [str(row.get(k) or "") for k in ("red_1", "red_2", "blue_1", "blue_2") if row.get(k)]
        matches[label] = {
            "label": label, "order": index, "match_no": row.get("match_no"),
            "start": start, "end": end, "teams": teams, "status": row.get("status"),
        }
    completed = {}
    for row in reports:
        label = str(row.get("match_label") or "").strip()
        if not label:
            continue
        completed.setdefault(label, []).append(str(row.get("team_key") or ""))
    return matches, completed, None


# ---------------------------------------------------------------- 冲突/取值展示
def format_value(form_type: str, field_key: str, value, field_defs) -> str:
    fdef = ((field_defs or {}).get(form_type) or {}).get(field_key) or {}
    ftype = str(fdef.get("type") or "")
    if isinstance(value, bool):
        return "是" if value else "否"
    if ftype in ("single_choice", "multi_choice"):
        options = {str(o.get("key")): str(o.get("label") or o.get("key"))
                   for o in (fdef.get("options") or []) if isinstance(o, dict)}
        if isinstance(value, list):
            return "、".join(options.get(str(v), str(v)) for v in value) or "（空）"
        return options.get(str(value), str(value))
    if ftype == "tap_dots" or (isinstance(value, dict) and "points" in value):
        points = value.get("points") if isinstance(value, dict) else value
        if isinstance(points, list):
            return f"{len(points)} 个点"
    if ftype == "path_list":
        if isinstance(value, list):
            if value and isinstance(value[0], dict) and "points" in value[0]:
                return f"{len(value)} 条路径 / {sum(len(p.get('points') or []) for p in value)} 个点"
            return f"{len(value)} 条路径"
    if isinstance(value, list):
        text = "、".join(str(v) for v in value)
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        text = str(value)
    return text if len(text) <= 180 else text[:177] + "..."


def format_conflict_fields(fields, form_type: str, field_defs) -> list[str]:
    lines = []
    for field in fields or []:
        options = field.get("options") or []
        parts = []
        for opt in options[:6]:
            val = format_value(form_type, str(field.get("field") or ""), opt.get("value"), field_defs)
            who = "、".join(str(x) for x in (opt.get("submitters") or []) if str(x)) or "未知提交人"
            parts.append(f"{val}（{who}）")
        if len(options) > 6:
            parts.append(f"…另有 {len(options) - 6} 种")
        line = f"{field.get('label') or field.get('field')}: " + " ↔ ".join(parts)
        if field.get("merged"):
            line += "（多选包含关系，已合并为并集）"
        verdict = field.get("verdict")
        if isinstance(verdict, dict):
            line += f" [已裁决：{format_value(form_type, str(field.get('field') or ''), verdict.get('value'), field_defs)}]"
        lines.append(line)
    return lines


def enrich_new_forms(rows, conflict_map, form_labels, field_defs):
    items = []
    for row in rows:
        form_type = str(row.get("form_type") or "")
        team_key = str(row.get("team_key") or "")
        team_name = str(row.get("team_name") or "")
        match_label = str(row.get("match_label") or "").strip()
        key = (team_key, form_type, match_label)
        if conflict_map is not None:
            fields = conflict_map.get(key, [])
            conflict_texts = format_conflict_fields(fields, form_type, field_defs)
            conflict_state = "有冲突" if conflict_texts else "无冲突"
        else:
            conflict_texts = []
            conflict_state = "无法查询（管理接口不可用）"
        show_match = match_label or ("赛前观察（不分场次）" if form_type == "off_field" else "未指定场次")
        items.append({
            "id": int(row.get("id") or 0),
            "form_type": form_type,
            "form_label": (form_labels or {}).get(form_type) or DEFAULT_FORM_LABELS.get(form_type, form_type),
            "submitter": str(row.get("submitter") or "") or "未署名",
            "team_key": team_key,
            "team_name": team_name,
            "match_label": match_label,
            "match_display": show_match,
            "is_superseded": bool(row.get("is_superseded")),
            "created_at": row.get("created_at"),
            "created_at_local": fmt_local(row.get("created_at")),
            "conflict_state": conflict_state,
            "conflicts": conflict_texts,
        })
    return items


# ---------------------------------------------------------------- 偏移
def offset_defaults() -> dict:
    return {
        "applied": {},
        "last_offset_seconds": None,
        "last_label": None,
        "last_order": -1,
        "unmatched": [],
        "missing_time": [],
        "out_of_range": [],
        "skipped_older": [],
        "ignored": sorted(NON_MATCH_LABELS),
    }


def process_offset(state: dict, token: str | None, matches, completed, current_offset,
                   offset_payload, health) -> tuple[dict, list, list, list]:
    """更新偏移。返回 (offset_summary, actions, problems, notices)。"""
    off_state = state.setdefault("offset", offset_defaults())
    for key, value in offset_defaults().items():
        off_state.setdefault(key, value)
    actions, problems, notices = [], [], []
    restore_error = None

    # 1) 服务器重启会清空内存偏移；恢复上一次已应用的偏移。
    last_off = off_state.get("last_offset_seconds")
    if (last_off is not None and current_offset is not None
            and int(current_offset) != int(last_off)):
        if not token:
            problems.append({"kind": "offset_restore", "severity": "high",
                             "detail": f"服务器偏移被重置为 {fmt_offset(current_offset)}，但管理员未登录，无法恢复为 {fmt_offset(last_off)}"})
        else:
            payload, err = put_time_offset(token, int(last_off))
            if err:
                problems.append({"kind": "offset_restore", "severity": "high", "detail": err})
            else:
                current_offset = int(payload.get("offset_seconds", last_off))
                actions.append({"kind": "restore", "offset_seconds": current_offset,
                                "time": payload.get("time"), "real_time": payload.get("real_time")})
                notices.append(f"检测到服务器偏移被重置，已自动恢复为 {fmt_offset(current_offset)}"
                               f"（{off_state.get('last_label') or '上次已应用的值'}）")
                if offset_payload is not None:
                    offset_payload.update(payload)
                last_off = current_offset
                restore_error = None

    # 2) 找出累计 2 份有效 on_field 表单的非作废场次（不要求不同队伍）。
    if matches is None or completed is None:
        return {"schedule_ready": False, "current_seconds": current_offset,
                "applied_count": len(off_state.get("applied") or {}),
                "actions": actions, "pending": []}, actions, problems, notices

    candidate_labels = []
    for label, reports in completed.items():
        if len(reports) < REPORT_THRESHOLD:
            continue
        if label in NON_MATCH_LABELS or label in off_state["ignored"]:
            continue
        if label in off_state["applied"] or label in off_state["skipped_older"]:
            continue
        info = matches.get(label)
        if info is None:
            if label not in off_state["unmatched"]:
                off_state["unmatched"].append(label)
                problems.append({"kind": "offset_no_match", "severity": "medium",
                                 "detail": f"场次「{label}」已收到 {len(reports)} 份有效赛中表单（{len(set(reports))} 支不同队伍），但今日赛程中没有该场次，无法计算偏移（赛程可能尚未导入）"})
            continue
        if info.get("end") is None:
            if label not in off_state["missing_time"]:
                off_state["missing_time"].append(label)
                problems.append({"kind": "offset_no_time", "severity": "medium",
                                 "detail": f"场次「{label}」已收到 {len(reports)} 份有效赛中表单（{len(set(reports))} 支不同队伍），但赛程没有 scheduled_at，无法计算偏移"})
            continue
        candidate_labels.append(label)

    candidate_labels.sort(key=lambda x: matches[x]["order"])
    calc_now = utc_now()
    for label in candidate_labels:
        if label in off_state["applied"] or label in off_state["skipped_older"]:
            continue
        info = matches[label]
        order = int(info["order"])
        if order <= int(off_state.get("last_order", -1)):
            off_state["skipped_older"].append(label)
            notices.append(f"场次「{label}」的偏移计算已过期（赛程上早于已应用的「{off_state.get('last_label')}」），跳过")
            continue
        if not token:
            problems.append({"kind": "offset_apply", "severity": "high",
                             "detail": f"场次「{label}」已收到 {len(completed[label])} 份有效赛中表单，但管理员未登录，无法修改偏移"})
            break
        target = int(round((info["end"] - calc_now).total_seconds()))
        if abs(target) > MAX_OFFSET_SECONDS:
            if label not in off_state["out_of_range"]:
                off_state["out_of_range"].append(label)
                problems.append({"kind": "offset_range", "severity": "high",
                                 "detail": f"场次「{label}」计算出的偏移 {fmt_offset(target)} 超出 ±7 天，未应用"})
            continue
        payload, err = put_time_offset(token, target)
        if err:
            problems.append({"kind": "offset_apply", "severity": "high",
                             "detail": f"场次「{label}」已收到 {len(completed[label])} 份有效赛中表单，但修改偏移失败：{err}"})
            break
        before_offset = current_offset
        actual = int(payload.get("offset_seconds", target))
        if actual != target:
            problems.append({"kind": "offset_verify", "severity": "high",
                             "detail": f"场次「{label}」偏移设置后回读不一致：期望 {fmt_offset(target)}，实际 {fmt_offset(actual)}"})
            break
        current_offset = actual
        expected = sorted(set(str(x) for x in (info.get("teams") or [])))
        reported = sorted(set(str(x) for x in completed[label]))
        unexpected = sorted(set(reported) - set(expected))
        missing = sorted(set(expected) - set(reported))
        mismatch = bool(unexpected)
        entry = {
            "match_label": label,
            "order": order,
            "teams_reported": reported,
            "teams_expected": expected,
            "teams_missing": missing,
            "teams_unexpected": unexpected,
            "reports": len(completed[label]),
            "scheduled_start": info["start"].astimezone().isoformat(timespec="seconds") if info.get("start") else None,
            "scheduled_end": info["end"].astimezone().isoformat(timespec="seconds"),
            "before_offset": before_offset,
            "offset_seconds": actual,
            "time": payload.get("time"),
            "real_time": payload.get("real_time"),
            "applied_at": now_iso(),
            "team_mismatch": mismatch,
        }
        off_state["applied"][label] = entry
        for bucket in ("unmatched", "missing_time"):
            if label in off_state[bucket]:
                off_state[bucket].remove(label)
        off_state["last_offset_seconds"] = actual
        off_state["last_label"] = label
        off_state["last_order"] = max(order, int(off_state.get("last_order", -1)))
        actions.append({"kind": "apply", **entry})
        append_line(OFFSETS_FILE, json.dumps(entry, ensure_ascii=False))
        notices.append(f"场次「{label}」已收到 {len(completed[label])} 份有效赛中表单（{len(reported)} 支不同队伍）：逻辑时间对齐到该场赛程结束 {fmt_local(info['end'])}，"
                       f"服务器偏移由 {fmt_offset(before_offset)} 调整为 {fmt_offset(actual)}")
        if mismatch:
            problems.append({"kind": "offset_team_mismatch", "severity": "medium",
                             "detail": f"场次「{label}」出现赛程外队伍 {unexpected}（收到 {len(completed[label])} 份表单；赛程登记 {expected}），已按 {REPORT_THRESHOLD} 份表单触发偏移"})
        if offset_payload is not None:
            offset_payload.update(payload)
        last_off = actual

    pending = []
    for label, reports in completed.items():
        if len(reports) >= REPORT_THRESHOLD and label not in off_state["applied"] \
                and label not in off_state["skipped_older"] and label not in NON_MATCH_LABELS:
            pending.append(label)
    applied = off_state.get("applied") or {}
    last_applied = None
    if applied:
        try:
            last_applied = list(applied.values())[-1]
        except IndexError:
            last_applied = None
    summary = {
        "current_seconds": current_offset,
        "logical_time": (offset_payload or {}).get("time") or health.get("time"),
        "real_time": (offset_payload or {}).get("real_time") or health.get("real_time"),
        "schedule_ready": bool(matches),
        "schedule_matches": len(matches),
        "schedule_timed": sum(1 for m in matches.values() if m.get("end") is not None),
        "completed_labels": sorted(l for l, t in completed.items()
                                   if len(t) >= REPORT_THRESHOLD and l not in NON_MATCH_LABELS),
        "applied_count": len(applied),
        "last_applied": last_applied,
        "actions": actions,
        "pending": sorted(pending),
        "unmatched": off_state.get("unmatched", []),
        "missing_time": off_state.get("missing_time", []),
    }
    return summary, actions, problems, notices


def build_offset_view(off_state: dict, matches, completed, current_offset,
                      offset_payload, health) -> dict:
    """只读快照：DSH 轮询和守护进程共用，不修改偏移。"""
    matches = matches or {}
    completed = completed or {}
    off_state = off_state or offset_defaults()
    applied = off_state.get("applied") or {}
    pending = []
    for label, reports in completed.items():
        if len(reports) >= REPORT_THRESHOLD and label not in applied \
                and label not in (off_state.get("skipped_older") or []) \
                and label not in NON_MATCH_LABELS:
            pending.append(label)
    last_applied = None
    if applied:
        try:
            last_applied = list(applied.values())[-1]
        except IndexError:
            last_applied = None
    return {
        "current_seconds": current_offset,
        "logical_time": (offset_payload or {}).get("time") or (health or {}).get("time"),
        "real_time": (offset_payload or {}).get("real_time") or (health or {}).get("real_time"),
        "schedule_ready": bool(matches),
        "schedule_matches": len(matches),
        "schedule_timed": sum(1 for m in matches.values() if m.get("end") is not None),
        "completed_labels": sorted(l for l, t in completed.items()
                                   if len(t) >= REPORT_THRESHOLD and l not in NON_MATCH_LABELS),
        "applied_count": len(applied),
        "last_applied": last_applied,
        "pending": sorted(pending),
        "unmatched": off_state.get("unmatched", []),
        "missing_time": off_state.get("missing_time", []),
        "actions": [],
    }


# ---------------------------------------------------------------- 一轮监测
def format_problem(p: dict) -> str:
    tag = {"high": "ALERT", "medium": "WARN", "info": "INFO"}.get(p["severity"], "INFO")
    return f"{tag} {p['kind']}: {p['detail']}"


def format_form_line(item: dict) -> str:
    return (f"FORM #{item['id']} 类型={item['form_label']}({item['form_type']}) "
            f"提交人={item['submitter']} 队伍={item['team_key']} {item['team_name']} "
            f"场次={item['match_display']} 上传={item['created_at_local']} "
            f"状态={'已被后续上传替换' if item['is_superseded'] else '有效'} 冲突={item['conflict_state']}")


def run_tick(timeout: float = 12.0) -> dict:
    ensure_dir()
    state = load_json(STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    problems = []
    notices = []
    now = now_iso()

    def problem(kind, severity, detail):
        problems.append({"kind": kind, "severity": severity, "detail": detail})

    # 健康
    local = check_health(LOCAL_HEALTH, min(timeout, 6.0))
    if not local["ok"]:
        problem("local_health", "high",
                f"本地 /api/health 异常：{local.get('error') or '未知'}（{local['url']}，{local['latency_ms']}ms）")
    public_health = check_health(PUBLIC_HEALTH, timeout)
    if not public_health["ok"]:
        problem("public_health", "high",
                f"公网 /api/health 异常：{public_health.get('error') or '未知'}（{public_health['url']}，{public_health['latency_ms']}ms）")
    public_home = check_home(PUBLIC_HOME, timeout)
    if not public_home["ok"]:
        problem("public_home", "high",
                f"公网首页异常：{public_home.get('error') or '未知'}（{public_home['url']}，{public_home['latency_ms']}ms）")
    cloudflared = check_cloudflared()
    if not cloudflared["ok"]:
        problem("cloudflared", "high", f"隧道进程异常：{cloudflared.get('error')}")

    # 隧道 / 访问日志增量
    t_err, t_warn, t_offset, t_missing = scan_tunnel_log(state)
    if t_missing:
        problem("tunnel_log", "medium", f"隧道日志不存在：{TUNNEL_LOG}")
    if t_err or t_warn:
        buckets = {}
        for e in t_err + t_warn:
            buckets[e["bucket"]] = buckets.get(e["bucket"], 0) + 1
        desc = "，".join(f"{BUCKET_CN.get(k, k)}×{v}" for k, v in buckets.items())
        problem("tunnel_log", "high" if t_err else "medium",
                f"隧道日志新增 error={len(t_err)} warn={len(t_warn)}（{desc}）")
        for e in (t_err + t_warn)[:5]:
            problem("tunnel_log_item", "info",
                    f"{e['time']} [{e['level']}/{BUCKET_CN.get(e['bucket'], e['bucket'])}] "
                    f"{e['message']}" + (f" | {e['error']}" if e["error"] else ""))
    a_bad, a_lines, a_path, a_offset, a_missing = scan_access_log(state)
    if a_bad:
        problem("access_5xx", "high", f"访问日志新增 5xx {len(a_bad)} 条（{a_path}）")
        for line in a_bad[:5]:
            problem("access_5xx_item", "info", line)
    elif a_missing:
        problem("access_log", "info", f"今日访问日志不存在：{a_path}")

    # 管理接口（查配置、冲突、偏移）
    token, token_err = login_admin()
    if token_err:
        problem("admin_login", "medium", token_err)
    form_labels, field_defs, cfg_err = (None, None, "管理员未登录")
    if token:
        form_labels, field_defs, cfg_err = get_config(token)
        if cfg_err:
            problem("admin_config", "medium", cfg_err)
    conflict_map, total_conflicts, conflict_err = (None, None, "管理员未登录")
    if token:
        conflict_map, total_conflicts, conflict_err = get_conflicts(token)
        if conflict_err:
            problem("admin_conflicts", "medium", conflict_err)

    # 新表单（直接读库，管理接口挂了也能发现上传）
    last_id = int(state.get("last_submission_id") or 0)
    try:
        new_rows, new_last_id, max_id, db_reset = load_new_submissions(last_id)
    except sqlite3.Error as exc:
        new_rows, new_last_id, max_id, db_reset = [], last_id, last_id, False
        problem("db_read", "high", f"读取 raw_response 失败：{exc}")
    if db_reset:
        notices.append(f"检测到数据库编号回退（旧 last_id={last_id}，当前 max_id={max_id}），按新库重新开始识别表单")
    new_forms = enrich_new_forms(new_rows, conflict_map, form_labels, field_defs)
    if new_forms and conflict_map is None:
        problem("new_forms_conflicts", "medium",
                f"有新表单 {len(new_forms)} 份，但无法查询冲突：{conflict_err}")
    for item in new_forms:
        append_line(SUBMISSIONS_FILE, json.dumps(item, ensure_ascii=False))

    # 偏移：由本地守护进程负责修改；DSH 轮询只读取并播报，不再直接改偏移。
    matches, completed, db_err = load_match_state()
    if db_err:
        problem("db_matches", "high", db_err)
    offset_payload, offset_err = get_time_offset(token, local)
    if token and offset_err:
        problem("admin_time_offset", "medium", offset_err)
    current_offset = None
    if isinstance(offset_payload, dict):
        current_offset = offset_payload.get("offset_seconds")
    if current_offset is None:
        current_offset = local.get("time_offset_seconds")

    # 本地守护进程的新增动作/问题（每 5 分钟播报一次）
    daemon_events = read_jsonl(DAEMON_FILE)
    last_daemon = int(state.get("last_daemon_event") or 0)
    if len(daemon_events) < last_daemon:
        last_daemon = 0
    for ev in daemon_events[last_daemon:]:
        ev_notices = ev.get("notices") or []
        for n in ev_notices:
            notices.append("守护：" + str(n))
        if not ev_notices:
            for a in ev.get("actions") or []:
                notices.append(f"本地偏移守护已应用：场次「{a.get('match_label')}」"
                               f"服务器偏移 {fmt_offset(a.get('before_offset'))}→{fmt_offset(a.get('offset_seconds'))}，"
                               f"赛程结束 {fmt_local(a.get('scheduled_end'))}")
        for p in ev.get("problems") or []:
            problems.append({
                "kind": "daemon_" + str(p.get("kind") or "problem"),
                "severity": p.get("severity") or "high",
                "detail": "本地偏移守护：" + str(p.get("detail") or ""),
            })
    state["last_daemon_event"] = len(daemon_events)

    # 与本地守护进程串行地合并状态：保留磁盘上最新的 offset 字段。
    lock_fd = acquire_file_lock(STATE_LOCK, 30.0)
    save_error = None
    if lock_fd is None:
        save_error = "无法获取状态文件锁，本轮状态未保存"
        problem("state_lock", "high", save_error)
    else:
        latest = load_json(STATE_FILE, {})
        if isinstance(latest, dict):
            for key in ("offset", "last_offset_summary"):
                if key in latest:
                    state[key] = latest[key]
    offset_summary = build_offset_view(
        state.get("offset") or offset_defaults(), matches, completed,
        current_offset, offset_payload, local,
    )

    # 汇总
    state["started"] = state.get("started") or now
    state["checks"] = int(state.get("checks", 0)) + 1
    state["alerts"] = int(state.get("alerts", 0)) + sum(
        1 for p in problems if p["severity"] in ("high", "medium"))
    severe = [p for p in problems if p["severity"] in ("high", "medium")]
    ok = not severe
    if ok:
        state["ok_checks"] = int(state.get("ok_checks", 0)) + 1
        state["last_ok"] = now
        state["consecutive_fail"] = 0
    else:
        state["consecutive_fail"] = int(state.get("consecutive_fail", 0)) + 1
    state["last_check"] = now
    state["tunnel_offset"] = t_offset
    state["access_log_path"] = a_path
    state["access_offset"] = a_offset
    state["last_submission_id"] = max(new_last_id, int(state.get("last_submission_id") or 0))

    record = {
        "time": now,
        "ok": ok,
        "local_health": local,
        "public_health": public_health,
        "public_home": public_home,
        "cloudflared": cloudflared,
        "tunnel_log": {"errors": len(t_err), "warns": len(t_warn),
                       "items": (t_err + t_warn)[:10]},
        "access_log": {"new_lines": a_lines, "new_5xx": len(a_bad), "items": a_bad[:10]},
        "new_forms": new_forms,
        "conflicts": {"available": conflict_map is not None,
                      "total_conflicts": total_conflicts},
        "offset": offset_summary,
        "problems": problems,
        "notices": notices,
    }
    for key in ("local_health", "public_health", "public_home"):
        if isinstance(record.get(key), dict):
            record[key].pop("body", None)
    if lock_fd is not None:
        write_json(STATE_FILE, state)
        release_file_lock(lock_fd)
    append_line(CHECKS_FILE, json.dumps(record, ensure_ascii=False))
    for p in severe:
        append_line(ALERTS_FILE, json.dumps({"time": now, **p}, ensure_ascii=False))

    line = format_tick(record)
    append_line(LOG_FILE, line)
    for p in problems:
        append_line(LOG_FILE, "  " + format_problem(p))
    write_json(STATUS_FILE, {"state": state, "last": record})
    return record


def format_tick(record: dict) -> str:
    def h(x: dict) -> str:
        if x.get("ok"):
            return f"200/{x['latency_ms']}ms"
        return f"FAIL({x.get('status') or '-'}/{x.get('latency_ms')}ms:{x.get('error')})"

    cf = record["cloudflared"]
    try:
        when = fmt_local(record["time"])
    except Exception:
        when = stamp()
    offset = record.get("offset") or {}
    return (
        f"{when} {'OK  ' if record['ok'] else 'FAIL'} "
        f"本地={h(record['local_health'])} 公网health={h(record['public_health'])} "
        f"公网首页={h(record['public_home'])} "
        f"cloudflared={'pid=' + ','.join(map(str, cf['pids'])) if cf['ok'] else 'MISSING'} "
        f"隧道日志新增error/warn={record['tunnel_log']['errors']}/{record['tunnel_log']['warns']} "
        f"访问5xx新增={record['access_log']['new_5xx']} "
        f"新表单={len(record.get('new_forms') or [])} "
        f"偏移={fmt_offset(offset.get('current_seconds'))} "
        f"赛程={offset.get('schedule_matches', 0)}场 "
        f"已达标={len(offset.get('completed_labels') or [])}"
    )


def print_tick_report(record: dict) -> None:
    """把一轮记录写成给 AI 会话直接引用的中文摘要。"""
    print(format_tick(record))
    for item in record.get("new_forms") or []:
        print(format_form_line(item))
        for conflict in item.get("conflicts") or []:
            print("    冲突字段: " + conflict)
    for p in record.get("problems") or []:
        print("    " + format_problem(p))
    for n in record.get("notices") or []:
        print("    NOTICE " + n)
    offset = record.get("offset") or {}
    print(f"    OFFSET 当前={fmt_offset(offset.get('current_seconds'))} "
          f"逻辑={offset.get('logical_time')} 赛程场次={offset.get('schedule_matches', 0)} "
          f"已应用={offset.get('applied_count', 0)} "
          f"等待/未匹配={offset.get('pending') or []}/{offset.get('unmatched') or []}")


# ---------------------------------------------------------------- 本地偏移守护
def run_offset_cycle(timeout: float = 12.0) -> dict:
    """一分钟一次：只检查表单/赛程并把偏移改对；不更新 DSH 表单游标。"""
    ensure_dir()
    now = now_iso()
    problems, notices, actions = [], [], []
    local = check_health(LOCAL_HEALTH, min(timeout, 6.0))
    if not local.get("ok"):
        problems.append({
            "kind": "daemon_local_health", "severity": "high",
            "detail": f"本地 /api/health 异常：{local.get('error') or '未知'}（{local.get('latency_ms')}ms）",
        })
    token, token_err = login_admin(timeout=min(timeout, 8.0))
    if token_err:
        problems.append({"kind": "daemon_admin_login", "severity": "high", "detail": token_err})
    offset_payload, offset_err = (None, None)
    if token:
        offset_payload, offset_err = get_time_offset(token, local)
        if offset_err and not isinstance(offset_payload, dict):
            problems.append({"kind": "daemon_time_offset", "severity": "high", "detail": offset_err})
    current_offset = None
    if isinstance(offset_payload, dict):
        current_offset = offset_payload.get("offset_seconds")
    if current_offset is None:
        current_offset = local.get("time_offset_seconds")
    matches, completed, db_err = load_match_state()
    if db_err:
        problems.append({"kind": "daemon_db_matches", "severity": "high", "detail": db_err})

    lock_fd = acquire_file_lock(STATE_LOCK, 30.0)
    if lock_fd is None:
        problems.append({"kind": "daemon_state_lock", "severity": "high",
                         "detail": "无法获取状态文件锁，本轮偏移未处理"})
        offset_summary = build_offset_view(offset_defaults(), matches, completed,
                                           current_offset, offset_payload, local)
    else:
        try:
            state = load_json(STATE_FILE, {})
            if not isinstance(state, dict):
                state = {}
            offset_summary, actions, off_problems, off_notices = process_offset(
                state, token, matches, completed, current_offset, offset_payload, local
            )
            problems.extend(off_problems)
            notices.extend(off_notices)
            state["last_offset_summary"] = {
                k: v for k, v in offset_summary.items() if k != "actions"
            }
            write_json(STATE_FILE, state)
        finally:
            release_file_lock(lock_fd)

    # 每轮都按当前逻辑时间重算一次资格赛标记；只有变化时才写库。
    marks, mark_err = sync_marks(offset_summary.get("current_seconds"))
    if mark_err:
        problems.append({
            "kind": "daemon_auto_marks", "severity": "high", "detail": mark_err,
        })
    marks_summary = None
    if isinstance(marks, dict):
        marks_summary = {
            "changed": marks.get("changed") or [],
            "changed_count": int(marks.get("changed_count") or 0),
            "active_matches": marks.get("active_matches") or [],
            "managed": int(marks.get("managed") or 0),
        }

    severe = [p for p in problems if p.get("severity") in ("high", "medium")]
    event = {
        "time": now,
        "ok": not severe,
        "pid": os.getpid(),
        "local_health": {
            k: local.get(k) for k in ("ok", "status", "latency_ms", "error",
                                      "time_offset_seconds", "time", "real_time")
        },
        "current_seconds": offset_summary.get("current_seconds"),
        "logical_time": offset_summary.get("logical_time"),
        "applied_count": offset_summary.get("applied_count", 0),
        "actions": actions,
        "problems": problems,
        "notices": notices,
        "marks": marks_summary,
    }
    append_line(DAEMON_FILE, json.dumps(event, ensure_ascii=False))
    local_txt = (f"200/{local.get('latency_ms')}ms" if local.get("ok")
                 else f"FAIL({local.get('error') or '-'})")
    line = (f"{fmt_local(now)} {'OK  ' if event['ok'] else 'FAIL'} "
            f"本地={local_txt} 偏移={fmt_offset(offset_summary.get('current_seconds'))} "
            f"已应用={offset_summary.get('applied_count', 0)} "
            f"动作={len(actions)} 问题={len(problems)}")
    append_line(DAEMON_LOG, line)
    for p in problems:
        append_line(DAEMON_LOG, "  " + format_problem(p))
    for n in notices:
        append_line(DAEMON_LOG, "  NOTICE " + n)
    if marks_summary and (marks_summary.get("changed_count") or marks_summary.get("managed")):
        append_line(
            DAEMON_LOG,
            f"  MARKS 变更={marks_summary.get('changed_count')} "
            f"活跃资格赛场次={marks_summary.get('active_matches')} "
            f"管理队伍={marks_summary.get('managed')}",
        )
        for change in marks_summary.get("changed") or []:
            append_line(
                DAEMON_LOG,
                f"    {change.get('team_key')} {change.get('from')} -> {change.get('to')}",
            )
    return event


def run_daemon(until_iso: str | None, timeout: float = 12.0) -> int:
    """本地常驻：每 60 秒一轮，直到 --until（默认持续到当天结束）。"""
    ensure_dir()
    lock_fd = acquire_file_lock(DAEMON_LOCK, 0.0)
    if lock_fd is None:
        append_line(DAEMON_LOG, f"{stamp()} 已有本地偏移守护进程在运行，退出")
        return 1
    until = parse_dt(until_iso) if until_iso else None
    if until is not None and until.tzinfo is None:
        until = until.astimezone()
    status = {
        "running": True, "pid": os.getpid(), "started": now_iso(),
        "until": until.isoformat(timespec="seconds") if until else None,
        "cycles": 0, "ok_cycles": 0, "fail_cycles": 0,
        "last_cycle": None, "last_event": None,
    }
    write_json(DAEMON_STATUS, status)
    try:
        DAEMON_PID.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass
    append_line(DAEMON_LOG, f"{stamp()} DAEMON START pid={os.getpid()} "
                             f"until={until.isoformat(timespec='seconds') if until else '不限'}")
    rc = 0
    try:
        while True:
            if until is not None and now_local() >= until:
                break
            event = run_offset_cycle(timeout=timeout)
            st = load_json(DAEMON_STATUS, {})
            if not isinstance(st, dict):
                st = {}
            st["running"] = True
            st["cycles"] = int(st.get("cycles") or 0) + 1
            if event.get("ok"):
                st["ok_cycles"] = int(st.get("ok_cycles") or 0) + 1
            else:
                st["fail_cycles"] = int(st.get("fail_cycles") or 0) + 1
            st["last_cycle"] = event.get("time")
            st["last_event"] = event
            write_json(DAEMON_STATUS, st)
            if until is not None:
                remaining = (until - now_local()).total_seconds()
                if remaining <= 0:
                    break
                time.sleep(min(60.0, remaining))
            else:
                time.sleep(60.0)
    except KeyboardInterrupt:
        append_line(DAEMON_LOG, f"{stamp()} DAEMON STOP pid={os.getpid()} reason=KeyboardInterrupt")
    except Exception as exc:
        append_line(DAEMON_LOG, f"{stamp()} DAEMON CRASH pid={os.getpid()} {type(exc).__name__}: {exc}")
        rc = 1
    finally:
        st = load_json(DAEMON_STATUS, {})
        if not isinstance(st, dict):
            st = {}
        st["running"] = False
        st["stopped"] = now_iso()
        write_json(DAEMON_STATUS, st)
        try:
            DAEMON_PID.unlink()
        except OSError:
            pass
        append_line(DAEMON_LOG, f"{stamp()} DAEMON EXIT pid={os.getpid()} rc={rc}")
        release_file_lock(lock_fd)
    return rc


# ---------------------------------------------------------------- 展示
def print_status() -> int:
    data = load_json(STATUS_FILE, None)
    if not data:
        print("尚无监测记录（logs/event-monitor/status.json 不存在）")
    else:
        st = data["state"]
        rec = data["last"]
        print(f"最近检查：{rec['time']} 结果：{'正常' if rec['ok'] else '异常'}")
        print(f"累计检查 {st.get('checks')} 次，正常 {st.get('ok_checks', 0)} 次，"
              f"连续异常 {st.get('consecutive_fail', 0)} 次，告警条目 {st.get('alerts', 0)} 条")
        print(f"开始监测：{st.get('started')}  最近正常：{st.get('last_ok')}")
        print(format_tick(rec))
        for item in rec.get("new_forms") or []:
            print(format_form_line(item))
        for p in rec.get("problems", []):
            print("  " + format_problem(p))
        for n in rec.get("notices", []):
            print("  NOTICE " + n)
        offset = rec.get("offset") or {}
        print(f"  偏移：当前={fmt_offset(offset.get('current_seconds'))} 逻辑={offset.get('logical_time')} "
              f"赛程={offset.get('schedule_matches', 0)} 已应用={offset.get('applied_count', 0)}")
        if offset.get("last_applied"):
            la = offset["last_applied"]
            print(f"  最近应用：{la.get('match_label')} {fmt_offset(la.get('offset_seconds'))} "
                  f"赛程结束={fmt_local(la.get('scheduled_end'))} 应用时刻={la.get('applied_at')}")
    daemon = load_json(DAEMON_STATUS, {})
    if isinstance(daemon, dict) and daemon:
        print(f"本地偏移守护：{'运行中' if daemon.get('running') else '未运行'} pid={daemon.get('pid')} "
              f"周期={daemon.get('cycles', 0)} 正常={daemon.get('ok_cycles', 0)} "
              f"失败={daemon.get('fail_cycles', 0)} 最近={daemon.get('last_cycle')} "
              f"直到={daemon.get('until')}")
    if not data:
        return 1
    return 0


def read_jsonl(path: Path):
    items = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    items.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return items


def build_summary() -> dict:
    checks = read_jsonl(CHECKS_FILE)
    submissions = read_jsonl(SUBMISSIONS_FILE)
    offsets = read_jsonl(OFFSETS_FILE)
    alerts = read_jsonl(ALERTS_FILE)
    daemon_events = read_jsonl(DAEMON_FILE)
    state = load_json(STATE_FILE, {})
    if not checks:
        return {"ok": False, "message": "尚无监测记录"}
    total = len(checks)
    okn = sum(1 for r in checks if r.get("ok"))

    def lat(key: str):
        vals = [r[key]["latency_ms"] for r in checks
                if isinstance(r.get(key), dict) and r[key].get("latency_ms") is not None]
        return (min(vals), sum(vals) // len(vals), max(vals)) if vals else None
    return {
        "ok": True,
        "started": state.get("started"),
        "last_check": checks[-1].get("time"),
        "checks": total,
        "ok_checks": okn,
        "failed_checks": total - okn,
        "consecutive_fail": state.get("consecutive_fail", 0),
        "latency_ms": {k: lat(k) for k in ("local_health", "public_health", "public_home")},
        "new_forms": len(submissions),
        "form_types": {t: sum(1 for s in submissions if s.get("form_type") == t)
                       for t in sorted({s.get("form_type") for s in submissions})},
        "new_form_detail": [
            {k: s.get(k) for k in ("id", "form_type", "form_label", "submitter", "team_key",
                                   "team_name", "match_display", "created_at_local",
                                   "is_superseded", "conflict_state", "conflicts")}
            for s in submissions[-200:]
        ],
        "offsets_applied": len(offsets),
        "offset_actions": offsets,
        "alerts": alerts,
        "daemon_cycles": len(daemon_events),
        "daemon_ok_cycles": sum(1 for e in daemon_events if e.get("ok")),
        "daemon_last": daemon_events[-1].get("time") if daemon_events else None,
        "current": state.get("last_offset_summary")
                   or (checks[-1].get("offset") if checks else None),
    }


def print_summary(as_json: bool = False) -> int:
    data = build_summary()
    if not data.get("ok"):
        print(data.get("message") or "尚无监测记录")
        return 1
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print(f"监测时段：{data['started']} → {data['last_check']}")
    print(f"检查 {data['checks']} 次，正常 {data['ok_checks']} 次，异常 {data['failed_checks']} 次，"
          f"连续异常 {data['consecutive_fail']} 次")
    print(f"本地偏移守护 {data.get('daemon_cycles', 0)} 次，正常 {data.get('daemon_ok_cycles', 0)} 次，"
          f"最近 {data.get('daemon_last') or '-'}")
    for key, cn in (("local_health", "本地health"), ("public_health", "公网health"),
                    ("public_home", "公网首页")):
        v = data["latency_ms"].get(key)
        print(f"延迟(最小/平均/最大 ms) {cn}：{v if v else '-'}")
    print(f"新表单 {data['new_forms']} 份：" + "，".join(
        f"{k or '未知'}×{v}" for k, v in (data.get("form_types") or {}).items()))
    for s in data.get("new_form_detail") or []:
        print(f"  #{s.get('id')} {s.get('created_at_local')} {s.get('form_label')} "
              f"提交人={s.get('submitter')} 队伍={s.get('team_key')} {s.get('team_name')} "
              f"场次={s.get('match_display')} 冲突={s.get('conflict_state')}")
        for c in s.get("conflicts") or []:
            print("      冲突字段: " + c)
    print(f"偏移应用 {data['offsets_applied']} 次：")
    for a in data.get("offset_actions") or []:
        print(f"  {a.get('applied_at')} {a.get('match_label')} "
              f"偏移={fmt_offset(a.get('offset_seconds'))} 赛程结束={fmt_local(a.get('scheduled_end'))}")
    alerts = data.get("alerts") or []
    if alerts:
        print(f"告警 {len(alerts)} 条：")
        for a in alerts[-50:]:
            print(f"  {a.get('time')} [{a.get('severity')}] {a.get('kind')}: {a.get('detail')}")
    else:
        print("告警：无")
    return 0


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="SCOUTING_SERVE 比赛日监测")
    parser.add_argument("--tick", action="store_true", help="执行一轮监测并输出摘要（默认）")
    parser.add_argument("--status", action="store_true", help="打印最新状态")
    parser.add_argument("--summary", action="store_true", help="打印累计汇总（收尾报告）")
    parser.add_argument("--json", action="store_true", help="与 --summary 合用，输出 JSON")
    parser.add_argument("--daemon", action="store_true", help="本地守护：每 60 秒检查并修改偏移")
    parser.add_argument("--until", default=None, help="守护停止时间（ISO 本地时间，如 2026-12-27T20:05:00）")
    parser.add_argument("--timeout", type=float, default=12.0, help="公网探测超时秒数（默认 12）")
    args = parser.parse_args(argv)
    if args.status:
        return print_status()
    if args.summary:
        return print_summary(args.json)
    if args.daemon:
        return run_daemon(args.until, timeout=args.timeout)
    rec = run_tick(timeout=args.timeout)
    print_tick_report(rec)
    return 0 if rec["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
