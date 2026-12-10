#!/usr/bin/env python
"""seed_scale.py —— 40 队 / 完整赛程 / 20 队员 / 随机答卷的规模数据播种器。

全部走 **HTTP API**（和真实手机同一条路径），因此同时验证校验层、
CSV 导入、图片处理与并发合并逻辑。

接口依据（GET /openapi.json 实测）：
  - 队伍只能 CSV 导入：POST /api/teams/import   （列 team_number,team_name,city,organization）
  - 赛程只能 CSV 导入：POST /api/matches/import（列 match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2）
  - 答卷：POST /api/responses
  - 图片：POST /api/responses/{id}/images（字段名 files，可多张）

用法：
    python scripts/seed_scale.py                       # 播种到 127.0.0.1:8000
    python scripts/seed_scale.py --base http://x:8000
    python scripts/seed_scale.py --dry                 # 只打印计划
退出码：0 = 无失败；1 = 有失败。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import random
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
import zlib
from datetime import datetime, timedelta, timezone

MY_TEAM = "19725"
CN_TZ = timezone(timedelta(hours=8))

TEAM_KEYS = [MY_TEAM] + [str(10000 + i * 137) for i in range(1, 40)]

TEAM_NAMES = [
    "深圳中学", "Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta", "Eta",
    "Theta", "Iota", "Kappa", "Lambda", "Mu", "Nu", "Xi", "Omicron",
    "Pi", "Rho", "Sigma", "Tau", "Upsilon", "Phi", "Chi", "Psi", "Omega",
    "龙岗中学", "南山外国语", "深圳实验", "宝安中学", "红岭中学",
    "翠园中学", "育才中学", "南头中学", "科学高中", "深大附中",
    "福田中学", "罗湖外语", "光明中学", "龙华中学", "坪山中学",
]

MEMBERS = [f"队员{i:02d}" for i in range(1, 21)]


def tiny_png(seed: int, w: int = 64, h: int = 64) -> bytes:
    rnd = random.Random(seed)
    r, g, b = rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)
    raw = b"".join(b"\x00" + bytes([r, g, b]) * w for _ in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def http_json(base: str, method: str, path: str, body=None, timeout=60):
    url = base.rstrip("/") + path
    data, headers = None, {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode("utf-8"))
        except Exception:
            return exc.code, raw.decode("utf-8", "replace")
    except Exception as exc:
        return 0, str(exc)


def http_files(base: str, path: str, files: list[tuple[str, str, bytes, str]], timeout=60):
    """files = [(字段名, 文件名, 内容, content-type), ...]"""
    boundary = "----seed" + uuid.uuid4().hex
    body = bytearray()
    for field, filename, content, ctype in files:
        body += f"--{boundary}\r\n".encode()
        body += (f'Content-Disposition: form-data; name="{field}"; '
                 f'filename="{filename}"\r\n').encode()
        body += f"Content-Type: {ctype}\r\n\r\n".encode()
        body += content + b"\r\n"
    body += f"--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        base.rstrip("/") + path, data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "Accept": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode("utf-8"))
        except Exception:
            return exc.code, raw.decode("utf-8", "replace")
    except Exception as exc:
        return 0, str(exc)


def load_forms(base: str):
    st, data = http_json(base, "GET", "/api/config/forms")
    if st != 200:
        raise SystemExit(f"读表单配置失败 {st}: {data}")
    return data["forms"]


def pick_options(field: dict):
    return [o["key"] for o in field.get("options") or [] if isinstance(o, dict) and "key" in o]


def build_on_field(forms, rnd: random.Random, match_label: str) -> dict:
    # match_label 是 raw_response 的**列**（D-041），不属于 payload，放在顶层传。
    payload: dict = {}
    for f in forms["on_field"]["fields"]:
        key, typ = f["key"], f["type"]
        opts = pick_options(f)
        if typ == "single_choice" and opts:
            payload[key] = rnd.choice(opts)
        elif typ == "multi_choice" and opts:
            payload[key] = rnd.sample(opts, rnd.randint(1, min(3, len(opts))))
        elif typ == "number":
            hi = 60 if "balls" in key else (10 if ("rating" in key or "tips" in key) else 500)
            payload[key] = rnd.randint(0, hi)
        elif typ == "boolean":
            payload[key] = rnd.random() < 0.6
        elif typ == "text":
            payload[key] = rnd.choice([
                "射手很稳，卡球一次", "底盘快，自动阶段撞蜂巢准",
                "双飞轮，远射有威胁", "防守强硬，容易被推",
            ])
        elif typ == "path_list":
            payload[key] = [{"points": [[round(rnd.random(), 3), round(rnd.random(), 3)]
                                        for _ in range(6)]}
                            for _ in range(rnd.randint(1, 2))]
        elif typ == "tap_dots":
            payload[key] = [[round(rnd.random(), 3), round(rnd.random(), 3)]
                            for _ in range(rnd.randint(2, 6))]
    return payload


def build_off_field(forms, rnd: random.Random) -> dict:
    payload: dict = {}
    for f in forms["off_field"]["fields"]:
        key, typ = f["key"], f["type"]
        opts = pick_options(f)
        if typ == "single_choice" and opts:
            payload[key] = rnd.choice(opts)
        elif typ == "multi_choice" and opts:
            payload[key] = rnd.sample(opts, rnd.randint(1, min(3, len(opts))))
        elif typ == "number":
            payload[key] = rnd.randint(8, 20) if "weight" in key else rnd.randint(0, 50)
        elif typ == "boolean":
            payload[key] = rnd.random() < 0.65
        elif typ == "text":
            payload[key] = rnd.choice([
                "他们说决赛会用双飞轮", "电机是 goBILDA 5203，射程约 3 米",
                "自动阶段只有撞蜂巢，不捡球", "备件带了两套发射器",
            ])
        elif typ == "image":
            payload[key] = []
    return payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--teams", type=int, default=40)
    ap.add_argument("--members", type=int, default=20)
    ap.add_argument("--seed", type=int, default=20261210)
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    rnd = random.Random(args.seed)
    base = args.base

    st, health = http_json(base, "GET", "/api/health")
    if st != 200:
        print(f"[失败] 服务不可用 {st}: {health}")
        return 1
    print(f"[环境] {base} · config_ver={health.get('config_ver')} · "
          f"db={health.get('db_path') or health.get('db')}")

    forms = load_forms(base)
    team_keys = TEAM_KEYS[: args.teams]
    members = MEMBERS[: args.members]
    print(f"[计划] 队伍 {len(team_keys)} · 队员 {len(members)} · 随机种子 {args.seed}")
    if args.dry:
        print("[dry] 只打印，不写入。")
        return 0

    failures: list[str] = []

    # ---- 1. 队伍 CSV 导入
    print("\n== 1. 队伍 CSV 导入 ==")
    lines = ["team_number,team_name,city,organization"]
    for idx, key in enumerate(team_keys):
        lines.append(f"{key},{TEAM_NAMES[idx % len(TEAM_NAMES)]},深圳,测试导入")
    csv_bytes = ("\n".join(lines) + "\n").encode("utf-8-sig")
    st, body = http_files(base, "/api/teams/import",
                          [("file", "teams.csv", csv_bytes, "text/csv")])
    print(f"  HTTP {st} -> {json.dumps(body, ensure_ascii=False)[:400] if isinstance(body, dict) else str(body)[:300]}")
    if st != 200:
        failures.append(f"队伍导入 {st}")

    # ---- 2. 赛程 CSV 导入
    print("\n== 2. 赛程 CSV 导入 ==")
    start = datetime(2026, 12, 11, 9, 0, tzinfo=CN_TZ)
    pool = [k for k in team_keys if k != MY_TEAM]
    rnd.shuffle(pool)
    matches = [{
        "match_label": "Q-100", "match_no": 100,
        "scheduled_at": (start + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M"),
        "red_1": MY_TEAM, "red_2": pool[0], "blue_1": pool[1], "blue_2": pool[2],
    }]
    rest, no = pool[3:], 101
    for i in range(0, len(rest) - 3, 4):
        quad = rest[i:i + 4]
        matches.append({
            "match_label": f"Q-{no}", "match_no": no,
            "scheduled_at": (start + timedelta(minutes=30 * (no - 99))).strftime("%Y-%m-%d %H:%M"),
            "red_1": quad[0], "red_2": quad[1], "blue_1": quad[2], "blue_2": quad[3],
        })
        no += 1

    mlines = ["match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2"]
    for m in matches:
        mlines.append(f"{m['match_label']},{m['match_no']},{m['scheduled_at']},"
                      f"{m['red_1']},{m['red_2']},{m['blue_1']},{m['blue_2']}")
    mbytes = ("\n".join(mlines) + "\n").encode("utf-8-sig")
    st, body = http_files(base, "/api/matches/import",
                          [("file", "matches.csv", mbytes, "text/csv")])
    print(f"  HTTP {st} -> {json.dumps(body, ensure_ascii=False)[:400] if isinstance(body, dict) else str(body)[:300]}")
    if st != 200:
        failures.append(f"赛程导入 {st}")
    labels = [m["match_label"] for m in matches]

    # ---- 3. 答卷（串行 + 并发混合）
    print("\n== 3. 造答卷（含并发） ==")
    tasks = []
    for key in team_keys:
        for _ in range(rnd.randint(1, 4)):
            payload = build_on_field(forms, rnd, "")
            payload["__match_label__"] = rnd.choice(labels)
            tasks.append(("on_field", key, payload))
        if rnd.random() < 0.35:
            payload = build_off_field(forms, rnd)
            payload["__match_label__"] = None
            tasks.append(("off_field", key, payload))
    rnd.shuffle(tasks)
    n_conc = max(1, len(tasks) * 15 // 100)
    conc, serial = tasks[:n_conc], tasks[n_conc:]

    def submit(item):
        form_type, team_key, payload = item
        st, body = http_json(base, "POST", "/api/responses", {
            "form_type": form_type, "team_key": team_key,
            "match_label": payload.pop("__match_label__", None),
            "submitter": rnd.choice(members), "payload": payload,
        })
        return st, team_key, form_type, body

    results = []
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, len(conc))) as ex:
        results.extend(ex.map(submit, conc))
    print(f"  并发批 {len(conc)} 条 · {time.perf_counter() - t0:.2f}s")

    t0 = time.perf_counter()
    for item in serial:
        results.append(submit(item))
    print(f"  串行批 {len(serial)} 条 · {time.perf_counter() - t0:.2f}s")

    good = [r for r in results if r[0] in (200, 201)]
    bad = [r for r in results if r[0] not in (200, 201)]
    print(f"  成功 {len(good)} / 失败 {len(bad)}")
    for st, tk, ft, body in bad[:6]:
        print(f"    ! {tk} {ft} -> {st} {str(body)[:150]}")
    if bad:
        failures.append(f"答卷失败 {len(bad)}/{len(results)}")

    ids = [r[3]["id"] for r in good if isinstance(r[3], dict) and "id" in r[3]]

    # ---- 4. 图片并发上传
    print("\n== 4. 图片并发上传 ==")
    targets = ids[: max(1, len(ids) * 40 // 100)]

    def upload(rid):
        return http_files(base, f"/api/responses/{rid}/images",
                          [("files", f"r{rid}.png", tiny_png(rid), "image/png")])

    up_ok = up_bad = 0
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for st, body in ex.map(upload, targets):
            if st in (200, 201):
                up_ok += 1
            else:
                up_bad += 1
                if up_bad <= 4:
                    print(f"    ! -> {st} {str(body)[:140]}")
    print(f"  成功 {up_ok} / 失败 {up_bad}（{len(targets)} 个目标 · {time.perf_counter() - t0:.2f}s）")
    if up_bad:
        failures.append(f"图片失败 {up_bad}/{len(targets)}")

    # ---- 5. 规模核对
    print("\n== 5. 最终规模 ==")
    for path, label in (("/api/teams?limit=500", "队伍"),
                        ("/api/matches?limit=500", "赛程"),
                        ("/api/responses?mode=all_records&limit=1", "答卷")):
        st, body = http_json(base, "GET", path)
        if st == 200 and isinstance(body, dict):
            print(f"  {label}: total={body.get('total')} 本页={len(body.get('items') or [])}")
        else:
            print(f"  {label}: 读取失败 {st} {str(body)[:100]}")
            failures.append(f"汇总读取 {label}")

    print("\n== 结论 ==")
    if failures:
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("  ✓ 全部成功")
    return 0


if __name__ == "__main__":
    sys.exit(main())
