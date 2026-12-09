#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""备份脚本（docs/04 §8、docs/05 §8.1/§8.2、D-105）。

比赛日「每小时一次 + 每次 CSV 导入后」的本地备份入口。真正干活的是后端同一份逻辑
（``backend/app/core/backup.py`` 的 ``perform_backup``：VACUUM INTO + uploads.tar +
manifest.json），本脚本只负责「命令行怎么用」与「给人看的中文输出」——**不重写备份逻辑**，
避免两份实现分叉。

用法：
    python scripts\\backup.py              # 手动备份一次（给人看的中文输出）
    python scripts\\backup.py --json       # 机器可读输出（计划任务用）
    python scripts\\backup.py --check      # 只检查「最新备份是不是 1 小时内」，过期 exit 2
    python scripts\\backup.py --check --json

退出码：
    0  成功 / --check 未过期
    1  备份失败（服务从没启动过、磁盘满、VACUUM 失败…），原因打印在输出里
    2  --check 发现最新备份超过 1 小时（或一份备份都没有）

纪律：
    * 运行时目录（data/ uploads/ backups/ logs/）由 ``app/paths.py`` 解析，
      遵守环境变量 ``SCOUTING_DATA_ROOT``——测试时指到临时目录，不会碰正式 data/。
    * 保留份数由后端 ``KEEP_LOCAL_BACKUPS`` 决定（7 份，D-105），本脚本不另立规矩。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# Windows 控制台默认 GBK，中文输出统一按 UTF-8（重定向到文件时也不会乱码）
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import paths as app_paths  # noqa: E402
from app.core.backup import KEEP_LOCAL_BACKUPS, perform_backup  # noqa: E402
from app.core.errors import ApiError  # noqa: E402
from app.db.schema import SCHEMA_VER  # noqa: E402

CHECK_MAX_AGE_SECONDS = 3600  # docs/05 §8.1：比赛日每小时一次；--check 用这个判过期
TASK_NAME = "SCOUTING_SERVE_BACKUP"


# ---------------------------------------------------------------- 小工具


def fmt_bytes(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} GB"


def fmt_age(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:.0f} 秒前"
    if seconds < 7200:
        return f"{seconds / 60:.0f} 分钟前"
    return f"{seconds / 3600:.1f} 小时前"


def backup_dirs(backups_dir: Path) -> list[Path]:
    """所有「有效备份目录」= 含 scouting.db 的目录（后端 _prune 的同一判定）。"""
    if not backups_dir.exists():
        return []
    return [p for p in backups_dir.iterdir() if p.is_dir() and (p / "scouting.db").exists()]


def newest_backup(backups_dir: Path) -> Path | None:
    dirs = backup_dirs(backups_dir)
    if not dirs:
        return None
    return max(dirs, key=lambda p: (p / "scouting.db").stat().st_mtime)


def app_config_ver(db_file: Path) -> str:
    """从库里读 config_ver（接口 /api/admin/backup 也是这么读的）；读不到就空串。"""
    try:
        conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT config_ver FROM app_config WHERE id = 1").fetchone()
            return str(row[0]) if row and row[0] else ""
        finally:
            conn.close()
    except sqlite3.Error:
        return ""


def integrity_check(snapshot: Path) -> str:
    """真的打开快照做 integrity_check（docs/05 §8.3：没打开过的备份不算验证过）。"""
    try:
        conn = sqlite3.connect(str(snapshot))
        try:
            return str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return f"打不开（{exc.__class__.__name__}: {exc}）"


def uploads_file_count(uploads_dir: Path) -> int:
    if not uploads_dir.exists():
        return 0
    return sum(1 for p in uploads_dir.rglob("*") if p.is_file())


def runtime_root_line() -> str:
    env = os.environ.get("SCOUTING_DATA_ROOT")
    root = app_paths.data_root()
    if env:
        return f"{root}（SCOUTING_DATA_ROOT={env}，测试/隔离模式，不碰正式 data/）"
    return f"{root}（正式目录）"


def fail(message: str, as_json: bool, code: int = 1) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": message, "exit_code": code}, ensure_ascii=False, indent=2))
    else:
        print(f"[backup] 失败：{message}")
        print(f"[backup] 退出码 {code}")
    return code


# ---------------------------------------------------------------- 备份


def do_backup(as_json: bool) -> int:
    db_file = app_paths.db_path()
    uploads_dir = app_paths.uploads_dir()
    backups_dir = app_paths.backups_dir()

    if not db_file.exists():
        return fail(
            f"数据库不存在：{db_file}。服务还没有启动过（首次启动会自动建库）；"
            "请先双击 start.bat / 启动一次后端，再回来备份。",
            as_json,
        )

    config_ver = app_config_ver(db_file)
    uploads_before = uploads_file_count(uploads_dir)
    try:
        app_paths.ensure_runtime_dirs()
        result = perform_backup(
            db_file=db_file,
            uploads_dir=uploads_dir,
            backups_dir=backups_dir,
            schema_ver=SCHEMA_VER,
            config_ver=config_ver or "unknown",
            keep=KEEP_LOCAL_BACKUPS,
        )
    except ApiError as exc:
        return fail(exc.message, as_json)
    except OSError as exc:
        return fail(f"磁盘/权限错误：{exc.__class__.__name__}: {exc}", as_json)
    except Exception as exc:  # noqa: BLE001 - 定时任务失败也要留下原因
        return fail(f"{exc.__class__.__name__}: {exc}", as_json)

    snapshot = Path(result["db_path"])
    integrity = integrity_check(snapshot)
    attachment_count = 0
    try:
        conn = sqlite3.connect(str(snapshot))
        try:
            attachment_count = int(conn.execute("SELECT count(*) FROM attachment").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        attachment_count = -1

    ok = bool(result.get("verified")) and integrity == "ok"
    payload: dict[str, Any] = {
        "ok": ok,
        "backup_root": str(backups_dir),
        "backup_dir": result["backup_dir"],
        "db_path": result["db_path"],
        "uploads_tar": result["uploads_tar"],
        "db_bytes": result["db_bytes"],
        "uploads_bytes": result["uploads_bytes"],
        "uploads_files_at_backup": uploads_before,
        "response_count": result["response_count"],
        "attachment_count": attachment_count,
        "integrity_check": integrity,
        "verified": bool(result.get("verified")),
        "keep": KEEP_LOCAL_BACKUPS,
        "pruned_dirs": result.get("pruned_dirs", []),
        "data_root": str(app_paths.data_root()),
        "scouting_data_root_env": os.environ.get("SCOUTING_DATA_ROOT"),
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    print(f"[backup] 运行时根：{runtime_root_line()}")
    print(f"[backup] 目标目录：{result['backup_dir']}")
    print(f"[backup] VACUUM INTO 完成：scouting.db  {fmt_bytes(result['db_bytes'])}")
    print(
        f"[backup] 打包 uploads/ → uploads.tar  {uploads_before} 个文件  "
        f"{fmt_bytes(result['uploads_bytes'])}"
    )
    print(
        f"[backup] 校验：integrity_check={integrity}  raw_response={result['response_count']}  "
        f"attachment={attachment_count}  verified={result.get('verified')}"
    )
    pruned = result.get("pruned_dirs") or []
    if pruned:
        print(f"[backup] 滚动清理：保留 {KEEP_LOCAL_BACKUPS} 份，删除 {len(pruned)} 份（{', '.join(pruned)}）")
    else:
        print(f"[backup] 滚动清理：保留 {KEEP_LOCAL_BACKUPS} 份，删除 0 份")
    if not ok:
        print("[backup] 失败：快照校验未通过（见上面的 integrity_check / verified）")
        return 1
    print("[backup] 完成")
    return 0


# ---------------------------------------------------------------- --check


def do_check(as_json: bool) -> int:
    backups_dir = app_paths.backups_dir()
    latest = newest_backup(backups_dir)
    if latest is None:
        message = f"备份目录里还没有任何有效备份：{backups_dir}（计划任务 {TASK_NAME} 没跑过？）"
        if as_json:
            print(json.dumps({"ok": False, "stale": True, "error": message, "exit_code": 2}, ensure_ascii=False, indent=2))
        else:
            print(f"[check] 失败：{message}")
            print(f"[check] 退出码 2")
        return 2

    snapshot = latest / "scouting.db"
    age = max(0.0, time.time() - snapshot.stat().st_mtime)
    fresh = age <= CHECK_MAX_AGE_SECONDS
    responses = None
    try:
        conn = sqlite3.connect(f"file:{snapshot.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            responses = int(conn.execute("SELECT count(*) FROM raw_response").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        responses = None

    detail = {
        "ok": fresh,
        "stale": not fresh,
        "latest_backup": str(latest),
        "age_seconds": round(age, 1),
        "age_text": fmt_age(age),
        "max_age_seconds": CHECK_MAX_AGE_SECONDS,
        "response_count": responses,
        "total_backups": len(backup_dirs(backups_dir)),
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    if as_json:
        print(json.dumps(detail, ensure_ascii=False, indent=2))
        return 0 if fresh else 2

    if fresh:
        print(
            f"[check] OK：最新备份 {fmt_age(age)}（{latest.name}，raw_response={responses}），"
            f"未超过 {CHECK_MAX_AGE_SECONDS // 60} 分钟"
        )
        return 0
    print(
        f"[check] 过期：上次备份是 {fmt_age(age)}（{latest.name}，raw_response={responses}），"
        f"超过 {CHECK_MAX_AGE_SECONDS // 60} 分钟"
    )
    print(f"[check] 处理：检查计划任务 {TASK_NAME}（schtasks /query /tn {TASK_NAME}），或手动跑一次 python scripts\\backup.py")
    print("[check] 退出码 2")
    return 2


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SCOUTING_SERVE 备份（VACUUM INTO + uploads.tar）")
    parser.add_argument("--json", action="store_true", help="机器可读输出（计划任务用）")
    parser.add_argument("--check", action="store_true", help="只检查最新备份是否在 1 小时内；过期 exit 2")
    args = parser.parse_args(argv)

    if args.check:
        return do_check(args.json)
    return do_backup(args.json)


if __name__ == "__main__":
    sys.exit(main())
