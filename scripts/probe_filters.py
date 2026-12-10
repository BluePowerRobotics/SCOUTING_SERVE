#!/usr/bin/env python
"""probe_filters.py —— 规模数据下的列表筛选 / 分页 / 排序 / 简报可读性核查。

只读，不写库。针对 40 队 / 125 答卷的库跑一组断言，失败即打印期望与实际。
用法：python scripts/probe_filters.py [--base http://127.0.0.1:8000]
退出码：0 = 全通过；1 = 有失败。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

FAILS: list[str] = []


def get(base: str, path: str, params: dict | None = None):
    url = base.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw
    except Exception as e:
        return 0, str(e)


def check(label: str, cond: bool, detail: str = ""):
    mark = "✓" if cond else "✗"
    print(f"  {mark} {label}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(label)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    args = ap.parse_args()
    base = args.base

    print("=== A. 队伍列表 ===")
    st, b = get(base, "/api/teams", {"limit": 500})
    check("全部队伍可读", st == 200 and isinstance(b, dict), f"HTTP {st}")
    total = b.get("total") if isinstance(b, dict) else None
    items = b.get("items") if isinstance(b, dict) else []
    check("total >= 40", (total or 0) >= 40, f"total={total}")
    check("分页上限 500 生效", len(items) <= 500, f"本页={len(items)}")

    st2, b2 = get(base, "/api/teams", {"limit": 10})
    check("limit=10 分页", st2 == 200 and len(b2.get("items", [])) == 10, f"本页={len(b2.get('items', [])) if isinstance(b2, dict) else '?'}")

    st3, b3 = get(base, "/api/teams", {"limit": 10, "offset": 10})
    first_a = {i["team_key"] for i in (b.get("items") or [])[:10]}
    first_b = {i["team_key"] for i in (b3.get("items") or [])[:10]} if isinstance(b3, dict) else set()
    check("offset 翻页不重叠", st3 == 200 and not (first_a & first_b), f"重叠 {len(first_a & first_b)}")

    # 关键字搜索
    st4, b4 = get(base, "/api/teams", {"limit": 500, "q": "深圳中学"})
    hits = b4.get("items") if isinstance(b4, dict) else []
    check("q 关键字命中", st4 == 200 and len(hits) >= 1, f"命中 {len(hits)} 条")

    st5, b5 = get(base, "/api/teams", {"limit": 500, "q": "不存在的队名XYZ"})
    check("q 无命中返回空", st5 == 200 and len((b5.get("items") or [])) == 0,
          f"命中 {len(b5.get('items') or []) if isinstance(b5, dict) else '?'}")

    # 超限
    st6, b6 = get(base, "/api/teams", {"limit": 501})
    check("limit>500 被拒", st6 == 400, f"HTTP {st6}")

    print("\n=== B. 赛程列表 ===")
    st, m = get(base, "/api/matches", {"limit": 500})
    check("赛程可读", st == 200 and isinstance(m, dict), f"HTTP {st}")
    check("赛程 >= 10 场", (m.get("total") or 0) >= 10, f"total={m.get('total')}")
    rows = m.get("items") or []
    if rows:
        r0 = rows[0]
        check("赛程含四队位", all(k in r0 for k in ("red_1", "red_2", "blue_1", "blue_2")),
              ",".join(k for k in ("red_1", "red_2", "blue_1", "blue_2") if k not in r0) or "齐")
        check("赛程含时间字段", "scheduled_at" in r0)

    print("\n=== C. 答卷读法 ===")
    for mode in ("all_records", "current_profile", "latest_per_submitter"):
        st, r = get(base, "/api/responses", {"mode": mode, "limit": 5})
        ok = st == 200 and isinstance(r, dict)
        check(f"mode={mode} 可用", ok, f"HTTP {st} total={r.get('total') if ok else '-'}")

    st, r = get(base, "/api/responses", {"mode": "bogus", "limit": 5})
    check("非法 mode 被拒", st == 400, f"HTTP {st}")

    print("\n=== D. 答卷筛选 ===")
    st, r = get(base, "/api/responses", {"mode": "all_records", "limit": 5, "team_key": "19725"})
    ok = st == 200
    check("按 team_key 过滤", ok, f"HTTP {st} total={r.get('total') if ok else '-'}")
    if ok:
        keys = {i.get("team_key") for i in (r.get("items") or [])}
        check("过滤结果只含该队", keys <= {"19725"}, f"{keys}")

    st, r = get(base, "/api/responses", {"mode": "all_records", "limit": 5, "form_type": "on_field"})
    ok = st == 200
    check("按 form_type 过滤", ok, f"HTTP {st}")
    if ok:
        types = {i.get("form_type") for i in (r.get("items") or [])}
        check("过滤结果只含 on_field", types <= {"on_field"}, f"{types}")

    print("\n=== E. 战术简报可读性 ===")
    st, t = get(base, "/api/report/tactic")
    check("简报可读", st == 200, f"HTTP {st}")
    if st == 200:
        nm = t.get("next_match") or {}
        rel = nm.get("relation") or {}
        opp = t.get("opponents") or []
        ally = t.get("allies") or []
        check("有下一场", bool(nm), nm.get("match_label") or "无")
        check("relation 覆盖 4 队", len(rel) == 4, f"{len(rel)} 项")
        check("我方恰 1 支", sum(1 for v in rel.values() if v == "self") == 1,
              f"self={sum(1 for v in rel.values() if v == 'self')}")
        check("同盟恰 1 支（2v2）", sum(1 for v in rel.values() if v == "ally") == 1,
              f"ally={sum(1 for v in rel.values() if v == 'ally')}")
        check("对手恰 2 支", len(opp) == 2, f"opponents={len(opp)}")
        check("allies 与 relation 一致", {o['team_key'] for o in ally} == {k for k, v in rel.items() if v == "ally"},
              f"{[o['team_key'] for o in ally]}")
        check("对手不含同盟", not ({o['team_key'] for o in opp} & {k for k, v in rel.items() if v == "ally"}))
        for o in opp + ally:
            c = o.get("capabilities") or {}
            check(f"  {o['team_key']} 有能力字段", "avg_score" in c and "record_count" in c,
                  f"record_count={c.get('record_count')}")

    print("\n=== F. 单队档案 ===")
    st, prof = get(base, "/api/report/team/11781")
    check("单队档案可读", st == 200, f"HTTP {st}")
    st, prof = get(base, "/api/report/team/99999")
    check("格式合法但不存在的队返回 404", st == 404, f"HTTP {st}")
    st, prof = get(base, "/api/report/team/999999")
    check("6 位队号被格式校验拒绝", st == 400, f"HTTP {st}")

    print("\n=== G. 总览报表 ===")
    st, ov = get(base, "/api/report/overview")
    check("总览可读", st == 200, f"HTTP {st}")
    if st == 200 and isinstance(ov, dict):
        print(f"    字段: {list(ov.keys())[:10]}")

    print("\n=== 结论 ===")
    if FAILS:
        for f in FAILS:
            print(f"  ✗ {f}")
        print(f"  共 {len(FAILS)} 项失败")
        return 1
    print("  ✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
