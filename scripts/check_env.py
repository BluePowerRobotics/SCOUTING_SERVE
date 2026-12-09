"""环境能力自检 —— 比赛前与每次部署都跑一次。

用途（对应决策 I-05）：确认这台机器上的 Python / SQLite 真的支持本项目依赖的特性。
不支持就**拒绝启动服务**，而不是等到比赛现场写库时才发现 json_valid 不存在。

用法：
    python scripts/check_env.py           # 打印报告，退出码 0=通过 1=不通过
    python scripts/check_env.py --json    # 机器可读输出
"""

import json
import sqlite3
import sys

MIN_PY = (3, 11)
MIN_SQLITE = (3, 38)   # JSON1 默认内置；VACUUM INTO 需 3.27+，3.38 是稳妥下限

CHECKS = []


def check(name, ok, detail=""):
    CHECKS.append({"name": name, "ok": bool(ok), "detail": str(detail)})
    return ok


def main():
    # ---- Python ----
    py = sys.version_info[:3]
    check(
        "python>=%d.%d" % MIN_PY,
        py[:2] >= MIN_PY,
        "实测 %d.%d.%d" % py,
    )

    # ---- SQLite 版本 ----
    conn = sqlite3.connect(":memory:")
    ver = sqlite3.sqlite_version_info
    check(
        "sqlite>=%d.%d" % MIN_SQLITE,
        ver[:2] >= MIN_SQLITE,
        "实测 %d.%d.%d" % ver,
    )

    def probe(sql):
        try:
            return True, conn.execute(sql).fetchone()[0]
        except Exception as exc:  # noqa: BLE001 - 自检要吞掉一切异常并记录
            return False, "%s: %s" % (type(exc).__name__, exc)

    # ---- JSON1：所有 payload 查询的基础 ----
    ok, val = probe("select json_valid('{}')")
    check("json1/json_valid", ok and val == 1, val)

    ok, val = probe("""select json_extract('{"a":3}', '$.a')""")
    check("json1/json_extract", ok and val == 3, val)

    ok, val = probe("select count(*) from json_each('[1,2,3]')")
    check("json1/json_each", ok and val == 3, val)

    # ---- WAL：并发提交的前提（D-001）----
    # 注意：:memory: 库上 journal_mode 恒为 memory，无法验证；用临时文件库
    import tempfile, os

    tmpdir = tempfile.mkdtemp(prefix="scout_check_")
    tmpdb = os.path.join(tmpdir, "probe.db")
    try:
        fconn = sqlite3.connect(tmpdb)
        mode = fconn.execute("pragma journal_mode=wal").fetchone()[0]
        check("WAL 模式可用", str(mode).lower() == "wal", mode)

        ok, val = probe("select 1")  # 占位，真正的 VACUUM INTO 见下
        # ---- VACUUM INTO：备份方案的基础（D-016）----
        snap = os.path.join(tmpdir, "snap.db")
        try:
            fconn.execute("vacuum into ?", (snap,))
            exists = os.path.exists(snap)
            check("VACUUM INTO 可用", exists, "快照 %d 字节" % (os.path.getsize(snap) if exists else 0))
        except Exception as exc:  # noqa: BLE001
            check("VACUUM INTO 可用", False, "%s: %s" % (type(exc).__name__, exc))
        fconn.close()
    finally:
        import shutil

        shutil.rmtree(tmpdir, ignore_errors=True)

    # ---- 时间格式：I-01 的实测证据 ----
    ok, utc_raw = probe("select datetime('now')")
    check(
        "datetime('now') 返回 UTC 且不带时区后缀",
        ok and "T" not in str(utc_raw) and "+" not in str(utc_raw),
        "%r  ← 若直接入库会与 API 的 +08:00 相差 8 小时（见 I-01）" % (utc_raw,),
    )
    ok, utc_iso = probe("select strftime('%Y-%m-%dT%H:%M:%SZ','now')")
    check("可生成带 Z 的 ISO8601（I-01 方案 A）", ok, utc_iso)

    # ---- 汇总 ----
    failed = [c for c in CHECKS if not c["ok"]]
    if "--json" in sys.argv:
        print(json.dumps({"ok": not failed, "checks": CHECKS,
                          "python": "%d.%d.%d" % py,
                          "sqlite": sqlite3.sqlite_version}, ensure_ascii=False, indent=2))
    else:
        print("=" * 62)
        print("SCOUTING_SERVE 环境能力自检")
        print("=" * 62)
        for c in CHECKS:
            print("  %s  %-42s %s" % ("PASS" if c["ok"] else "FAIL", c["name"], c["detail"]))
        print("-" * 62)
        if failed:
            print("结论：不通过（%d 项失败）。服务不应启动。" % len(failed))
            print("处理：升级 Python 到 3.12，或换一个自带较新 SQLite 的发行包。")
        else:
            print("结论：全部通过。")
        print("=" * 62)

    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
