#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""真前端（frontend/dist）× 真后端 的浏览器级联调。

只用标准库：
  - 自起 uvicorn（--app-dir backend，端口 8015，SCOUTING_DATA_ROOT 指临时根）
  - HTTP 用 urllib（模拟前端 buildPayload 的真实请求）
  - 真 JS 冒烟用系统 Edge 的 headless --dump-dom

跑法（在仓库根 G:\\SCOUTING_SERVE 下）：
    python scripts\\browser_e2e.py

产物：scripts/browser_e2e_last_run.log（已 gitignore）
结尾：BROWSER E2E RESULT: PASS n/n  或  FAIL n/n
退出码：0 全通过 / 1 有失败 / 2 环境起不来
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

# Windows 控制台默认 GBK，页面文本里会有 ⌂/✓ 之类 GBK 编不出的字符；
# 统一按 UTF-8 输出（脚本自己写日志也用 utf-8），避免打印证据时 UnicodeEncodeError。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(__file__).resolve().parents[1]
PORT = 8015
BASE = f"http://127.0.0.1:{PORT}"
DIST = ROOT / "frontend" / "dist"
FORMS_JSON = ROOT / "backend" / "config" / "forms.json"
FRONTEND_FIELDS_TS = ROOT / "frontend" / "src" / "lib" / "fields.ts"
REAL_DB = ROOT / "data" / "scouting.db"
LOG_PATH = ROOT / "scripts" / "browser_e2e_last_run.log"

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

TYPES_8 = {
    "single_choice",
    "multi_choice",
    "number",
    "boolean",
    "text",
    "image",
    "path_list",
    "tap_dots",
}

ITEMS: list[dict] = []
_LOG_LINES: list[str] = []


# ---------------------------------------------------------------- 日志 / 断言


def emit(line: str = "") -> None:
    _LOG_LINES.append(line)
    print(line, flush=True)


def check(cid: str, title: str, ok: bool, *, expect: str = "", actual: str = "", evidence: str = "") -> bool:
    status = "PASS" if ok else "FAIL"
    ITEMS.append({"id": cid, "title": title, "status": status, "expect": expect, "actual": actual})
    emit(f"[{status}] {cid} {title}")
    if not ok:
        emit(f"        期望: {expect}")
        emit(f"        实际: {actual}")
    if evidence:
        emit(f"        证据: {evidence}")
    return ok


def skip(cid: str, title: str, reason: str) -> None:
    ITEMS.append({"id": cid, "title": title, "status": "SKIP", "expect": "", "actual": reason})
    emit(f"[SKIP] {cid} {title} —— {reason}")


def warn(cid: str, title: str, detail: str) -> None:
    ITEMS.append({"id": cid, "title": title, "status": "WARN", "expect": "", "actual": detail})
    emit(f"[WARN] {cid} {title} —— {detail}")


# ---------------------------------------------------------------- HTTP 基础


def http(method: str, path: str, body=None, *, headers: dict | None = None, timeout: float = 30.0):
    """返回 (status, headers_dict, raw_bytes)。HTTP 错误码不抛异常。"""
    data = None
    hdrs = {"Accept": "*/*", "User-Agent": "SCOUTING-browser-e2e/1.0"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def http_json(method: str, path: str, body=None, *, timeout: float = 30.0):
    status, headers, raw = http(method, path, body, timeout=timeout)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = None
    return status, headers, parsed, raw


def http_multipart(path: str, field: str, filename: str, content: bytes, content_type: str = "text/csv"):
    boundary = "----browserE2E" + uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    data = head + content + tail
    req = urllib.request.Request(
        BASE + path,
        data=data,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(data)),
            "Accept": "*/*",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return exc.code, {"raw": raw[:500].decode("utf-8", "replace")}


def error_text(obj) -> str:
    """把后端错误体压成一行，便于打印期望/实际。"""
    if not isinstance(obj, dict):
        return str(obj)[:300]
    err = obj.get("error")
    if isinstance(err, dict):
        return f"{err.get('code')}: {err.get('message')}"[:300]
    return json.dumps(obj, ensure_ascii=False)[:300]


# ---------------------------------------------------------------- 数据构造


def load_forms_fixture() -> dict:
    return json.loads(FORMS_JSON.read_text(encoding="utf-8"))


def field_value(field: dict):
    """按前端 buildPayload 的口径，为每个题型造一个合法值。

    形状依据 frontend/src/lib/fields.ts（buildPayload）：
      single_choice -> 选项 key; multi_choice -> [key,...]
      number -> 整数; boolean -> true; text -> 字符串
      path_list -> [{"points": [[x,y],...]}]（契约形状，t5 修的就是这个）
      tap_dots  -> {"points": [[x,y],...]}
      image     -> 不进 payload（图片走 /api/responses/{id}/images 单独上传）
    """
    t = field["type"]
    if t == "single_choice":
        return field["options"][0]["key"]
    if t == "multi_choice":
        return [opt["key"] for opt in field["options"][:2]]
    if t == "number":
        lo = int(field.get("min", 0))
        hi = int(field.get("max", 10))
        return (lo + hi) // 2
    if t == "boolean":
        return True
    if t == "text":
        return "自动路线稳定，能撞蜂巢。"
    if t == "path_list":
        return [{"points": [[0.3, 0.3], [0.6, 0.6]]}]
    if t == "tap_dots":
        return {"points": [[0.2, 0.2], [0.8, 0.8]]}
    if t == "image":
        return None
    raise SystemExit(f"未知题型：{t}")


def build_payload(form: dict, overrides: dict | None = None) -> dict:
    overrides = overrides or {}
    payload: dict = {}
    for field in form["fields"]:
        if field["type"] == "image":
            continue  # 图片不进 JSON payload
        key = field["key"]
        payload[key] = overrides[key] if key in overrides else field_value(field)
    return payload


def normalize(value):
    """把数字统一成 4 位小数，用于「提交值 vs 回读值」逐字段比对。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, int):
        return round(float(value), 4)
    if isinstance(value, list):
        return [normalize(v) for v in value]
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items()}
    return value


# ---------------------------------------------------------------- 服务进程


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def db_signature() -> tuple[int, int]:
    if not REAL_DB.exists():
        return (-1, -1)
    st = REAL_DB.stat()
    return (st.st_size, int(st.st_mtime))


def start_server(temp_root: Path):
    env = os.environ.copy()
    env["SCOUTING_DATA_ROOT"] = str(temp_root)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    server_log = temp_root / "server.log"
    out = server_log.open("wb")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--app-dir",
            str(ROOT / "backend"),
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=env,
        stdout=out,
        stderr=subprocess.STDOUT,
    )
    return proc, out, server_log


def wait_health(proc: subprocess.Popen, timeout: float = 90.0) -> tuple[bool, str]:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            return False, f"uvicorn 提前退出（returncode={proc.returncode}）"
        try:
            status, _, raw = http("GET", "/api/health", timeout=3)
            if status == 200:
                data = json.loads(raw.decode("utf-8"))
                return True, f"schema_ver={data.get('schema_ver')} config_ver={data.get('config_ver')} db={data.get('db')}"
            last = f"health={status}"
        except Exception as exc:  # noqa: BLE001
            last = f"{exc.__class__.__name__}: {exc}"
        time.sleep(0.3)
    return False, f"90 秒内 /api/health 未通过（最后：{last}）"


def stop_server(proc: subprocess.Popen, out_file) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
    finally:
        try:
            out_file.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- headless 浏览器


def find_browser() -> str | None:
    for path in EDGE_CANDIDATES:
        if Path(path).exists():
            return path
    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


def dump_dom(browser: str, url: str, profile_dir: Path, budget_ms: int = 8000) -> tuple[bool, str, str]:
    """跑 headless --dump-dom，返回 (ok, dom_text, note)。"""
    cmd = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-extensions",
        "--no-first-run",
        "--disable-background-networking",
        f"--user-data-dir={profile_dir}",
        f"--virtual-time-budget={budget_ms}",
        "--dump-dom",
        url,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "", "headless 浏览器 120 秒未退出"
    except OSError as exc:
        return False, "", f"无法启动 headless 浏览器：{exc}"
    dom = proc.stdout.decode("utf-8", "replace")
    if proc.returncode not in (0, None) and not dom:
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        tail = " | ".join(err[-3:]) if err else ""
        return False, "", f"returncode={proc.returncode} stderr={tail[:300]}"
    return True, dom, ""


# ---------------------------------------------------------------- CDP（stdlib WebSocket，读 React 渲染后的 DOM）


class _WS:
    """极简 WebSocket 客户端，只够跟 Edge 的 CDP 说话（不装 websocket-client）。"""

    def __init__(self, url: str):
        rest = url[len("ws://") :]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port)), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket 握手被关闭")
            buf += chunk
        head, _, self.pending = buf.partition(b"\r\n\r\n")
        if b"101" not in head.split(b"\r\n")[0]:
            raise RuntimeError("CDP WebSocket 握手失败: " + head.decode("latin-1")[:200])

    def send(self, payload: dict) -> None:
        data = json.dumps(payload).encode()
        frame = bytearray([0x81])
        n = len(data)
        if n < 126:
            frame.append(0x80 | n)
        elif n < 65536:
            frame.append(0x80 | 126)
            frame += n.to_bytes(2, "big")
        else:
            frame.append(0x80 | 127)
            frame += n.to_bytes(8, "big")
        mask = os.urandom(4)
        frame += mask
        frame += bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(frame))

    def _take(self, n: int) -> bytes:
        buf = self.pending
        self.pending = b""
        while len(buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("CDP socket 关闭")
            buf += chunk
        self.pending = buf[n:]
        return buf[:n]

    def recv(self) -> dict:
        while True:
            head = self._take(2)
            opcode = head[0] & 0x0F
            length = head[1] & 0x7F
            if length == 126:
                length = int.from_bytes(self._take(2), "big")
            elif length == 127:
                length = int.from_bytes(self._take(8), "big")
            if head[1] & 0x80:  # 服务端不该 mask，防御一下
                mask = self._take(4)
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(self._take(length)))
            else:
                payload = self._take(length)
            if opcode == 9:  # ping
                continue
            if opcode == 8:
                raise RuntimeError("CDP socket 被关闭")
            if opcode in (1, 2):
                return json.loads(payload.decode("utf-8"))

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class _CDP:
    """CDP Runtime.evaluate 的同步封装：发一条、等它自己的 id 回来。"""

    def __init__(self, ws: _WS):
        self.ws = ws
        self.next_id = 0

    def call(self, method: str, params: dict | None = None):
        self.next_id += 1
        msg_id = self.next_id
        self.ws.send({"id": msg_id, "method": method, "params": params or {}})
        while True:
            msg = self.ws.recv()
            if msg.get("id") != msg_id:
                continue  # 事件帧（console/网络）直接丢掉
            if "error" in msg:
                raise RuntimeError(f"CDP {method} 失败: {msg['error']}")
            return msg.get("result") or {}

    def js(self, expression: str):
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            raise RuntimeError(
                "页面 JS 异常: "
                f"{details.get('text')} {(details.get('exception') or {}).get('description', '')[:200]}"
            )
        return (result.get("result") or {}).get("value")


PICK_MEMBER_JS = """(() => {
  const root = document.querySelector('#root');
  const sel = root && (root.querySelector('select[data-testid="member-select"]') || root.querySelector('select'));
  const text = root ? (root.innerText || '').replace(/\\s+/g, ' ').slice(0, 140) : '';
  if (!sel) {
    const input = root && (root.querySelector('input[data-testid="member-input"]') || root.querySelector('input'));
    if (!input) return 'no-select:no-control|text=' + text;
    const ph = input.getAttribute('placeholder') || '';
    if (input.disabled) return 'no-select:loading(placeholder=' + ph + ')|text=' + text;
    return 'no-select:manual-available(placeholder=' + ph + ')|text=' + text;
  }
  const options = Array.from(sel.options).filter((o) => o.value);
  if (!options.length) {
    return 'no-option:options=' + sel.options.length + '|placeholder=' + (sel.options[0] ? sel.options[0].text : '') + '|text=' + text;
  }
  const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set;
  const choice = options[options.length - 1];
  setter.call(sel, choice.value);
  sel.dispatchEvent(new Event('change', { bubbles: true }));
  return 'picked:' + choice.text;
})()"""

# 名单加载失败时 MemberPicker 会退化成「手输名字」的 input（E-10 的现场兜底），
# 这里用原生 setter + input 事件触发 React 的 onChange，和真人打字等价。
MANUAL_MEMBER_JS = """(() => {
  const root = document.querySelector('#root');
  const input = root && (root.querySelector('input[data-testid="member-input"]') || root.querySelector('input'));
  if (!input) return 'manual:no-input';
  if (input.disabled) return 'manual:input-disabled(placeholder=' + (input.getAttribute('placeholder') || '') + ')';
  const name = '验证员E2E';
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  setter.call(input, name);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  return 'manual:' + name;
})()"""

# 名字门是两段式渲染：members 未加载时 MemberPicker 渲染 input（loading 时 disabled），
# 名单到了才切成 select（frontend/src/components/MemberPicker.tsx:26）。等待必须盯 select，
# 不能盯 innerText 长度——「你是谁？」标题一渲染就 >10 字符，会在名单回来前误判（t16 回归）。
MEMBER_WAIT_JS = """(() => {
  const root = document.querySelector('#root');
  if (!root) return { mounted: false, select: false, options: 0, input: false, disabled: false, placeholder: '' };
  const sel = root.querySelector('select[data-testid="member-select"]') || root.querySelector('select');
  const inp = root.querySelector('input[data-testid="member-input"]') || root.querySelector('input');
  return {
    mounted: true,
    select: !!sel,
    options: sel ? Array.from(sel.options).filter((o) => o.value).length : 0,
    input: !!inp,
    disabled: inp ? !!inp.disabled : false,
    placeholder: inp ? (inp.getAttribute('placeholder') || '') : ''
  };
})()"""

EXPAND_MORE_JS = """(() => {
  const root = document.querySelector('#root');
  if (!root) return 'no-root';
  const btn = Array.from(root.querySelectorAll('button')).find((b) => /更多/.test(b.textContent || ''));
  if (!btn) return 'no-more-button';
  btn.click();
  return 'clicked:' + (btn.textContent || '').trim().slice(0, 24);
})()"""


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def cdp_form_probe(browser: str, url: str, profile_dir: Path, budget_s: float = 60.0) -> dict:
    """用同一个 headless 浏览器 + CDP 读「React 渲染完成后」的 DOM。

    为什么不用 --dump-dom：本机 Edge 158 的 --dump-dom 在 React 首次 commit 前就抓了文档
    （只拿到 index.html 原文），所以这里用 CDP 真正等页面渲染，并走一遍手机上的真实路径：
    等 #root 有内容 → 在「你是谁？」里选一个队员（表单前置门）→ 必要时展开「更多」→ 统计控件。
    """
    port = free_port()
    proc = subprocess.Popen(
        [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--no-first-run",
            "--disable-extensions",
            "--remote-allow-origins=*",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    info = {
        "browser": Path(browser).name,
        "gate_text": "",
        "pick": "",
        "pick_detail": "",
        "select_seen": False,
        "select_wait_ms": 0,
        "members_state": {},
        "gate_gone": False,
        "form_wait_ms": 0,
        "expand": "",
        "before": 0,
        "after": 0,
        "root_text": "",
        "dom": "",
        "note": "",
    }
    ws = None
    try:
        version = None
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3) as resp:
                    version = json.loads(resp.read().decode("utf-8"))
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.4)
        if not version:
            info["note"] = "CDP 调试端口 40 秒内没起来"
            return info
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
        page = next(t for t in targets if t.get("type") == "page")
        ws = _WS(page["webSocketDebuggerUrl"])
        cdp = _CDP(ws)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Page.navigate", {"url": url})
        # 等 React 首次挂载（#root 有文字）。注意：名字门标题一出现就会满足这个条件，
        # 此时 /api/members 很可能还没回来 —— 选人不能在这里做（见下面的 select 等待）。
        deadline = time.time() + budget_s
        while time.time() < deadline:
            try:
                txt = cdp.js("document.querySelector('#root') ? document.querySelector('#root').innerText : ''")
            except Exception:  # noqa: BLE001
                txt = ""
            if txt and len(str(txt)) > 10:
                info["gate_text"] = str(txt)
                break
            time.sleep(0.5)

        # 明确等「名字门的下拉框」出现：名单没加载完时 MemberPicker 渲染的是
        # input（loading 时 disabled），名单到了才换成 select。超时后若 input 可用
        # （名单加载失败）就走手输兜底，不在这里卡死。
        wait_start = time.time()
        state: dict = {}
        while time.time() - wait_start < budget_s:
            try:
                state = cdp.js(MEMBER_WAIT_JS) or {}
            except Exception:  # noqa: BLE001
                state = {}
            if state.get("select"):
                break
            if state.get("input") and not state.get("disabled"):
                break  # 名单加载失败 → 手输兜底路径
            time.sleep(0.25)
        info["select_seen"] = bool(state.get("select"))
        info["select_wait_ms"] = int((time.time() - wait_start) * 1000)
        info["members_state"] = {
            "select": bool(state.get("select")),
            "options": int(state.get("options") or 0),
            "input": bool(state.get("input")),
            "disabled": bool(state.get("disabled")),
            "placeholder": str(state.get("placeholder") or ""),
        }
        pick = str(cdp.js(PICK_MEMBER_JS))
        if pick.startswith("no-select") or pick.startswith("no-option"):
            manual = str(cdp.js(MANUAL_MEMBER_JS))
            if manual.startswith("manual:") and "no-input" not in manual and "input-disabled" not in manual:
                pick = f"{manual}|fallback_from={pick.split('|')[0]}"
            else:
                pick = f"{pick}|manual={manual}"
        info["pick"] = pick
        info["pick_detail"] = (
            f"select_seen={info['select_seen']} options={info['members_state']['options']} "
            f"select_wait_ms={info['select_wait_ms']} members_state={json.dumps(info['members_state'], ensure_ascii=False)}"
        )

        # 选人后等名字门消失（表单出现）。pick 没成功时只等 3 秒，避免白等。
        pick_ok = pick.startswith("picked") or pick.startswith("manual:")
        form_start = time.time()
        gate_gone = False
        while time.time() - form_start < (20 if pick_ok else 3):
            try:
                now_txt = str(cdp.js("document.querySelector('#root') ? document.querySelector('#root').innerText : ''") or "")
            except Exception:  # noqa: BLE001
                now_txt = ""
            if "你是谁" not in now_txt:
                gate_gone = True
                break
            time.sleep(0.25)
        info["gate_gone"] = gate_gone
        info["form_wait_ms"] = int((time.time() - form_start) * 1000)
        time.sleep(0.4)
        root_text = str(cdp.js("document.querySelector('#root').innerText") or "")
        info["before"] = int(cdp.js("document.querySelectorAll('#root input, #root select').length") or 0)
        if "自动阶段" not in root_text or info["before"] < 8:
            info["expand"] = str(cdp.js(EXPAND_MORE_JS))
            time.sleep(1.5)
        info["after"] = int(cdp.js("document.querySelectorAll('#root input, #root select').length") or 0)
        info["root_text"] = str(cdp.js("document.querySelector('#root').innerText") or "")
        info["dom"] = str(cdp.js("document.documentElement.outerHTML") or "")
        return info
    except Exception as exc:  # noqa: BLE001
        info["note"] = f"{exc.__class__.__name__}: {exc}"
        return info
    finally:
        if ws is not None:
            ws.close()
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )


# ---------------------------------------------------------------- 主流程


def main() -> int:
    global ITEMS
    ITEMS = []
    _LOG_LINES.clear()

    if not DIST.is_dir() or not (DIST / "index.html").exists():
        emit(f"前置失败：没有 frontend/dist/index.html（{DIST}）")
        return 2
    if not port_free(PORT):
        emit(f"前置失败：端口 {PORT} 已被占用，先关掉占用的进程")
        return 2

    temp_root = Path(tempfile.mkdtemp(prefix="scouting-browser-"))
    emit(f"目标: {BASE}   （临时数据根 + 独立端口，正式 data/ 不参与）")
    emit(f"临时数据根: {temp_root}")
    emit(f"dist: {DIST}")

    real_db_before = db_signature()
    fixture = load_forms_fixture()
    index_html = (DIST / "index.html").read_bytes()

    proc, out_file, server_log = start_server(temp_root)
    try:
        ok, info = wait_health(proc)
        if not ok:
            emit(f"前置失败：后端未就绪 —— {info}")
            if server_log.exists():
                emit("---- server.log 末尾 ----")
                emit(server_log.read_text(encoding="utf-8", errors="replace")[-3000:])
            return 2
        emit(f"[env] 后端就绪：{info}")
        emit("")

        section("A. 静态托管与 SPA 回落（真 dist）")
        # B01 首页
        status, headers, raw = http("GET", "/")
        html = raw.decode("utf-8", "replace")
        has_root = '<div id="root">' in html
        has_noindex = bool(re.search(r'<meta[^>]+name="robots"[^>]+content="noindex', html))
        check(
            "B01",
            "GET / → 200 且含 #root 挂载点与 noindex meta",
            status == 200 and has_root and has_noindex,
            expect="200 + <div id=\"root\"> + robots noindex",
            actual=f"status={status} root={has_root} noindex={has_noindex} len={len(raw)}",
            evidence=f"title={re.search(r'<title>(.*?)</title>', html).group(1) if re.search(r'<title>(.*?)</title>', html) else '?'}",
        )

        # B02 静态资源
        asset_refs = sorted(set(re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)))
        js_assets = [a for a in asset_refs if a.endswith(".js")]
        css_assets = [a for a in asset_refs if a.endswith(".css")]
        assets_ok = bool(js_assets and css_assets)
        detail = []
        for asset in asset_refs:
            st, hd, body = http("GET", asset)
            ctype = hd.get("content-type", "")
            good = st == 200 and len(body) > 0
            detail.append(f"{asset} -> {st} {len(body)}B {ctype}")
            assets_ok = assets_ok and good
            if asset.endswith(".js"):
                assets_ok = assets_ok and "javascript" in ctype
            if asset.endswith(".css"):
                assets_ok = assets_ok and "text/css" in ctype
        check(
            "B02",
            f"首页引用的静态资源逐个 200（js={len(js_assets)} css={len(css_assets)}）",
            assets_ok,
            expect="每个 /assets/* 200 + Content-Type 正确 + 非空",
            actual="; ".join(detail) or "首页没有引用 /assets/*",
        )

        # B03-B07 SPA 回落
        spa_paths = ["/form/on-field", "/teams", "/report", "/tactic", "/admin"]
        for idx, path in enumerate(spa_paths, start=3):
            st, hd, body = http("GET", path)
            same = body == index_html
            ctype = hd.get("content-type", "")
            cache = hd.get("cache-control", "")
            check(
                f"B{idx:02d}",
                f"SPA 回落 {path} → 200 index.html（不是 404）",
                st == 200 and same and "text/html" in ctype and "no-store" in cache,
                expect="200 + 与 / 字节相同 + text/html + Cache-Control: no-store",
                actual=f"status={st} same_bytes={same} content-type={ctype} cache-control={cache} len={len(body)}",
            )

        # B08 / B09 回落不能吃掉 api/ 与 uploads/（captain 额外要求）
        st, hd, body = http("GET", "/api/definitely-not-exist")
        parsed = None
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:  # noqa: BLE001
            parsed = None
        is_json = parsed is not None
        code = ""
        if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
            code = str(parsed["error"].get("code"))
        check(
            "B08",
            "未知 /api/* → 404 JSON（不能回落成 200 HTML）",
            st == 404 and is_json and "text/html" not in hd.get("content-type", ""),
            expect="404 + application/json + error.code",
            actual=f"status={st} json={is_json} code={code} ctype={hd.get('content-type')} body={error_text(parsed)}",
        )

        st, hd, body = http("GET", "/uploads/definitely-not-exist.jpg")
        body_text = body[:200].decode("utf-8", "replace")
        not_html = "<!doctype" not in body_text.lower() and "<html" not in body_text.lower()
        check(
            "B09",
            "缺失的 /uploads/* → 404 而非回落到 index.html",
            st == 404 and not_html,
            expect="404 且响应体不是 HTML",
            actual=f"status={st} ctype={hd.get('content-type')} body[:120]={body_text[:120]!r}",
        )

        section("B. 配置下发（前端字段真相源）")
        st, hd, forms_api, raw = http_json("GET", "/api/config/forms")
        api_forms = (forms_api or {}).get("forms") or {}
        expected_counts = {key: len(val["fields"]) for key, val in fixture["forms"].items()}
        actual_counts = {key: len(val["fields"]) for key, val in api_forms.items()}
        counts_ok = actual_counts == expected_counts
        shape_ok = True
        shape_notes = []
        for form_type, form_def in fixture["forms"].items():
            got = api_forms.get(form_type)
            if not got:
                shape_ok = False
                shape_notes.append(f"{form_type}: 缺失")
                continue
            want_keys = [f["key"] for f in form_def["fields"]]
            got_keys = [f["key"] for f in got["fields"]]
            want_types = [f["type"] for f in form_def["fields"]]
            got_types = [f["type"] for f in got["fields"]]
            if want_keys != got_keys or want_types != got_types:
                shape_ok = False
                shape_notes.append(f"{form_type}: keys/types 与 forms.json 不一致")
        check(
            "B10",
            "GET /api/config/forms 的 3 个表单字段数/顺序/类型与 forms.json 完全一致",
            st == 200 and counts_ok and shape_ok,
            expect=f"counts={expected_counts}",
            actual=f"status={st} counts={actual_counts} 差异={'; '.join(shape_notes) or '无'}",
        )

        all_types = {f["type"] for form in api_forms.values() for f in form["fields"]}
        check(
            "B11",
            "8 种题型全部下发（single/multi/number/boolean/text/image/path_list/tap_dots）",
            all_types == TYPES_8,
            expect=f"types == {sorted(TYPES_8)}",
            actual=f"types == {sorted(all_types)}（缺 {sorted(TYPES_8 - all_types)}，多 {sorted(all_types - TYPES_8)}）",
        )

        # B12 buildPayload 形状的静态旁证（不动 frontend，只读源码）
        fields_ts = FRONTEND_FIELDS_TS.read_text(encoding="utf-8") if FRONTEND_FIELDS_TS.exists() else ""
        has_paths_shape = bool(re.search(r"path_list[\s\S]{0,600}?points", fields_ts))
        has_tap_shape = bool(re.search(r"tap_dots[\s\S]{0,600}?points", fields_ts))
        check(
            "B12",
            "前端 buildPayload 的 path_list/tap_dots 形状是 {points:[...]}（与契约一致）",
            has_paths_shape and has_tap_shape,
            expect="lib/fields.ts 中 path_list→{points:...}、tap_dots→{points:...}",
            actual=f"fields.ts exists={FRONTEND_FIELDS_TS.exists()} path_list_points={has_paths_shape} tap_dots_points={has_tap_shape}",
        )

        section("C. 真实提交（HTTP 模拟前端 buildPayload）")
        teams_csv = (
            "team_number,team_name,city,organization\n"
            "19725,我方队,Shanghai,SCOUTING Test\n"
            "20001,联调队 A,Shanghai,Test\n"
            "20002,联调队 B,Shanghai,Test\n"
            "20003,联调队 C,Shanghai,Test\n"
            "21001,对手队 X,Shanghai,Test\n"
            "21002,对手队 Y,Shanghai,Test\n"
        ).encode("utf-8")
        st, imp = http_multipart("/api/teams/import", "file", "teams.csv", teams_csv)
        check(
            "B13",
            "导入 6 支队伍（联调数据，临时库）",
            st == 200 and int(imp.get("imported", 0)) == 6,
            expect="200 + imported=6",
            actual=f"status={st} resp={json.dumps(imp, ensure_ascii=False)[:200]}",
        )

        on_field = fixture["forms"]["on_field"]
        payload = build_payload(on_field)
        body = {
            "form_type": "on_field",
            "team_key": "20001",
            "submitter": "浏览器联调",
            "match_label": "Q-1",
            "payload": payload,
        }
        st, hd, created, raw = http_json("POST", "/api/responses", body)
        ok = st == 201 and isinstance(created, dict) and isinstance(created.get("id"), int)
        resp_id = created.get("id") if isinstance(created, dict) else None
        check(
            "B14",
            "on_field 22 题全填 → POST /api/responses 201",
            ok,
            expect="201 + id",
            actual=f"status={st} id={resp_id} body={error_text(created)}",
            evidence=f"payload keys={len(payload)} （22 题去掉 image 后应=22）",
        )
        check(
            "B15",
            "提交的 payload 键集合 = forms.json on_field 字段（22 个，不含 image）",
            sorted(payload.keys()) == sorted(f["key"] for f in on_field["fields"]),
            expect="22 个 key 与 forms.json 一致",
            actual=f"{len(payload)} 个 key；缺={sorted(set(f['key'] for f in on_field['fields']) - set(payload))}",
        )

        # B16 回读逐字段相等（真库，真 JSON 往返）
        st, hd, listed, raw = http_json(
            "GET", "/api/responses?mode=all_records&form_type=on_field&team_key=20001&limit=5"
        )
        item = None
        for candidate in (listed or {}).get("items", []):
            if candidate.get("id") == resp_id:
                item = candidate
                break
        sent_norm = normalize(payload)
        got_norm = normalize((item or {}).get("payload"))
        diff = {}
        if isinstance(got_norm, dict):
            for key in set(sent_norm) | set(got_norm):
                if sent_norm.get(key) != got_norm.get(key):
                    diff[key] = {"sent": sent_norm.get(key), "got": got_norm.get(key)}
        check(
            "B16",
            "GET /api/responses 回读 payload 逐字段与提交值相等",
            st == 200 and item is not None and not diff,
            expect="回读 payload == 提交 payload（含 path_list/tap_dots 的 points 形状）",
            actual=f"status={st} 找到={item is not None} 差异字段={list(diff)[:6]} {json.dumps(diff, ensure_ascii=False)[:400]}",
        )

        section("D. 报告页有数（手算对照）")
        # 再提交 2 个队，凑 3 队；对 teleop_score / auto_balls 手算
        scores = {"20001": payload["teleop_score"], "20002": 250, "20003": 380}
        autos = {"20001": payload["auto_balls"], "20002": 5, "20003": 7}
        for team, score in (("20002", 250), ("20003", 380)):
            body = {
                "form_type": "on_field",
                "team_key": team,
                "submitter": "浏览器联调",
                "match_label": "Q-1",
                "payload": build_payload(on_field, {"teleop_score": scores[team], "auto_balls": autos[team]}),
            }
            st, hd, created, raw = http_json("POST", "/api/responses", body)
            if st != 201:
                check(f"B17-{team}", f"队 {team} 提交", False, expect="201", actual=f"{st} {error_text(created)}")

        st, hd, overview, raw = http_json("GET", "/api/report/overview")
        rows = {str(row.get("team_key")): row for row in (overview or {}).get("rows", [])}
        problems = []
        for team, score in scores.items():
            row = rows.get(team)
            if not row:
                problems.append(f"{team} 不在 overview")
                continue
            if abs(float(row.get("avg_score") or 0) - float(score)) > 0.01:
                problems.append(f"{team} avg_score={row.get('avg_score')} 期望 {score}")
            if int(row.get("avg_score_n") or 0) != 1:
                problems.append(f"{team} avg_score_n={row.get('avg_score_n')} 期望 1")
            if abs(float(row.get("avg_auto_balls") or 0) - float(autos[team])) > 0.01:
                problems.append(f"{team} avg_auto_balls={row.get('avg_auto_balls')} 期望 {autos[team]}")
            if int(row.get("record_count") or 0) != 1:
                problems.append(f"{team} record_count={row.get('record_count')} 期望 1")
        check(
            "B18",
            "3 个队都出现在 /api/report/overview 且 avg_score/avg_auto_balls/record_count 与手算一致",
            st == 200 and not problems,
            expect=f"avg_score={scores} avg_auto_balls={autos} record_count=1",
            actual="; ".join(problems) or f"rows={len(rows)} 全部匹配",
        )

        section("E. 战术简报（settings → 赛程 CSV → /api/report/tactic）")
        st, hd, settings, raw = http_json("PATCH", "/api/config/settings", {"my_team_keys": ["19725"]})
        check(
            "B19",
            "PATCH /api/config/settings 设我方队号 19725",
            st == 200 and (settings or {}).get("my_team_keys") == ["19725"],
            expect='200 + my_team_keys=["19725"]',
            actual=f"status={st} body={json.dumps(settings, ensure_ascii=False)[:200]}",
        )

        matches_csv = (
            "match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2\n"
            "Q-12,12,2026-12-10T09:00:00+08:00,19725,21001,21002,\n"
        ).encode("utf-8")
        st, imp = http_multipart("/api/matches/import", "file", "matches.csv", matches_csv)
        check(
            "B20",
            "导入赛程 CSV：我方 19725 下一场 Q-12，对手 21001/21002",
            st == 200 and (int(imp.get("imported", 0)) + int(imp.get("updated", 0)) >= 1),
            expect="200 + imported/updated >= 1",
            actual=f"status={st} resp={json.dumps(imp, ensure_ascii=False)[:300]}",
        )

        # 给两个对手各造 1 条场上记录（capabilities.record_count>=1 的前提）
        for team, score in (("21001", 90), ("21002", 110)):
            body = {
                "form_type": "on_field",
                "team_key": team,
                "submitter": "浏览器联调",
                "match_label": "Q-12",
                "payload": build_payload(on_field, {"teleop_score": score}),
            }
            st, hd, created, raw = http_json("POST", "/api/responses", body)
            if st != 201:
                check(f"B21x-{team}", f"对手 {team} 造 1 条记录", False, expect="201", actual=f"{st} {error_text(created)}")

        st, hd, tactic, raw = http_json("GET", "/api/report/tactic")
        next_match = (tactic or {}).get("next_match") or {}
        opponent_keys = [str(o) for o in next_match.get("opponents") or []]
        opponents = (tactic or {}).get("opponents") or []
        caps = {str(o.get("team_key")): (o.get("capabilities") or {}) for o in opponents}
        counts_ok = all(int(caps.get(key, {}).get("record_count") or 0) >= 1 for key in ("21001", "21002"))
        check(
            "B21",
            "/api/report/tactic：next_match 是我的 Q-12，对手 2 个且各有 ≥1 条记录",
            st == 200 and next_match.get("match_label") == "Q-12" and len(opponent_keys) == 2 and counts_ok,
            expect="next_match.match_label=Q-12, opponents=2, 每个 record_count>=1",
            actual=f"status={st} next_match={json.dumps(next_match, ensure_ascii=False)[:200]} caps={json.dumps(caps, ensure_ascii=False)[:300]}",
        )

        section("F. 真 JS 冒烟（headless Edge：CDP 读 React 渲染后的 DOM）")
        browser = find_browser()
        if not browser:
            skip("B22", "headless 浏览器渲染 /form/on-field（名字门）", "本项跳过，原因：系统里找不到 Edge/Chrome")
            skip("B23", "headless 真渲染：名字门 → 选人后表单出现", "本项跳过，原因：系统里找不到 Edge/Chrome")
            skip("B24", "headless 渲染出「自动阶段」与 ≥8 个控件", "本项跳过，原因：系统里找不到 Edge/Chrome")
        else:
            # 先按任务书试 --dump-dom，仅作对照记录（本机 Edge 158 会早于 React commit 抓文档）
            dumped_ok, dumped_dom, dumped_note = dump_dom(
                browser, BASE + "/form/on-field", temp_root / "edge-dump-profile"
            )
            if "自动阶段" in dumped_dom:
                warn("B22", "--dump-dom 抓到渲染后的 DOM", f"len={len(dumped_dom)}")
            else:
                warn(
                    "B22",
                    "--dump-dom 抓不到 React commit 后的 DOM（工具限制，不是产品 bug）",
                    f"{Path(browser).name} --dump-dom 只返回 index.html 原文（len={len(dumped_dom)}，无 #root 子树）；"
                    f"本脚本改用同一 headless 浏览器的 CDP 读取渲染结果。{dumped_note}",
                )
            info = cdp_form_probe(browser, BASE + "/form/on-field", temp_root / "edge-cdp-profile")
            gate_text = info["gate_text"]
            form_text = info["root_text"]
            note = info["note"]
            gate_ok = "你是谁" in gate_text and "先选名字" in gate_text
            form_ok = "场上观察 · 看台上记单队一场" in form_text or "必看区" in form_text
            pick_ok = info["pick"].startswith("picked") or info["pick"].startswith("manual:")
            check(
                "B23",
                "headless 真渲染：/form/on-field 先出「你是谁？」名字门，选人后渲染出表单",
                bool(gate_ok and pick_ok and form_ok and not note),
                expect="gate 含「你是谁/先选名字」；等 select 出现后选人成功（picked/manual）；选人后含「场上观察 · 看台上记单队一场」或「必看区」",
                actual=f"browser={info['browser']} gate_ok={gate_ok} pick={info['pick']!r} pick_ok={pick_ok} "
                f"form_ok={form_ok} gate_gone={info['gate_gone']} {info['pick_detail']} "
                f"gate_text={gate_text[:60]!r} form_text={form_text[:80]!r} note={note}",
                evidence=f"pick={info['pick']!r} {info['pick_detail']} form_wait_ms={info['form_wait_ms']}",
            )
            form_snippet = re.sub(r"\s+", " ", form_text)[:200]
            check(
                "B24",
                "headless 真渲染出「自动阶段」题干且 input/select ≥ 8（必要时自动展开「更多」）",
                "自动阶段" in form_text and info["after"] >= 8 and not note,
                expect="root 文本含「自动阶段」、input+select>=8",
                actual=f"自动阶段={'自动阶段' in form_text} 控件数 before={info['before']} after={info['after']} "
                f"select_wait_ms={info['select_wait_ms']} form_wait_ms={info['form_wait_ms']} "
                f"expand={info['expand']} dom_len={len(info['dom'])} note={note}",
                evidence=f"表单文本片段: {form_snippet}",
            )

        section("G. 纪律与产物校验")
        st, hd, raw = http("GET", "/robots.txt")
        check(
            "B25",
            "GET /robots.txt → 200 且 Disallow: /（不索引，D-034）",
            st == 200 and b"Disallow: /" in raw,
            expect="200 + Disallow: /",
            actual=f"status={st} body={raw[:60]!r}",
        )

        real_db_after = db_signature()
        check(
            "B26",
            "正式 data/scouting.db 零写入（大小与 mtime 未变）",
            real_db_before == real_db_after,
            expect=f"before={real_db_before}",
            actual=f"after={real_db_after}",
        )

        # dist 新鲜度（WARN，不算失败；源比产物新时提醒）
        newest_src = max(
            (p.stat().st_mtime for p in (ROOT / "frontend" / "src").rglob("*") if p.is_file()),
            default=0,
        )
        dist_mtime = (DIST / "index.html").stat().st_mtime
        if newest_src > dist_mtime:
            warn(
                "B27",
                "frontend/dist 是否新于 src",
                f"src 最新 {time.strftime('%H:%M:%S', time.localtime(newest_src))} 晚于 dist "
                f"{time.strftime('%H:%M:%S', time.localtime(dist_mtime))} —— dist 可能过期，本次仍按现有 dist 验证",
            )
        else:
            warn(
                "B27",
                "frontend/dist 新鲜度",
                f"dist {time.strftime('%H:%M:%S', time.localtime(dist_mtime))} ≥ src 最新 "
                f"{time.strftime('%H:%M:%S', time.localtime(newest_src))}，产物是新的",
            )

    finally:
        stop_server(proc, out_file)
        if server_log.exists() and server_log.stat().st_size > 0:
            tail = server_log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-5:]
            if tail:
                emit("---- server.log 末尾 ----")
                for line in tail:
                    emit(line)
        passed = sum(1 for item in ITEMS if item["status"] == "PASS")
        failed = sum(1 for item in ITEMS if item["status"] == "FAIL")
        skipped = sum(1 for item in ITEMS if item["status"] == "SKIP")
        counted = passed + failed
        emit("")
        if failed:
            emit("失败清单：")
            for item in ITEMS:
                if item["status"] == "FAIL":
                    emit(f"  - {item['id']} {item['title']}")
                    emit(f"    期望 {item['expect']}")
                    emit(f"    实际 {item['actual']}")
        if skipped:
            emit(f"跳过 {skipped} 项（未计入分母）")
        emit(f"BROWSER E2E RESULT: {'PASS' if not failed else 'FAIL'} {passed}/{counted}")
        LOG_PATH.write_text("\n".join(_LOG_LINES) + "\n", encoding="utf-8")
        if failed:
            emit(f"日志已写：{LOG_PATH}")
            emit(f"临时数据根保留（排查用）：{temp_root}")
        else:
            shutil.rmtree(temp_root, ignore_errors=True)
            emit(f"日志已写：{LOG_PATH}（临时数据根已清理）")

    return 0 if not any(item["status"] == "FAIL" for item in ITEMS) else 1


def section(title: str) -> None:
    emit("")
    emit(f"===== {title} =====")


if __name__ == "__main__":
    sys.exit(main())
