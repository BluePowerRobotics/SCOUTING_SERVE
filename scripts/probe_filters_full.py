#!/usr/bin/env python
"""probe_filters_full.py —— 用真实数据逐项验证「筛选」到底能不能用。

probe_filters.py 只验了最基本的几个维度；本脚本在**已铺满规模数据**的库上，
把每个筛选维度单独打一遍，并对结果做一致性断言：

  1. form_type / team_key / flagged / superseded / submitter 各自过滤
  2. 组合过滤（team_key + form_type）结果必须是两者的交集
  3. 分页不重不漏（limit+offset 遍历总数与 total 一致）
  4. 排序稳定（同一请求打两次，顺序一致）
  5. current_profile 模式每队最多一条
  6. 空结果的组合返回 200 + 空数组，不是 500

用法：python scripts/probe_filters_full.py [--base http://127.0.0.1:8000]
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request


def get(base: str, path: str, **params: object) -> tuple[int, object]:
    if params:
        path += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(base + path, timeout=120) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return exc.code, raw.decode("utf-8", "replace")


# 服务端把 limit 卡在 500（超过直接 400），所以「取全量」必须自己翻页。
PAGE_LIMIT = 500


def fetch_all(base: str, path: str, **params: object) -> tuple[int, list[dict], int | None]:
    """按 PAGE_LIMIT 翻页取完所有条目，返回 (状态码, 条目列表, total)。"""
    collected: list[dict] = []
    offset = 0
    total: int | None = None
    while True:
        status, body = get(base, path, **{**params, "limit": PAGE_LIMIT, "offset": offset})
        if status != 200 or not isinstance(body, dict):
            return status, collected, total
        if total is None:
            total = body.get("total")
        batch = body.get("items") or []
        if not batch:
            break
        collected.extend(batch)
        offset += PAGE_LIMIT
        if total is not None and offset >= total:
            break
        if offset > 100_000:  # 兜底，防止服务端不认 offset 时死循环
            break
    return 200, collected, total


class Checker:
    def __init__(self) -> None:
        self.ok = 0
        self.fail = 0
        self.failures: list[str] = []

    def check(self, name: str, cond: bool, expect: object, actual: object) -> None:
        if cond:
            self.ok += 1
            print(f"  ✓ {name}")
        else:
            self.fail += 1
            self.failures.append(name)
            print(f"  ✗ {name}\n      期望: {expect}\n      实际: {actual}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    ck = Checker()

    status, health = get(base, "/api/health")
    if status != 200:
        print(f"[失败] 服务不可用 HTTP {status}")
        return 1
    print(f"[环境] {base} · config_ver={health.get('config_ver')}")

    # 先拿全量，后面各项都跟它比（limit 上限 500，必须自己翻页）
    status, all_items, total = fetch_all(base, "/api/responses", mode="all_records")
    if status != 200:
        print(f"[失败] 读全量答卷失败 HTTP {status}")
        return 1
    print(f"[基线] 全量答卷 total={total}，本次取到 {len(all_items)} 条\n")

    if not all_items:
        print("[失败] 库里没有答卷，先跑 scripts/simulate_matchday.py")
        return 1

    # ---- 1. 单维度过滤 -------------------------------------------------
    print("=== A. 单维度过滤 ===")
    for form_type in ("on_field", "off_field", "direct"):
        status, items, _ = fetch_all(base, "/api/responses", mode="all_records",
                                     form_type=form_type)
        expected = [it for it in all_items if it.get("form_type") == form_type]
        ck.check(
            f"form_type={form_type} 只返回该表单",
            status == 200 and len(items) == len(expected)
            and all(it.get("form_type") == form_type for it in items),
            f"{len(expected)} 条且全为 {form_type}",
            f"{len(items)} 条，类型集合 {sorted({it.get('form_type') for it in items})}",
        )

    # 挑一个记录最多的队来验 team_key 过滤
    counts: dict[str, int] = {}
    for it in all_items:
        counts[str(it.get("team_key"))] = counts.get(str(it.get("team_key")), 0) + 1
    busiest = max(counts, key=lambda k: counts[k])
    status, items, _ = fetch_all(base, "/api/responses", mode="all_records", team_key=busiest)
    ck.check(
        f"team_key={busiest}（记录最多，{counts[busiest]} 条）只返回该队",
        status == 200 and len(items) == counts[busiest]
        and all(str(it.get("team_key")) == busiest for it in items),
        f"{counts[busiest]} 条且全为该队",
        f"{len(items)} 条",
    )

    # flagged / superseded
    for flag_name, flag_value in (("flagged", 1), ("superseded", 1)):
        status, items, _ = fetch_all(base, "/api/responses", mode="all_records",
                                     **{flag_name: flag_value})
        if flag_name == "flagged":
            expected = [it for it in all_items if it.get("flagged")]
            good = all(it.get("flagged") for it in items)
        else:
            expected = [it for it in all_items if it.get("is_superseded")]
            good = all(it.get("is_superseded") for it in items)
        ck.check(
            f"{flag_name}=1 只返回被标记的（{len(expected)} 条）",
            status == 200 and len(items) == len(expected) and good,
            f"{len(expected)} 条",
            f"{len(items)} 条",
        )

    # submitter
    subs: dict[str, int] = {}
    for it in all_items:
        subs[str(it.get("submitter"))] = subs.get(str(it.get("submitter")), 0) + 1
    busiest_sub = max(subs, key=lambda k: subs[k])
    status, items, _ = fetch_all(base, "/api/responses", mode="all_records",
                                 submitter=busiest_sub)
    ck.check(
        f"submitter={busiest_sub}（{subs[busiest_sub]} 条）只返回该人",
        status == 200 and len(items) == subs[busiest_sub]
        and all(str(it.get("submitter")) == busiest_sub for it in items),
        f"{subs[busiest_sub]} 条",
        f"{len(items)} 条",
    )

    # ---- 2. 组合过滤 = 交集 --------------------------------------------
    print("\n=== B. 组合过滤（必须是交集）===")
    status, items, _ = fetch_all(base, "/api/responses", mode="all_records",
                                 team_key=busiest, form_type="on_field")
    expected = [
        it for it in all_items
        if str(it.get("team_key")) == busiest and it.get("form_type") == "on_field"
    ]
    ck.check(
        f"team_key={busiest} + form_type=on_field 等于交集",
        status == 200 and len(items) == len(expected),
        f"{len(expected)} 条",
        f"{len(items)} 条",
    )

    # ---- 3. 分页不重不漏 ----------------------------------------------
    print("\n=== C. 分页不重不漏 ===")
    page_size = 7
    seen: list[int] = []
    offset = 0
    guard = 0
    while guard < 200:
        guard += 1
        status, body = get(base, "/api/responses", mode="all_records",
                           limit=page_size, offset=offset)
        if status != 200:
            ck.check("分页请求成功", False, "HTTP 200", f"HTTP {status}")
            break
        batch = (body or {}).get("items") or []
        if not batch:
            break
        seen.extend(int(it["id"]) for it in batch)
        offset += page_size
    ck.check(
        f"逐页遍历（每页 {page_size}）拿到 {len(seen)} 条，与 total 一致且无重复",
        len(seen) == total and len(set(seen)) == len(seen),
        f"{total} 条且 id 唯一",
        f"{len(seen)} 条，去重后 {len(set(seen))} 条",
    )

    # ---- 4. 排序稳定 ---------------------------------------------------
    print("\n=== D. 排序稳定 ===")
    _, a = get(base, "/api/responses", mode="all_records", limit=30)
    _, b = get(base, "/api/responses", mode="all_records", limit=30)
    ids_a = [it["id"] for it in (a or {}).get("items") or []]
    ids_b = [it["id"] for it in (b or {}).get("items") or []]
    ck.check("同一请求打两次顺序一致", ids_a == ids_b, "完全相同", f"{len(ids_a)} vs {len(ids_b)}")

    # ---- 5. current_profile 每队最多一条 -------------------------------
    print("\n=== E. current_profile 语义 ===")
    status, items, _ = fetch_all(base, "/api/responses", mode="current_profile",
                                 form_type="off_field")
    keys = [str(it.get("team_key")) for it in items]
    ck.check(
        f"current_profile 返回 {len(items)} 条，每队最多一条",
        status == 200 and len(keys) == len(set(keys)),
        "队号不重复",
        f"{len(keys)} 条 / {len(set(keys))} 个队号",
    )
    ck.check(
        "current_profile 不含已作废记录",
        all(not it.get("is_superseded") for it in items),
        "全部 is_superseded=false",
        f"{sum(1 for it in items if it.get('is_superseded'))} 条已作废",
    )

    # ---- 6. 空结果不报错 ----------------------------------------------
    print("\n=== F. 空结果与边界 ===")
    status, body = get(base, "/api/responses", mode="all_records",
                       team_key="99999", limit=10)
    ck.check(
        "不存在的队号返回 200 + 空数组",
        status == 200 and not ((body or {}).get("items") or []),
        "200 / items=[]",
        f"{status} / items={len((body or {}).get('items') or [])}",
    )
    status, body = get(base, "/api/responses", mode="all_records", limit=1, offset=10_000_000)
    ck.check(
        "超大 offset 返回 200 + 空数组",
        status == 200 and not ((body or {}).get("items") or []),
        "200 / items=[]",
        f"{status}",
    )
    status, body = get(base, "/api/responses", mode="all_records", form_type="not_a_form")
    ck.check(
        "非法 form_type 被拒（4xx）",
        400 <= status < 500,
        "4xx",
        f"{status}",
    )

    print("\n=== 结论 ===")
    if ck.fail == 0:
        print(f"  ✓ 全部通过（{ck.ok} 项）")
        return 0
    print(f"  ✗ 失败 {ck.fail} 项 / 共 {ck.ok + ck.fail} 项")
    for name in ck.failures:
        print(f"    - {name}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
