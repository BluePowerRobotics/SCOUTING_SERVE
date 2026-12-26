#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SCOUTING_SERVE 服务器与公网通道监测（只读旁路，不改服务、不重启进程）。

每 10 分钟由 DSH 计划任务调用一次：
    python scripts/serve_monitor.py --once

人工查看：
    python scripts/serve_monitor.py --status    # 最新状态
    python scripts/serve_monitor.py --summary   # 累计汇总（用于收尾汇报）

监测项：
  1. 本地 http://127.0.0.1:8000/api/health   —— 200 且 status=ok、db=ok
  2. 公网 https://scouting.bluepowerrobotics.org.cn/api/health —— 同上
  3. 公网首页 /                              —— 200 且返回真实前端页面，非 Cloudflare 错误页
  4. cloudflared.exe 进程是否存在
  5. logs/tunnel-named.log                   —— 自上次检查以来新增 error / warn
  6. logs/access-YYYYMMDD.log                —— 自上次检查以来新增 5xx

输出文件（均在 logs/monitor/，已被 .gitignore 排除）：
  checks.jsonl   每次检查一行 JSON（完整结果）
  alerts.jsonl   每条异常一行 JSON
  monitor.log    人读的运行日志
  status.json    最新一次检查 + 累计计数
  state.json     跨次检查内部状态（文件偏移、累计计数）

退出码：0 全部正常；2 有异常（标准输出含 ALERT 行）。
纯标准库，无第三方依赖。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / "logs"
MON = LOGS / "monitor"
STATE_FILE = MON / "state.json"
STATUS_FILE = MON / "status.json"
CHECKS_FILE = MON / "checks.jsonl"
ALERTS_FILE = MON / "alerts.jsonl"
LOG_FILE = MON / "monitor.log"
TUNNEL_LOG = LOGS / "tunnel-named.log"
TUNNEL_URL_FILE = ROOT / "deploy" / "tunnel-url.txt"

LOCAL_HEALTH = "http://127.0.0.1:8000/api/health"
PUBLIC_BASE = "https://scouting.bluepowerrobotics.org.cn"
PUBLIC_HEALTH = PUBLIC_BASE + "/api/health"
PUBLIC_HOME = PUBLIC_BASE + "/"

# Cloudflare 错误页/中转页标志（正常首页不会出现这些字样）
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
    "origin": "回源失败",
    "conn": "隧道连接",
    "dns": "DNS 解析",
    "req_abort": "客户端中断",
    "tls": "TLS/证书",
    "other": "其他",
}


# ---------------------------------------------------------------- 小工具

def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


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


def ms_since(t0: float) -> int:
    return int(round((time.perf_counter() - t0) * 1000))


# ---------------------------------------------------------------- HTTP 探针

def http_get(url: str, timeout: float):
    """返回 {status, latency_ms, body(bytes), error}，不抛异常。"""
    t0 = time.perf_counter()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "scouting-monitor/1.0",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return {
                "status": int(resp.status),
                "latency_ms": ms_since(t0),
                "body": body,
                "error": None,
            }
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return {
            "status": int(exc.code),
            "latency_ms": ms_since(t0),
            "body": body,
            "error": None,
        }
    except Exception as exc:  # URLError / timeout / ssl / connection refused ...
        return {
            "status": None,
            "latency_ms": ms_since(t0),
            "body": b"",
            "error": f"{type(exc).__name__}: {exc}",
        }


def check_health(url: str, timeout: float) -> dict:
    r = http_get(url, timeout)
    item = {
        "url": url,
        "status": r["status"],
        "latency_ms": r["latency_ms"],
        "ok": False,
        "error": r["error"],
    }
    if r["error"]:
        return item
    if r["status"] != 200:
        item["error"] = f"HTTP {r['status']}"
        return item
    try:
        data = json.loads(r["body"].decode("utf-8", "replace"))
    except ValueError:
        item["error"] = "响应不是合法 JSON"
        return item
    item["status_field"] = data.get("status")
    item["db"] = data.get("db")
    item["config_ver"] = data.get("config_ver")
    item["schema_ver"] = data.get("schema_ver")
    if data.get("status") == "ok" and data.get("db") == "ok":
        item["ok"] = True
    else:
        item["error"] = f"健康字段异常: status={data.get('status')!r} db={data.get('db')!r}"
    return item


def check_home(url: str, timeout: float) -> dict:
    r = http_get(url, timeout)
    item = {
        "url": url,
        "status": r["status"],
        "latency_ms": r["latency_ms"],
        "ok": False,
        "error": r["error"],
    }
    if r["error"]:
        return item
    if r["status"] != 200:
        item["error"] = f"HTTP {r['status']}"
        return item
    body = r["body"].decode("utf-8", "replace")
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


# ---------------------------------------------------------------- 进程检查

def check_cloudflared() -> dict:
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq cloudflared.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=10,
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
    """从 offset 开始读取完整行；返回 (lines, new_offset)。文件被截断时从头读。"""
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
    # 只处理以换行结尾的完整行，避免读到半行
    cut = data.rfind(b"\n")
    if cut < 0:
        return [], offset
    chunk = data[:cut + 1]
    lines = chunk.decode("utf-8", "replace").splitlines()
    return lines, offset + len(chunk)


def scan_tunnel_log(state: dict):
    """返回 (new_errors, new_warns, offset, missing)。首次运行只建立基线。"""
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
        entry = {
            "time": rec.get("time"),
            "level": level,
            "bucket": classify(msg, err),
            "message": msg[:160],
            "error": err[:240],
        }
        if level == "error":
            errors.append(entry)
        else:
            warns.append(entry)
    return errors, warns, new_offset, False


def scan_access_log(state: dict):
    """返回 (new_5xx, new_lines, path_str, offset, missing)。首次运行只建立基线。"""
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


# ---------------------------------------------------------------- 主检查

def run_once(timeout: float = 12.0) -> dict:
    ensure_dir()
    state = load_json(STATE_FILE, {})
    problems: list[dict] = []

    def problem(kind: str, severity: str, detail: str):
        problems.append({"kind": kind, "severity": severity, "detail": detail})

    local = check_health(LOCAL_HEALTH, min(timeout, 6.0))
    if not local["ok"]:
        problem("local_health", "high",
                f"本地 /api/health 异常：{local.get('error') or '未知'}（{local['url']}，{local['latency_ms']}ms）")

    pub_health = check_health(PUBLIC_HEALTH, timeout)
    if not pub_health["ok"]:
        problem("public_health", "high",
                f"公网 /api/health 异常：{pub_health.get('error') or '未知'}（{pub_health['url']}，{pub_health['latency_ms']}ms）")

    pub_home = check_home(PUBLIC_HOME, timeout)
    if not pub_home["ok"]:
        problem("public_home", "high",
                f"公网首页异常：{pub_home.get('error') or '未知'}（{pub_home['url']}，{pub_home['latency_ms']}ms）")

    cf = check_cloudflared()
    if not cf["ok"]:
        problem("cloudflared", "high", f"隧道进程异常：{cf.get('error')}")

    if TUNNEL_URL_FILE.exists():
        try:
            configured = TUNNEL_URL_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            configured = ""
        if configured and configured.rstrip("/") != PUBLIC_BASE:
            problem("tunnel_url_mismatch", "medium",
                    f"deploy/tunnel-url.txt 中的地址 {configured} 与监测域名 {PUBLIC_BASE} 不一致")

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

    ok = not any(p["severity"] in ("high", "medium") for p in problems)

    now = now_iso()
    state["started"] = state.get("started") or now
    state["checks"] = int(state.get("checks", 0)) + 1
    state["alerts"] = int(state.get("alerts", 0)) + len(problems)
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

    record = {
        "time": now,
        "ok": ok,
        "local_health": local,
        "public_health": pub_health,
        "public_home": pub_home,
        "cloudflared": cf,
        "tunnel_log": {
            "errors": len(t_err),
            "warns": len(t_warn),
            "items": (t_err + t_warn)[:10],
        },
        "access_log": {
            "new_lines": a_lines,
            "new_5xx": len(a_bad),
            "items": a_bad[:10],
        },
        "problems": problems,
    }
    for key in ("local_health", "public_health", "public_home"):
        if isinstance(record.get(key), dict):
            record[key].pop("body", None)
    write_json(STATE_FILE, state)
    append_line(CHECKS_FILE, json.dumps(record, ensure_ascii=False))

    for p in problems:
        if p["severity"] in ("high", "medium"):
            append_line(ALERTS_FILE, json.dumps({
                "time": now,
                "kind": p["kind"],
                "severity": p["severity"],
                "detail": p["detail"],
            }, ensure_ascii=False))

    line = format_line(record)
    append_line(LOG_FILE, line)
    write_json(STATUS_FILE, {"state": state, "last": record})
    print(line, flush=True)
    for p in problems:
        tag = {"high": "ALERT", "medium": "WARN", "info": "INFO"}[p["severity"]]
        print(f"{tag} {p['kind']}: {p['detail']}", flush=True)
    return record


def format_line(rec: dict) -> str:
    def h(x: dict) -> str:
        if x.get("ok"):
            return f"200/{x['latency_ms']}ms"
        return f"FAIL({x.get('status') or '-'}/{x.get('latency_ms')}ms:{x.get('error')})"

    cf = rec["cloudflared"]
    when = rec.get("time") or ""
    try:
        when = datetime.fromisoformat(when).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        when = when or stamp()
    return (
        f"{when} {'OK  ' if rec['ok'] else 'FAIL'} "
        f"本地={h(rec['local_health'])} 公网health={h(rec['public_health'])} "
        f"公网首页={h(rec['public_home'])} "
        f"cloudflared={'pid=' + ','.join(map(str, cf['pids'])) if cf['ok'] else 'MISSING'} "
        f"隧道日志新增error/warn={rec['tunnel_log']['errors']}/{rec['tunnel_log']['warns']} "
        f"访问5xx新增={rec['access_log']['new_5xx']}"
    )


# ---------------------------------------------------------------- 展示

def print_status() -> int:
    data = load_json(STATUS_FILE, None)
    if not data:
        print("尚无监测记录（logs/monitor/status.json 不存在）")
        return 1
    st = data["state"]
    rec = data["last"]
    print(f"最近检查：{rec['time']} 结果：{'正常' if rec['ok'] else '异常'}")
    print(f"累计检查 {st.get('checks')} 次，正常 {st.get('ok_checks', 0)} 次，"
          f"连续异常 {st.get('consecutive_fail', 0)} 次，告警条目 {st.get('alerts', 0)} 条")
    print(f"开始监测：{st.get('started')}  最近正常：{st.get('last_ok')}")
    print(format_line(rec))
    for p in rec.get("problems", []):
        print(f"  - [{p['severity']}] {p['kind']}: {p['detail']}")
    return 0


def print_summary() -> int:
    records = []
    try:
        with CHECKS_FILE.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        records.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        print("尚无监测记录（logs/monitor/checks.jsonl 不存在）")
        return 1
    if not records:
        print("尚无监测记录")
        return 1
    total = len(records)
    okn = sum(1 for r in records if r.get("ok"))
    def lat(key: str):
        vals = [r[key]["latency_ms"] for r in records if r.get(key) and r[key].get("latency_ms") is not None]
        if not vals:
            return "-"
        return f"{min(vals)}/{sum(vals)//len(vals)}/{max(vals)}"
    t_err = sum(r["tunnel_log"]["errors"] for r in records)
    t_warn = sum(r["tunnel_log"]["warns"] for r in records)
    a5 = sum(r["access_log"]["new_5xx"] for r in records)
    print(f"监测记录：{records[0]['time']} → {records[-1]['time']}，共 {total} 次，正常 {okn} 次，异常 {total - okn} 次")
    print(f"延迟(最小/平均/最大 ms)：本地health={lat('local_health')} 公网health={lat('public_health')} 公网首页={lat('public_home')}")
    print(f"隧道日志累计新增 error={t_err} warn={t_warn}；访问日志累计新增 5xx={a5}")
    alerts = []
    try:
        with ALERTS_FILE.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        alerts.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    if alerts:
        print(f"告警条目 {len(alerts)} 条：")
        for a in alerts[-20:]:
            print(f"  - {a['time']} [{a['severity']}] {a['kind']}: {a['detail']}")
    else:
        print("告警条目：无")
    return 0


def age_seconds(iso: str | None) -> int:
    if not iso:
        return -1
    try:
        t = datetime.fromisoformat(iso)
    except ValueError:
        return -1
    return int((datetime.now().astimezone() - t.astimezone()).total_seconds())


def print_digest() -> int:
    """只读：报告自上次已读以来的新告警 + 最近一次检查结论（给 AI 会话用）。"""
    last = load_json(STATUS_FILE, None)
    if not last:
        print("NO_DATA")
        return 1
    rec = last.get("last", {})
    st = last.get("state", {})
    marker = load_json(MON / "digest.json", {"reported": 0})
    alerts = []
    try:
        with ALERTS_FILE.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        alerts.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    reported = int(marker.get("reported", 0))
    new_alerts = alerts[reported:]
    if len(alerts) < reported:
        reported = 0
        new_alerts = alerts
    marker["reported"] = len(alerts)
    marker["last_digest"] = now_iso()
    write_json(MON / "digest.json", marker)

    print(f"LAST_CHECK {rec.get('time')} {'OK' if rec.get('ok') else 'FAIL'} "
          f"AGE_SECONDS {age_seconds(rec.get('time'))} "
          f"checks={st.get('checks')} ok_checks={st.get('ok_checks', 0)} "
          f"consecutive_fail={st.get('consecutive_fail', 0)}")
    print(format_line(rec) if rec.get("local_health") else "(无明细)")
    if new_alerts:
        print(f"NEW_ALERTS {len(new_alerts)}")
        for a in new_alerts:
            print(f"  - {a.get('time')} [{a.get('severity')}] {a.get('kind')}: {a.get('detail')}")
        return 2
    print("NO_NEW_ALERTS")
    return 0


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="SCOUTING_SERVE 服务器与公网通道监测")
    parser.add_argument("--once", action="store_true", help="执行一次检查（默认）")
    parser.add_argument("--status", action="store_true", help="打印最新状态")
    parser.add_argument("--summary", action="store_true", help="打印累计汇总")
    parser.add_argument("--digest", action="store_true", help="只读：自上次已读以来的新告警")
    parser.add_argument("--timeout", type=float, default=12.0, help="公网探测超时秒数（默认 12）")
    args = parser.parse_args(argv)

    if args.status:
        return print_status()
    if args.summary:
        return print_summary()
    if args.digest:
        return print_digest()
    rec = run_once(timeout=args.timeout)
    return 0 if rec["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
