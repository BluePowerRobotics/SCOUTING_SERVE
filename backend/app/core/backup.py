"""备份（docs/04 §8，D-105）：VACUUM INTO + uploads.tar，纯本地、可看懂、可手工救。

一次备份 = ``backups/<YYYYMMDD-HHMMSS>/`` 下的
  - ``scouting.db``（VACUUM INTO，快照一致、无 -wal 依赖）
  - ``uploads.tar``（全部现场照片，原样打包）
  - ``manifest.json``（时间、schema_ver、config_ver、计数，现场肉眼可核对）

**备份完必须真的打开快照数一遍行数**——D-105 的教训是"生成了文件但不可用"。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tarfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import ApiError
from .logging_setup import log_event

KEEP_LOCAL_BACKUPS = 7


def _unique_dir(backups_dir: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backups_dir / stamp
    index = 1
    while target.exists():
        target = backups_dir / f"{stamp}-{index}"
        index += 1
    return target


def perform_backup(
    *,
    db_file: Path,
    uploads_dir: Path,
    backups_dir: Path,
    schema_ver: int,
    config_ver: str,
    keep: int = KEEP_LOCAL_BACKUPS,
) -> dict[str, Any]:
    """执行一次备份，返回接口响应体。失败抛 ApiError(500, BACKUP_FAILED)。"""
    try:
        backups_dir.mkdir(parents=True, exist_ok=True)
        target = _unique_dir(backups_dir)
        target.mkdir(parents=True, exist_ok=False)
        snapshot = target / "scouting.db"

        # VACUUM INTO 要求目标文件不存在；这里刚建的空目录保证满足
        source = sqlite3.connect(str(db_file))
        try:
            source.execute(f"VACUUM INTO '{snapshot.as_posix()}'")
        finally:
            source.close()

        uploads_tar = target / "uploads.tar"
        uploads_bytes = _pack_uploads(uploads_dir, uploads_tar)

        response_count, table_counts = _verify_snapshot(snapshot)
        manifest = {
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "schema_ver": schema_ver,
            "config_ver": config_ver,
            "db_bytes": snapshot.stat().st_size,
            "uploads_bytes": uploads_bytes,
            "tables": table_counts,
            "verified": True,
        }
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        pruned = _prune(backups_dir, keep)
        log_event(
            "backup_ok",
            backup_dir=str(target),
            db_bytes=manifest["db_bytes"],
            uploads_bytes=uploads_bytes,
            response_count=response_count,
            pruned=[p.name for p in pruned],
        )
        return {
            "backup_dir": str(target),
            "db_path": str(snapshot),
            "uploads_tar": str(uploads_tar),
            "db_bytes": manifest["db_bytes"],
            "uploads_bytes": uploads_bytes,
            "verified": True,
            "response_count": response_count,
            "pruned_dirs": [p.name for p in pruned],
        }
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - 备份失败必须带原因返回给人看
        log_event("backup_failed", error=f"{exc.__class__.__name__}: {exc}")
        raise ApiError(500, "BACKUP_FAILED", f"备份失败：{exc.__class__.__name__}: {exc}") from exc


def _pack_uploads(uploads_dir: Path, tar_path: Path) -> int:
    """把 uploads/ 整体打包（含空目录情况也生成一个合法 tar）。"""
    with tarfile.open(tar_path, "w") as tar:
        if uploads_dir.exists():
            for item in sorted(uploads_dir.rglob("*")):
                if item.is_file():
                    tar.add(item, arcname=str(Path("uploads") / item.relative_to(uploads_dir)))
    return tar_path.stat().st_size


def _verify_snapshot(snapshot: Path) -> tuple[int, dict[str, int]]:
    conn = sqlite3.connect(str(snapshot))
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        response_count = int(conn.execute("SELECT count(*) FROM raw_response").fetchone()[0])
        tables = [
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
            if not str(row[0]).startswith("sqlite_")
        ]
        counts = {name: int(conn.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]) for name in tables}
        return response_count, counts
    finally:
        conn.close()


def _prune(backups_dir: Path, keep: int) -> list[Path]:
    """只留最近 N 份（D-105：本地滚 7 份，其余靠人工拷 U 盘）。"""
    if keep <= 0:
        return []
    candidates = sorted(p for p in backups_dir.iterdir() if p.is_dir() and (p / "scouting.db").exists())
    pruned: list[Path] = []
    for old in candidates[:-keep]:
        try:
            shutil.rmtree(old)
            pruned.append(old)
        except OSError:  # pragma: no cover - 删不掉不影响本次备份可用
            continue
    return pruned
