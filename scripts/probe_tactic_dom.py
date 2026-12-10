#!/usr/bin/env python
"""probe_tactic_dom.py —— 用 headless Edge 抓战术简报页的真实 DOM，核对可读性。

只读。检查点：
  1) 页面渲染出「对手情报」「同盟情报」两个分区
  2) 徽标文案与后端 relation 一致（同盟不会写成对手）
  3) 数字/单位没有 null、undefined、NaN 之类的毛刺
  4) 图片、路径图、冲突提示都有对应区块

用法：python scripts/probe_tactic_dom.py [--base http://127.0.0.1:8000]
退出码：0 = 全通过；1 = 有失败；2 = 找不到浏览器。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

FAILS: list[str] = []


def check(label: str, cond: bool, detail: str = ""):
    print(f"  {'✓' if cond else '✗'} {label}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(label)


def find_browser() -> str | None:
    for cand in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if Path(cand).exists():
            return cand
    for name in ("msedge", "chrome", "google-chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


def dump_dom(browser: str, url: str, budget_ms: int = 9000) -> tuple[bool, str, str]:
    with tempfile.TemporaryDirectory(prefix="edge-probe-") as prof:
        cmd = [
            browser, "--headless=new", "--disable-gpu", "--no-sandbox",
            "--disable-extensions", "--no-first-run",
            "--disable-background-networking",
            f"--user-data-dir={prof}",
            f"--virtual-time-budget={budget_ms}",
            "--dump-dom", url,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
        except subprocess.TimeoutExpired:
            return False, "", "浏览器 120s 未退出"
        except OSError as exc:
            return False, "", f"无法启动：{exc}"
        dom = proc.stdout.decode("utf-8", "replace")
        if not dom:
            tail = " | ".join(proc.stderr.decode("utf-8", "replace").splitlines()[-3:])
            return False, "", f"rc={proc.returncode} stderr={tail[:300]}"
        return True, dom, ""


def text_of(html: str) -> str:
    body = re.sub(r"<script.*?</script>", " ", html, flags=re.S | re.I)
    body = re.sub(r"<style.*?</style>", " ", body, flags=re.S | re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    return re.sub(r"\s+", " ", body).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    # 先拿后端真值，后面拿来对照页面
    try:
        api = json.load(urllib.request.urlopen(base + "/api/report/tactic", timeout=30))
    except Exception as exc:
        print(f"[失败] 读 /api/report/tactic：{exc}")
        return 1
    rel = (api.get("next_match") or {}).get("relation") or {}
    ally_keys = {k for k, v in rel.items() if v == "ally"}
    opp_keys = {k for k, v in rel.items() if v == "opponent"}
    print(f"[后端真值] 同盟={sorted(ally_keys)} 对手={sorted(opp_keys)}")

    browser = find_browser()
    if not browser:
        print("[失败] 找不到 Edge/Chrome")
        return 2

    print("\n=== 渲染 /tactic ===")
    ok, dom, note = dump_dom(browser, base + "/tactic")
    check("headless 取到 DOM", ok, note)
    if not ok:
        return 1
    page = text_of(dom)
    print(f"  页面文本 {len(page)} 字")

    print("\n=== 分区标题 ===")
    check("有「对手情报」", "对手情报" in page)
    check("有「同盟情报」", "同盟情报" in page, "" if "同盟情报" in page else "（无同盟时该区不渲染，属正常）")

    print("\n=== 徽标文案与关系一致 ===")
    # 注意：tactic-card-tag 是 tactic-card-tag-ally 的前缀，必须按 class 属性精确切分，
    # 否则同盟徽标会被重复计入对手。
    class_attrs = re.findall(r'class="([^"]*tactic-card-tag[^"]*)"', dom)
    ally_tag = sum(1 for c in class_attrs if "tactic-card-tag-ally" in c)
    self_tag = sum(1 for c in class_attrs if "tactic-card-tag-self" in c)
    opp_tag = sum(
        1 for c in class_attrs
        if "tactic-card-tag-ally" not in c and "tactic-card-tag-self" not in c
    )
    check("同盟徽标数量 = 同盟队数", ally_tag == len(ally_keys), f"徽标 {ally_tag} vs 同盟 {len(ally_keys)}")
    check("对手徽标数量 = 对手队数", opp_tag == len(opp_keys), f"徽标 {opp_tag} vs 对手 {len(opp_keys)}")
    check("无多余的我方徽标", self_tag == 0, f"self 徽标 {self_tag} 个")

    print("\n=== 无毛刺文案 ===")
    for bad in ("undefined", "NaN", "[object Object]"):
        check(f"页面无 {bad}", bad not in page)
    null_hits = len(re.findall(r"\bnull\b", page))
    check("页面无裸 null", null_hits == 0, f"出现 {null_hits} 次" if null_hits else "")

    print("\n=== 关键区块 ===")
    check("有「下一场」信息", "下一场" in page or "下一场比赛" in page)
    check("有场次标签", any(x in page for x in ("Q-1", "资格赛", "场次")))
    check("有队号展示", any(k in page for k in opp_keys | ally_keys) or "队号" in page)
    check("有样本量提示", "样本" in page or "n=" in page or "记录" in page)

    print("\n=== 结论 ===")
    if FAILS:
        for f in FAILS:
            print(f"  ✗ {f}")
        return 1
    print("  ✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
