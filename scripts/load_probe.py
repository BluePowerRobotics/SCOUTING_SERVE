#!/usr/bin/env python
"""并发压测自证：20 人同时提交会不会炸（只写 scripts/，不碰 backend/frontend）。

测四件事：
  1) 20 线程同时 POST /api/responses（全 on_field，队号各不同）→ 201 数 / 失败文案 / p50·p95·max / 落库条数
  2) 10 读线程（/api/report/overview + /api/teams）+ 10 写线程，持续 15 秒 → 5xx、>3s 慢请求
  3) 10 线程并发传图（10×10 PNG）→ 都 200 且缩略图落盘
  4) 5 线程并发 PATCH 同一份答卷的不同字段 → 字段是否丢（读-合并-写竞态）

隔离：SCOUTING_DATA_ROOT 指向系统临时目录，自起 uvicorn（端口 8011），正式 data/ 零写入。
运行：python scripts/load_probe.py [--keep]
结果：scripts/load_probe_last_run.log（*.log 已被 .gitignore 排除，不入库）
退出码：0 = 全通过；1 = 发现真实并发缺陷；2 = 环境/启动失败（含撞上队友改到一半的语法错误）。
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import zlib
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
LOG_PATH = REPO / "scripts" / "load_probe_last_run.log"
HOST = "127.0.0.1"
PORT = 8011
TIMEOUT_S = 15.0
N_SUBMIT = 20
MIX_SECONDS = 15.0
SLOW_MS = 3000.0
SERVERS = ("database is locked", "SQLITE_BUSY", "sqlite3.OperationalError")

_LOGFILE = None


def log(msg: str = "") -> None:
    print(msg)
    if _LOGFILE is not None:
        _LOGFILE.write(msg + "\n")
        _LOGFILE.flush()


# --------------------------------------------------------------------------- HTTP
class Resp:
    __slots__ = ("status", "body", "ms", "error", "method", "path")

    def __init__(self, method: str, path: str, status: int | None, body: bytes, ms: float, error: str | None):
        self.method = method
        self.path = path
        self.status = status
        self.body = body
        self.ms = ms
        self.error = error

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except Exception:
            return None

    def text(self, limit: int = 300) -> str:
        out = self.body.decode("utf-8", "replace")
        return out[:limit]

    def brief(self, limit: int = 300) -> str:
        if self.error:
            return f"{self.method} {self.path} → 异常 {self.error}（{self.ms:.0f}ms）"
        return f"HTTP {self.status} {self.text(limit)}"


def call(method: str, path: str, *, json_body: Any = None, raw: bytes | None = None,
         headers: dict[str, str] | None = None, timeout: float = TIMEOUT_S) -> Resp:
    hdrs = dict(headers or {})
    body = raw
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
    conn: http.client.HTTPConnection | None = None
    t0 = time.perf_counter()
    try:
        conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        return Resp(method, path, resp.status, data, (time.perf_counter() - t0) * 1000.0, None)
    except Exception as exc:  # noqa: BLE001 - 压测要记录一切异常
        return Resp(method, path, None, b"", (time.perf_counter() - t0) * 1000.0, f"{type(exc).__name__}: {exc}")
    finally:
        if conn is not None:
            conn.close()


def multipart(field_name: str, filename: str, content: bytes, content_type: str,
              extra: dict[str, str] | None = None) -> tuple[bytes, str]:
    boundary = "----loadprobe" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in (extra or {}).items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
        )
    chunks.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
    )
    chunks.append(content)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def png_10x10() -> bytes:
    """手搓 10×10 RGB PNG（不引第三方库）。"""
    w = h = 10
    raw = b"".join(b"\x00" + bytes((200, 60, 40)) * w for _ in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = int(round(q * (len(ordered) - 1)))
    return ordered[max(0, min(len(ordered) - 1, idx))]


# --------------------------------------------------------------------------- 结果清单
class Checklist:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def check(self, cid: str, title: str, ok: bool, expect: Any = None, actual: Any = None,
              note: str | None = None) -> bool:
        ok = bool(ok)
        self.items.append({"id": cid, "title": title, "ok": ok})
        if ok:
            log(f"[PASS] {cid} {title}")
        else:
            log(f"[FAIL] {cid} {title}")
            if expect is not None:
                log(f"       期望: {expect}")
            if actual is not None:
                log(f"       实际: {actual}")
        if note:
            log(f"        · {note}")
        return ok

    @property
    def passed(self) -> int:
        return sum(1 for item in self.items if item["ok"])

    def failures(self) -> list[dict[str, Any]]:
        return [item for item in self.items if not item["ok"]]


# --------------------------------------------------------------------------- 服务进程
def preflight_backend() -> list[str]:
    """启动前只做语法检查（队友正在改 validation.py / reports.py，可能撞见半成品）。"""
    bad: list[str] = []
    for path in sorted((REPO / "backend" / "app").rglob("*.py")):
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as exc:
            bad.append(f"{path.relative_to(REPO)}:{exc.lineno}: {exc.msg}")
    return bad


def port_free() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((HOST, PORT))
            return True
        except OSError:
            return False


def start_server(tmp_root: Path) -> tuple[subprocess.Popen, Any, Any]:
    env = dict(os.environ)
    env["SCOUTING_DATA_ROOT"] = str(tmp_root)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    out = open(tmp_root / "uvicorn.out.log", "wb")
    err = open(tmp_root / "uvicorn.err.log", "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--app-dir", "backend",
         "--host", HOST, "--port", str(PORT), "--log-level", "warning"],
        cwd=str(REPO), env=env, stdout=out, stderr=err,
    )
    return proc, out, err


def wait_health(proc: subprocess.Popen, timeout: float = 45.0) -> Resp | None:
    deadline = time.time() + timeout
    last: Resp | None = None
    while time.time() < deadline:
        if proc.poll() is not None:
            return last
        last = call("GET", "/api/health", timeout=3.0)
        if last.status == 200:
            return last
        time.sleep(0.25)
    return last


def tail_log(path: Path, limit: int = 25) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "(无日志)"
    return "\n".join("    " + line for line in lines[-limit:])


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


# --------------------------------------------------------------------------- 数据
TEAM_CSV = "team_number,team_name,city,organization\n" + "".join(
    f"{key},压测队{idx:02d},Shanghai,LoadProbe\n" for idx, key in enumerate(range(20001, 20021), start=1)
) + "19725,SCOUTING_SELF,Shanghai,Self\n"

ON_FIELD_KEYS = ("auto_balls", "auto_tips", "teleop_balls", "teleop_tips", "teleop_score",
                 "speed_rating", "defense_rating", "can_shoot_large", "teleop_park", "flower_owned")

PATCH_FIELDS = {
    "auto_balls": 7,
    "teleop_score": 123,
    "teleop_tips": 2,
    "defense_rating": 4,
    "speed_rating": 6,
}


def db_connect(tmp_root: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_root / "data" / "scouting.db"))
    conn.row_factory = sqlite3.Row
    return conn


def db_scalar(tmp_root: Path, sql: str, params: tuple = ()) -> Any:
    conn = db_connect(tmp_root)
    try:
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def find_response(api_path: str, response_id: int) -> dict[str, Any] | None:
    resp = call("GET", api_path)
    body = resp.json() or {}
    for item in body.get("items") or []:
        if int(item.get("id") or 0) == response_id:
            return item
    return None


# --------------------------------------------------------------------------- 场景 1：20 人并发提交
def scenario_concurrent_submit(ck: Checklist, tmp_root: Path) -> list[int]:
    log("")
    log("--- 1/4 20 人同时提交（20 线程，on_field，队号各不同） ---")
    barrier = threading.Barrier(N_SUBMIT)
    results: list[Resp | None] = [None] * N_SUBMIT
    lock = threading.Lock()

    def worker(idx: int) -> None:
        payload = {
            "auto_balls": (idx * 7) % 180,
            "teleop_score": (idx * 31) % 480,
            "teleop_tips": idx % 5,
            "speed_rating": idx % 11,
            "defense_rating": (idx * 3) % 11,
            "can_shoot_large": idx % 2 == 0,
            "summary": f"并发压测 #{idx:02d}",
        }
        body = {
            "form_type": "on_field",
            "team_key": str(20001 + idx),
            "submitter": f"LOAD-{idx:02d}",
            "match_label": "Q-1",
            "payload": payload,
        }
        try:
            barrier.wait(timeout=20)
        except threading.BrokenBarrierError:
            pass
        resp = call("POST", "/api/responses", json_body=body, timeout=30.0)
        with lock:
            results[idx] = resp

    threads = [threading.Thread(target=worker, args=(i,), name=f"post-{i}") for i in range(N_SUBMIT)]
    t0 = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    wall_ms = (time.perf_counter() - t0) * 1000.0

    got = [resp for resp in results if resp is not None]
    created = [resp for resp in got if resp.status == 201]
    bad = [resp for resp in got if resp.status != 201]
    latencies = [resp.ms for resp in got]
    ids = [int((resp.json() or {}).get("id")) for resp in created if (resp.json() or {}).get("id")]

    log(f"       墙钟 {wall_ms:.0f}ms，收到 {len(got)}/{N_SUBMIT} 个响应；"
        f"201={len(created)}，非 201={len(bad)}")
    log(f"       单请求耗时 p50={pct(latencies, 0.50):.0f}ms  p95={pct(latencies, 0.95):.0f}ms  "
        f"max={max(latencies):.0f}ms（n={len(latencies)}）")

    for resp in bad[:5]:
        log(f"       失败样本: {resp.brief(220)}")

    combined = " ".join(resp.text(4000) for resp in got)
    hit_lock = [marker for marker in SERVERS if marker in combined]
    ck.check(
        "L01", f"20 个并发 POST /api/responses 全部 201（实际 {len(created)}/{N_SUBMIT}）",
        len(created) == N_SUBMIT, f"201 × {N_SUBMIT}",
        f"201={len(created)}，非 201={len(bad)}：" + (bad[0].brief(200) if bad else "无"),
    )
    ck.check(
        "L02", "没有 database is locked / SQLITE_BUSY / 500",
        not hit_lock, "0 次锁错误、0 个 5xx",
        f"命中标志 {hit_lock or '无'}；5xx 数={sum(1 for r in got if (r.status or 0) >= 500)}",
    )
    ck.check(
        "L03", "并发提交后没有丢数据（库内 LOAD- 行数 = 20）",
        db_scalar(tmp_root, "SELECT count(*) FROM raw_response WHERE submitter LIKE 'LOAD-%' AND form_type='on_field'") == N_SUBMIT,
        N_SUBMIT, db_scalar(tmp_root, "SELECT count(*) FROM raw_response WHERE submitter LIKE 'LOAD-%'"),
    )

    listing = call("GET", "/api/responses?mode=all_records&limit=100")
    items = (listing.json() or {}).get("items") or []
    listed = [item for item in items if str(item.get("submitter", "")).startswith("LOAD-")]
    ck.check(
        "L04", "GET /api/responses 能列回这 20 条（不是只落库不返回）",
        listing.status == 200 and len(listed) == N_SUBMIT, f"HTTP 200 且 20 条",
        f"HTTP {listing.status}，列表命中 {len(listed)} 条",
    )

    p95 = pct(latencies, 0.95)
    ck.check(
        "L05", f"并发提交 p95 延迟 < {SLOW_MS:.0f}ms（现场手机感知）",
        p95 < SLOW_MS, f"p95 < {SLOW_MS:.0f}ms", f"p95={p95:.0f}ms，max={max(latencies):.0f}ms",
        note=f"20 个 201 的墙钟 {wall_ms:.0f}ms ≈ 平均 {wall_ms / max(1, len(got)):.0f}ms/条",
    )
    return ids


# --------------------------------------------------------------------------- 场景 2：并发读写
def scenario_mixed_rw(ck: Checklist, tmp_root: Path) -> None:
    log("")
    log(f"--- 2/4 读压测：10 读线程 + 10 写线程混跑 {MIX_SECONDS:.0f} 秒 ---")
    stop = threading.Event()
    lock = threading.Lock()
    read_stats: list[Resp] = []
    write_stats: list[Resp] = []

    def reader(idx: int) -> None:
        paths = ["/api/report/overview", "/api/teams?limit=200"]
        cursor = 0
        while not stop.is_set():
            resp = call("GET", paths[(idx + cursor) % 2], timeout=10.0)
            cursor += 1
            with lock:
                read_stats.append(resp)
            if stop.is_set():
                break
            time.sleep(0.02)

    def writer(idx: int) -> None:
        round_no = 0
        while not stop.is_set():
            body = {
                "form_type": "on_field",
                "team_key": str(20001 + (idx % 10)),
                "submitter": f"LOADW-{idx:02d}-{round_no:04d}",
                "match_label": "Q-MIX",
                "payload": {"auto_balls": round_no % 100, "teleop_score": (round_no * 13) % 400},
            }
            resp = call("POST", "/api/responses", json_body=body, timeout=10.0)
            round_no += 1
            with lock:
                write_stats.append(resp)
            if stop.is_set():
                break
            time.sleep(0.03)

    threads = [threading.Thread(target=reader, args=(i,), name=f"reader-{i}") for i in range(10)]
    threads += [threading.Thread(target=writer, args=(i,), name=f"writer-{i}") for i in range(10)]
    for thread in threads:
        thread.start()
    time.sleep(MIX_SECONDS)
    stop.set()
    for thread in threads:
        thread.join(timeout=20)

    read_ms = [resp.ms for resp in read_stats]
    write_ms = [resp.ms for resp in write_stats]
    read_5xx = [resp for resp in read_stats if (resp.status or 0) >= 500]
    write_5xx = [resp for resp in write_stats if (resp.status or 0) >= 500]
    slow = [resp for resp in read_stats + write_stats if resp.ms > SLOW_MS]
    errors = [resp for resp in read_stats + write_stats if resp.error is not None]
    text_blob = " ".join(resp.text(500) for resp in read_stats + write_stats)
    hit_lock = [marker for marker in SERVERS if marker in text_blob]
    write_ok = [resp for resp in write_stats if resp.status == 201]

    log(f"       读请求 {len(read_stats)} 次（p95={pct(read_ms, 0.95):.0f}ms, max={max(read_ms) if read_ms else 0:.0f}ms）")
    log(f"       写请求 {len(write_stats)} 次（201={len(write_ok)}, p95={pct(write_ms, 0.95):.0f}ms, "
        f"max={max(write_ms) if write_ms else 0:.0f}ms）")
    for resp in (read_5xx + write_5xx + errors)[:3]:
        log(f"       异常样本: {resp.brief(200)}")

    ck.check(
        "L06", "读写混跑期间读接口 0 个 5xx（WAL 读不被写阻塞）",
        not read_5xx and not errors and len(read_stats) > 20,
        "0 个 5xx；读次数 > 20",
        f"5xx={len(read_5xx)}，网络异常={len(errors)}，读次数={len(read_stats)}",
    )
    ck.check(
        "L07", "读写混跑期间写接口 0 个 5xx / 0 次锁错误",
        not write_5xx and not hit_lock, "0 个 5xx，锁错误 0",
        f"5xx={len(write_5xx)}，锁标志={hit_lock or '无'}，201={len(write_ok)}/{len(write_stats)}",
    )
    ck.check(
        "L08", f"没有 >{SLOW_MS:.0f}ms 的慢请求（现场 Wi-Fi 之外的服务端卡顿）",
        not slow, "0 个慢请求",
        f"慢请求 {len(slow)} 个" + (f"，最慢 {slow[0].ms:.0f}ms {slow[0].path}" if slow else ""),
        note=f"读 p95={pct(read_ms, 0.95):.0f}ms，写 p95={pct(write_ms, 0.95):.0f}ms",
    )


# --------------------------------------------------------------------------- 场景 3：并发图片
def scenario_images(ck: Checklist, tmp_root: Path) -> None:
    log("")
    log("--- 3/4 10 线程并发传图（10×10 PNG，各自一份 direct 答卷） ---")
    # 专建 10 份 direct 答卷（含 t_image 字段，顺带验证 payload 同步），不复用第 1 段的 on_field 行
    targets: list[int] = []
    for idx in range(10):
        resp = call("POST", "/api/responses", json_body={
            "form_type": "direct", "team_key": "19725",
            "submitter": f"LOADIMG-{idx:02d}", "payload": {"t_single_choice": "opt_a"},
        })
        body = resp.json() or {}
        if resp.status == 201 and body.get("id"):
            targets.append(int(body["id"]))
    log(f"       基线答卷: {len(targets)}/10 建好")
    if not targets:
        ck.check("L09", "并发传图前能建出 direct 答卷", False, "10 个 id", "0 个")
        return

    png = png_10x10()
    barrier = threading.Barrier(len(targets))
    lock = threading.Lock()
    results: list[tuple[int, Resp]] = []

    def worker(response_id: int) -> None:
        raw, ctype = multipart("files", "load.png", png, "image/png")
        try:
            barrier.wait(timeout=20)
        except threading.BrokenBarrierError:
            pass
        resp = call("POST", f"/api/responses/{response_id}/images", raw=raw,
                    headers={"Content-Type": ctype}, timeout=30.0)
        with lock:
            results.append((response_id, resp))

    threads = [threading.Thread(target=worker, args=(rid,), name=f"img-{rid}") for rid in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    ok = [(rid, resp) for rid, resp in results if resp.status == 200 and (resp.json() or {}).get("uploaded")]
    thumbs = []
    for rid, resp in ok:
        for item in (resp.json() or {}).get("uploaded") or []:
            thumbs.append(tmp_root / item["thumb_rel_path"])
    on_disk = [path for path in thumbs if path.is_file()]
    sizes = [path.stat().st_size for path in on_disk]

    log(f"       200 且带 uploaded = {len(ok)}/{len(targets)}；缩略图 files={len(thumbs)}，磁盘命中={len(on_disk)}")
    for rid, resp in results:
        if resp.status != 200:
            log(f"       失败样本: id={rid} {resp.brief(200)}")

    ck.check(
        "L09", f"{len(targets)} 个并发图片上传全部 200 且返回 uploaded[].thumb_rel_path",
        len(ok) == len(targets), f"200 × {len(targets)}",
        f"成功 {len(ok)}/{len(targets)}",
    )
    ck.check(
        "L10", "缩略图真的落盘（每张都在临时根 uploads/ 下，且非空）",
        len(on_disk) == len(targets) and all(size > 0 for size in sizes),
        f"{len(targets)} 个文件且 size>0",
        f"磁盘命中 {len(on_disk)}/{len(targets)}，size={sizes[:10]}",
    )


# --------------------------------------------------------------------------- 场景 4：并发 PATCH 同一行
def scenario_patch_same_row(ck: Checklist, tmp_root: Path) -> None:
    log("")
    log("--- 4/4 5 线程并发 PATCH 同一份答卷的不同字段（读-合并-写竞态） ---")
    base = call("POST", "/api/responses", json_body={
        "form_type": "on_field", "team_key": "19725", "submitter": "LOAD-PATCH",
        "match_label": "Q-PATCH", "payload": {"summary": "并发 PATCH 基线"},
    })
    response_id = int((base.json() or {}).get("id") or 0)
    if base.status != 201 or not response_id:
        ck.check("L11", "并发 PATCH 前能建出一份基线答卷", False, "HTTP 201 + id",
                 base.brief(200), note="后续 L11/L12 跳过")
        return

    before = db_scalar(tmp_root, "SELECT count(*) FROM edit_log WHERE response_id = ?", (response_id,)) or 0
    barrier = threading.Barrier(len(PATCH_FIELDS))
    results: list[tuple[str, Resp]] = []
    lock = threading.Lock()

    def worker(key: str, value: Any) -> None:
        try:
            barrier.wait(timeout=20)
        except threading.BrokenBarrierError:
            pass
        resp = call("PATCH", f"/api/responses/{response_id}",
                    json_body={"payload": {key: value}, "edited_by": f"LOAD-PATCH-{key}"}, timeout=30.0)
        with lock:
            results.append((key, resp))

    threads = [threading.Thread(target=worker, args=item, name=f"patch-{item[0]}") for item in PATCH_FIELDS.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    item = find_response("/api/responses?mode=all_records&limit=200", response_id)
    payload = (item or {}).get("payload") or {}
    present = {key: payload.get(key) for key in PATCH_FIELDS}
    lost = [key for key, value in present.items() if value != PATCH_FIELDS[key]]
    codes = [resp.status for _, resp in results]
    after_rows = db_scalar(tmp_root, "SELECT count(*) FROM edit_log WHERE response_id = ?", (response_id,)) or 0
    fields_logged = db_scalar(tmp_root, "SELECT count(DISTINCT field_key) FROM edit_log WHERE response_id = ?", (response_id,)) or 0
    log(f"       PATCH 状态: {codes}")
    log(f"       回读 payload: {json.dumps(present, ensure_ascii=False)}")
    log(f"       edit_log: {after_rows - before} 条新增，不同 field_key={fields_logged}")

    ck.check(
        "L11", "5 个并发 PATCH 全部 200（没有 5xx / 锁错误）",
        all(status == 200 for status in codes) and len(codes) == len(PATCH_FIELDS),
        "HTTP 200 × 5", f"状态={codes}",
    )
    ck.check(
        "L12", "并发 PATCH 不丢字段（最后回读 5 个字段都在且值正确）",
        not lost, f"5 个字段都等于各自提交的值：{PATCH_FIELDS}",
        f"丢失/被覆盖的字段: {lost or '无'}；回读={present}",
        note=("读-合并-写竞态：backend/app/api/responses.py:375-402 在事务外读 row、事务外合并，"
              "再进事务写回 → 后写者用旧快照覆盖先写者的字段。修法：BEGIN IMMEDIATE 内重读 row 再合并。"
              if lost else None),
    )
    ck.check(
        "L13", "edit_log 条数与字段数合理（5 个字段各一条）",
        after_rows - before == len(PATCH_FIELDS) and fields_logged <= len(PATCH_FIELDS),
        f"新增 {len(PATCH_FIELDS)} 条、{len(PATCH_FIELDS)} 个不同 field_key",
        f"新增 {after_rows - before} 条，不同 field_key={fields_logged}",
        note="丢字段时 edit_log 会少记（变更集来自旧快照）",
    )


# --------------------------------------------------------------------------- 主流程
def main() -> int:
    global _LOGFILE
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _LOGFILE = open(LOG_PATH, "w", encoding="utf-8", newline="\n")

    keep = "--keep" in sys.argv[1:]
    ck = Checklist()
    log("=== SCOUTING_SERVE 并发压测（load_probe.py）===")
    log(f"仓库: {REPO}")
    log(f"目标: http://{HOST}:{PORT}   （临时数据根 + 独立端口，正式 data/ 不参与）")

    if not port_free():
        log(f"[FATAL] 端口 {PORT} 已被占用，换不了端口就别硬跑（先确认是不是自己的残留进程）。")
        _LOGFILE.close()
        return 2

    bad = preflight_backend()
    if bad:
        log("[WARN] backend 语法检查未过（可能是队友正在改）：")
        for line in bad:
            log("    " + line)
        log("    等 30 秒重试一次…")
        time.sleep(30)
        bad = preflight_backend()
        if bad:
            log("[FATAL] 30 秒后 backend 仍有语法错误，压测无法开始（这不是并发缺陷）：")
            for line in bad:
                log("    " + line)
            _LOGFILE.close()
            return 2

    tmp_root = Path(tempfile.mkdtemp(prefix="scouting-load-"))
    log(f"临时数据根: {tmp_root}")
    prod_db = REPO / "data" / "scouting.db"
    prod_stat = (prod_db.stat().st_mtime_ns, prod_db.stat().st_size) if prod_db.exists() else None

    proc: subprocess.Popen | None = None
    out = err = None
    rc = 1
    try:
        proc, out, err = start_server(tmp_root)
        health = wait_health(proc)
        if health is None or health.status != 200:
            log("[WARN] 第一次启动没通，等 30 秒后重试（可能撞上后端 import 半成品）…")
            stop_server(proc)
            if out:
                out.close()
            if err:
                err.close()
            time.sleep(30)
            proc, out, err = start_server(tmp_root)
            health = wait_health(proc)
        if health is None or health.status != 200:
            log("[FATAL] 后端起不来：")
            log(tail_log(tmp_root / "uvicorn.err.log"))
            rc = 2
            return rc
        log(f"health: {health.text(240)}")

        csv_bytes, csv_type = multipart("file", "teams.csv", TEAM_CSV.encode("utf-8"), "text/csv")
        import_resp = call("POST", "/api/teams/import", raw=csv_bytes, headers={"Content-Type": csv_type})
        import_body = import_resp.json() or {}
        log(f"队伍导入: HTTP {import_resp.status} {json.dumps(import_body, ensure_ascii=False)[:200]}")
        if import_resp.status != 200:
            log("[FATAL] 队伍导入失败，后端行为异常，压测无法继续。")
            rc = 2
            return rc

        scenario_concurrent_submit(ck, tmp_root)
        scenario_mixed_rw(ck, tmp_root)
        scenario_images(ck, tmp_root)
        scenario_patch_same_row(ck, tmp_root)

        # --- 收尾卫生 ---
        log("")
        log("--- 收尾检查 ---")
        new_stat = (prod_db.stat().st_mtime_ns, prod_db.stat().st_size) if prod_db.exists() else None
        ck.check("L14", "正式 data/scouting.db 没被压测碰过（mtime/size 不变）",
                 prod_stat == new_stat, prod_stat, new_stat)
        rows_total = db_scalar(tmp_root, "SELECT count(*) FROM raw_response") or 0
        log(f"       临时库 raw_response 总行数 = {rows_total}")
    except Exception:  # noqa: BLE001
        log("[FATAL] 压测脚本自身异常：")
        log(traceback.format_exc())
        rc = 2
    finally:
        if proc is not None:
            stop_server(proc)
            log(f"uvicorn 已停；端口 {PORT} 现在{'空闲' if port_free() else '仍被占用'}（残留进程请手动杀）")
        if out:
            out.close()
        if err:
            err.close()
        try:
            if not keep and rc == 0:
                shutil.rmtree(tmp_root, ignore_errors=True)
                log("临时数据根已清理（--keep 可保留）")
            else:
                log(f"临时数据根已保留（排查用）：{tmp_root}")
        except OSError:
            log(f"临时数据根清理失败（可手动删）：{tmp_root}")

        log("")
        log("=== 汇总 ===")
        total = len(ck.items)
        log(f"通过 {ck.passed}/{total}")
        for item in ck.failures():
            log(f"  FAIL {item['id']} {item['title']}")
        if ck.failures():
            rc = 1
        else:
            rc = 0
        verdict = "PASS" if not ck.failures() else "FAIL"
        log(f"LOAD RESULT: {verdict} {ck.passed}/{total}" + ("" if not ck.failures() else f"（失败 {len(ck.failures())} 项）"))

        # 一句话结论
        slow = any(not item["ok"] for item in ck.items if item["id"] in {"L01", "L02", "L05", "L06", "L07", "L08"})
        lost = any(not item["ok"] for item in ck.items if item["id"] in {"L11", "L12", "L13"})
        if not ck.failures():
            log("一句话结论：20 人同时提交不会炸 —— 20/20 全 201、0 次锁错误、读写混跑 15 秒无 5xx，SQLite 串行写扛得住。")
        elif slow and lost:
            log("一句话结论：提交链路有并发缺陷，且并发编辑会丢字段，见 FAIL 项。")
        elif slow:
            log("一句话结论：20 人同时提交存在服务端风险（见 FAIL 项），需要后端调 busy_timeout / 串行化写。")
        elif lost:
            log("一句话结论：20 人同时提交（新记录）不炸，但两个人同时编辑同一份答卷会丢字段 —— 修 PATCH 的读-合并-写竞态。")
        _LOGFILE.close()
        return rc


if __name__ == "__main__":
    sys.exit(main())
