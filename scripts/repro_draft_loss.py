#!/usr/bin/env python
"""repro_draft_loss.py — 复现「草稿整体覆盖服务器档案 → 提交删掉队友字段」。

不依赖浏览器：直接按前端 buildPayload 的语义构造 payload，证明后端确实会删字段。
纯标准库，自起临时实例 + 临时数据根，正式 data/ 零写入。

用法：
    python scripts/repro_draft_loss.py
    python scripts/repro_draft_loss.py --keep   # 保留临时数据根便于排查
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
FORMS_JSON = BACKEND_DIR / "config" / "forms.json"

TEAM_A = "40001"
TEAM_B = "40002"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def req(method: str, url: str, body: dict | None = None) -> tuple[int, dict]:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def upload_teams(base: str, csv_bytes: bytes) -> tuple[int, dict]:
    """multipart 上传队伍 CSV（纯标准库手工拼 body）。"""
    boundary = "----repro" + uuid.uuid4().hex
    parts = [
        f"--{boundary}",
        'Content-Disposition: form-data; name="file"; filename="teams.csv"',
        "Content-Type: text/csv",
        "",
    ]
    body = "\r\n".join(parts).encode("utf-8") + b"\r\n" + csv_bytes + b"\r\n" + f"--{boundary}--\r\n".encode("utf-8")
    request = urllib.request.Request(
        f"{base}/api/teams/import",
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def load_off_field_fields() -> list[dict]:
    with open(FORMS_JSON, encoding="utf-8") as handle:
        data = json.load(handle)
    form = data["forms"]["off_field"]
    return [field for field in form["fields"] if field["type"] != "image"]


def sample_value(field: dict) -> object:
    """按题型造一个合法值。"""
    kind = field["type"]
    if kind == "single_choice":
        options = field.get("options") or []
        return options[0]["key"] if options and isinstance(options[0], dict) else "x"
    if kind == "multi_choice":
        options = field.get("options") or []
        first = options[0]["key"] if options and isinstance(options[0], dict) else "x"
        return [first]
    if kind == "number":
        return 3
    if kind == "boolean":
        return True
    return "样例文字"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="保留临时数据根")
    args = parser.parse_args()

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    temp_root = Path(tempfile.mkdtemp(prefix="scouting-repro-"))
    env = dict(os.environ)
    env["SCOUTING_DATA_ROOT"] = str(temp_root)
    env["PYTHONIOENCODING"] = "utf-8"

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    results: list[tuple[bool, str, str]] = []

    def check(ok: bool, name: str, detail: str = "") -> None:
        results.append((ok, name, detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"\n        {detail}" if detail else ""))

    try:
        deadline = time.time() + 40
        ready = False
        while time.time() < deadline:
            try:
                status, _ = req("GET", f"{base}/api/health")
                if status == 200:
                    ready = True
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.3)
        if not ready:
            print("启动失败：/api/health 一直不通")
            return 2

        print(f"目标: {base}  临时数据根: {temp_root}")
        print("=" * 72)

        fields = load_off_field_fields()
        all_keys = [field["key"] for field in fields]
        full_payload = {field["key"]: sample_value(field) for field in fields}
        print(f"off_field 可填字段 {len(all_keys)} 个: {all_keys}")

        # 队号必须先存在于队伍库，否则 POST 会 404 TEAM_NOT_FOUND
        team_csv = (
            "team_key,team_name,city,note\n"
            f"{TEAM_A},复现队甲,测试市,草稿丢失复现\n"
            f"{TEAM_B},复现队乙,测试市,草稿丢失复现\n"
        ).encode("utf-8")
        status, body = upload_teams(base, team_csv)
        check(status == 200, "S0 导入队伍库（POST 前置）", f"status={status} {body.get('imported')} 支")
        print("-" * 72)

        # ---- S1/S2：队友 A 提交完整档案
        status, body = req(
            "POST",
            f"{base}/api/responses",
            {"form_type": "off_field", "team_key": TEAM_A, "submitter": "队友A", "payload": full_payload},
        )
        check(status == 201, "S1 队友A 提交完整档案", f"status={status} id={body.get('id')} err={body.get('code')}")
        record_id = body.get("id")

        status, body = req(
            "GET", f"{base}/api/responses?form_type=off_field&team_key={TEAM_A}&mode=current_profile&limit=1"
        )
        items = body.get("items") or []
        server_payload = (items[0].get("payload") if items else {}) or {}
        check(
            len(server_payload) == len(all_keys),
            "S2 服务器档案字段齐全",
            f"server={len(server_payload)} expected={len(all_keys)}",
        )

        # ---- S3：队友 B 只填了 3 题（草稿只有 3 个 key）
        draft_keys = all_keys[:3]
        draft_values = {key: full_payload[key] for key in draft_keys}
        # 前端 bug：values 被草稿整体替换
        buggy_values = dict(draft_values)
        # 前端应为：服务器档案为基底，草稿覆盖同名
        correct_values = {**server_payload, **draft_values}

        def build_payload(values: dict) -> dict:
            """模拟 buildPayload(includeEmptyAsNull=True)：缺失/空 → null。"""
            out: dict = {}
            for key in all_keys:
                value = values.get(key)
                empty = value is None or value == "" or value == [] or value == {}
                out[key] = None if empty else value
            return out

        buggy_payload = build_payload(buggy_values)
        null_count = sum(1 for value in buggy_payload.values() if value is None)
        check(
            null_count == len(all_keys) - len(draft_keys),
            "S3 bug 路径：草稿替换后其余字段变 null",
            f"null_count={null_count} expected={len(all_keys) - len(draft_keys)}",
        )

        # ---- S4/S5/S6：PATCH 上去，验证真的删字段
        status, body = req(
            "PATCH", f"{base}/api/responses/{record_id}", {"payload": buggy_payload, "edited_by": "队友B"}
        )
        check(status == 200, "S4 bug 路径 PATCH 被接受", f"status={status} err={body.get('code')}")

        status, body = req(
            "GET", f"{base}/api/responses?form_type=off_field&team_key={TEAM_A}&mode=current_profile&limit=1"
        )
        items = body.get("items") or []
        after_payload = (items[0].get("payload") if items else {}) or {}
        lost = [key for key in server_payload if key not in after_payload]
        check(
            len(lost) == len(all_keys) - len(draft_keys),
            "S5 ★ 数据丢失：A 的字段被 B 删掉",
            f"丢失 {len(lost)} 个: {lost}",
        )
        check(
            len(after_payload) == len(draft_keys),
            "S6 ★ 档案从完整塌缩成 3 字段",
            f"after={len(after_payload)}: {sorted(after_payload.keys())}",
        )

        # ---- S7：edit_log 是否记成「B 删除」（直接查库，契约未暴露读端点）
        db_path = temp_root / "data" / "scouting.db"
        check(db_path.exists(), "S7a 临时库文件存在", f"path={db_path}")
        if db_path.exists():
            conn = sqlite3.connect(str(db_path))
            try:
                rows = conn.execute(
                    "SELECT field_key, old_value, new_value, edited_by FROM edit_log WHERE response_id = ?",
                    (record_id,),
                ).fetchall()
            finally:
                conn.close()
            deleted = [row for row in rows if row[2] is None]
            check(
                len(deleted) >= len(all_keys) - len(draft_keys),
                "S7 ★ edit_log 记成「B 删除了这些字段」（假账）",
                f"deletion_entries={len(deleted)} 条，样例={[r[0] for r in deleted[:4]]}",
            )

        # ---- S8：对照，叠加语义不丢
        status, _ = req(
            "POST",
            f"{base}/api/responses",
            {"form_type": "off_field", "team_key": TEAM_B, "submitter": "队友A", "payload": full_payload},
        )
        status, body = req(
            "GET", f"{base}/api/responses?form_type=off_field&team_key={TEAM_B}&mode=current_profile&limit=1"
        )
        items = body.get("items") or []
        rid2 = items[0].get("id") if items else None
        good_payload = build_payload(correct_values)
        good_nulls = sum(1 for value in good_payload.values() if value is None)
        req("PATCH", f"{base}/api/responses/{rid2}", {"payload": good_payload, "edited_by": "队友B"})
        status, body = req(
            "GET", f"{base}/api/responses?form_type=off_field&team_key={TEAM_B}&mode=current_profile&limit=1"
        )
        items = body.get("items") or []
        good_after = (items[0].get("payload") if items else {}) or {}
        check(
            good_nulls == 0 and len(good_after) == len(all_keys),
            "S8 对照：叠加语义下 0 个 null、字段不减少",
            f"nulls={good_nulls} after={len(good_after)} expected={len(all_keys)}",
        )

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        if args.keep:
            print(f"临时数据根保留: {temp_root}")
        else:
            shutil.rmtree(temp_root, ignore_errors=True)

    print("=" * 72)
    passed = sum(1 for ok, _, _ in results if ok)
    total = len(results)
    verdict = "CONFIRMED" if passed == total else "NOT-CONFIRMED"
    print(f"REPRO RESULT: {verdict} {passed}/{total}")
    for ok, name, detail in results:
        if not ok:
            print(f"  - {name}: {detail}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
