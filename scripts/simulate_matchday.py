#!/usr/bin/env python
"""simulate_matchday.py —— 按 members.json 的 20 名队员轮流随机提交，含并发突发。

与 seed_scale.py 的区别：
  - seed_scale 是「一次性铺数据」，队号/提交人是硬编码常量；
  - 本脚本模拟**比赛日真实节奏**：20 名队员按名单轮流领任务，其中若干轮是
    多人同时上传（模拟看台上几个人一起点提交），用来压并发写与图片上传。

纪律：
  - 只打真实服务的 HTTP 接口，不碰库；
  - 每个 payload 都按 forms.json 的类型/选项/范围生成，避免被校验拒绝；
  - 结束打印每名队员的提交数、并发批耗时、以及简报能否正常读。

用法：python scripts/simulate_matchday.py [--base http://127.0.0.1:8000] [--rounds 3] [--burst 6]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO_ROOT / "backend" / "config"

random.seed(20261210)


# --------------------------------------------------------------------- HTTP
def _req(method: str, url: str, body: Any = None, headers: dict | None = None) -> tuple[int, Any]:
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return exc.code, raw.decode("utf-8", "replace")


# ------------------------------------------------------- payload 生成器
def make_png(w: int = 12, h: int = 9, tint: int = 0) -> bytes:
    """纯标准库生成一张最小 PNG（模拟队员现场拍的照片）。"""
    import struct
    import zlib

    raw = b""
    for y in range(h):
        raw += b"\x00"
        for x in range(w):
            raw += bytes(((x * 20 + tint) % 256, (y * 25 + tint) % 256, (tint * 3) % 256))
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def build_payload(form_def: dict, rng: random.Random) -> dict:
    """按 forms.json 的字段定义随机生成一份合法 payload。"""
    payload: dict[str, Any] = {}
    for field in form_def["fields"]:
        key = field["key"]
        ftype = field["type"]
        # 现场观察不需要每项都填，留空是常态（也顺便验证「空字段不被写成 0」）
        if rng.random() < 0.18:
            continue
        if ftype == "single_choice":
            payload[key] = rng.choice(field["options"])["key"]
        elif ftype == "multi_choice":
            picks = rng.sample(field["options"], rng.randint(1, len(field["options"])))
            payload[key] = [p["key"] for p in picks]
        elif ftype == "number":
            lo = field.get("min", 0)
            hi = field.get("max", 10)
            payload[key] = rng.randint(int(lo), int(hi))
        elif ftype == "boolean":
            payload[key] = rng.random() < 0.5
        elif ftype == "text":
            payload[key] = rng.choice(
                ["快、稳，自动只撞蜂巢", "双飞轮，射程够远", "底盘打滑，转弯慢", "备件齐全，卡球少"]
            )
        elif ftype == "path_list":
            n_paths = rng.randint(1, 2)
            payload[key] = [
                {
                    "points": [
                        [round(rng.uniform(0.1, 0.9), 3), round(rng.uniform(0.1, 0.9), 3)]
                        for _ in range(rng.randint(3, 6))
                    ]
                }
                for _ in range(n_paths)
            ]
        elif ftype == "tap_dots":
            payload[key] = [
                [round(rng.uniform(0.1, 0.9), 3), round(rng.uniform(0.1, 0.9), 3)]
                for _ in range(rng.randint(1, 4))
            ]
        # image 类型不在 payload 里，走单独上传端点
    return payload


# --------------------------------------------------------------------- 主流程
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--rounds", type=int, default=3, help="每人领几轮任务")
    ap.add_argument("--burst", type=int, default=6, help="每轮里几人同时提交")
    ap.add_argument("--seed", type=int, default=20261210)
    args = ap.parse_args()
    global random
    random = random.Random(args.seed)

    base = args.base.rstrip("/")
    forms = json.loads((CONFIG_DIR / "forms.json").read_text(encoding="utf-8"))["forms"]
    members = json.loads((CONFIG_DIR / "members.json").read_text(encoding="utf-8"))
    names = [m["name"] for m in members]
    print(f"[准备] 队员 {len(names)} 人：{names[0]} … {names[-1]}")

    # 赛程里的场次（on_field 需要 match_label）
    _, matches = _req("GET", base + "/api/matches?limit=500")
    match_labels = [m["match_label"] for m in (matches or {}).get("items", [])]
    # 队伍（提交对象）
    _, teams = _req("GET", base + "/api/teams?limit=500")
    team_keys = [t["team_key"] for t in (teams or {}).get("items", [])]
    print(f"[准备] 场次 {len(match_labels)} 个，队伍 {len(team_keys)} 支")
    if not match_labels or not team_keys:
        print("[失败] 赛程或队伍为空，先跑 scripts/seed_scale.py")
        return 1

    form_cycle = ["on_field", "on_field", "on_field", "off_field", "direct"]
    stats: dict[str, int] = {n: 0 for n in names}
    ok = fail = 0
    images_ok = images_fail = 0
    bursts: list[tuple[int, float]] = []

    def one_submission(member: str, form_type: str) -> tuple[bool, str]:
        form_def = forms[form_type]
        payload = build_payload(form_def, random)
        body: dict[str, Any] = {
            "form_type": form_type,
            "team_key": random.choice(team_keys),
            "submitter": member,
            "payload": payload,
        }
        if form_type == "on_field":
            body["match_label"] = random.choice(match_labels)
        status, resp = _req("POST", base + "/api/responses", body)
        if status not in (200, 201):
            return False, f"{status} {json.dumps(resp, ensure_ascii=False)[:160]}"
        # 顺手模拟现场拍照上传（on_field 才带图）
        if form_type == "on_field" and random.random() < 0.45 and resp.get("id"):
            boundary = "----sim" + uuid.uuid4().hex
            png = make_png(12, 9, random.randint(0, 200))
            parts = [
                f"--{boundary}".encode(),
                b'Content-Disposition: form-data; name="files"; filename="pit.png"',
                b"Content-Type: image/png",
                b"",
                png,
                f"--{boundary}--".encode(),
                b"",
            ]
            data = b"\r\n".join(parts)
            req = urllib.request.Request(
                f"{base}/api/responses/{resp['id']}/images",
                data=data,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return True, f"ok+img{r.status}"
            except urllib.error.HTTPError as exc:
                return False, f"img {exc.code}"
        return True, "ok"

    # 每轮：20 人各领一次；其中一部分用并发突发提交
    for round_no in range(1, args.rounds + 1):
        order = names[:]
        random.shuffle(order)
        idx = 0
        while idx < len(order):
            size = min(args.burst, len(order) - idx)
            batch = order[idx : idx + size]
            idx += size
            jobs = [(m, form_cycle[(round_no + i) % len(form_cycle)]) for i, m in enumerate(batch)]
            started = time.perf_counter()
            with ThreadPoolExecutor(max_workers=size) as pool:
                results = list(pool.map(lambda job: one_submission(*job), jobs))
            elapsed = time.perf_counter() - started
            bursts.append((size, elapsed))
            for (member, _), (good, detail) in zip(jobs, results):
                if good:
                    ok += 1
                    stats[member] += 1
                    if detail.startswith("ok+img"):
                        images_ok += 1
                    elif detail.startswith("img"):
                        images_fail += 1
                else:
                    fail += 1
                    print(f"  ✗ {member} {detail}")
            print(f"[第 {round_no} 轮] 并发 {size} 人 → {elapsed*1000:.0f} ms")

    print("\n=== 每名队员的提交数 ===")
    for name in names:
        print(f"  {name}: {stats[name]}")
    print("\n=== 汇总 ===")
    print(f"  答卷成功 {ok} / 失败 {fail}")
    print(f"  图片成功 {images_ok} / 失败 {images_fail}")
    if bursts:
        worst = max(bursts, key=lambda item: item[1])
        avg = sum(e for _, e in bursts) / len(bursts)
        print(f"  并发批 {len(bursts)} 次，平均 {avg*1000:.0f} ms，最慢 {worst[1]*1000:.0f} ms（{worst[0]} 人）")
    zero = [n for n in names if stats[n] == 0]
    print(f"  未提交的队员：{zero if zero else '无'}")

    # 收尾：简报还能不能正常读
    status, tactic = _req("GET", base + "/api/report/tactic")
    if status == 200:
        nm = tactic.get("next_match") or {}
        print(
            f"\n=== 简报自检 ===\n  HTTP {status}，下一场 {nm.get('match_label')}，"
            f"对手 {len(tactic.get('opponents') or [])} 队，同盟 {len(tactic.get('allies') or [])} 队"
        )
    else:
        print(f"\n[失败] 简报读取异常 HTTP {status}")

    return 0 if fail == 0 and images_fail == 0 and not zero else 1


if __name__ == "__main__":
    sys.exit(main())
