"""备份（docs/04 §8，D-105）：VACUUM INTO + uploads.tar，纯本地、可看懂、可手工救。

一次备份 = ``backups/<YYYYMMDD-HHMMSS>/`` 下的
  - ``scouting.db``（VACUUM INTO，快照一致、无 -wal 依赖）
  - ``uploads.tar``（全部现场照片，原样打包）
  - ``manifest.json``（时间、schema_ver、config_ver、计数、sha256，现场肉眼可核对）

**备份完必须真的打开快照数一遍行数**——D-105 的教训是"生成了文件但不可用"。

公网部署后的三条加固（docs/15 的 A6）：

- **先看剩盘再动手**：备份本身要占 db+uploads 大小的空间，剩盘不足时直接拒绝，
  不要备份到一半把盘写满、连 SQLite 都写不进去。
- **manifest 带 sha256**：拷到 U 盘/网盘后能自证没抄坏。
- **响应只回相对路径**：接口不再告诉任何人服务器磁盘的绝对布局。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tarfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .errors import ApiError
from .images import uploads_total_bytes
from .logging_setup import log_event

# 本地滚动保留：最近 8 份全留（覆盖 8 天连续备份），另外最近 30 天每天的第一份也留
KEEP_LOCAL_BACKUPS = 8
KEEP_DAILY_FIRST_DAYS = 30
# 备份前的剩盘门槛：预计占用（db+uploads）的 2 倍，再加 100MB 余量
FREE_SPACE_FACTOR = 2
FREE_SPACE_MARGIN_BYTES = 100 * 1024 * 1024
HASH_CHUNK_BYTES = 1024 * 1024


def _unique_dir(backups_dir: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backups_dir / stamp
    index = 1
    while target.exists():
        target = backups_dir / f"{stamp}-{index}"
        index += 1
    return target


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_free_space(backups_dir: Path, db_file: Path, uploads_dir: Path) -> int:
    """剩盘不够就拒绝（返回当前剩余字节，写进 manifest）。"""
    estimated = db_file.stat().st_size + uploads_total_bytes(uploads_dir)
    needed = estimated * FREE_SPACE_FACTOR + FREE_SPACE_MARGIN_BYTES
    free = shutil.disk_usage(backups_dir).free
    if free < needed:
        raise ApiError(
            500,
            "BACKUP_NO_SPACE",
            f"磁盘剩余空间不足：还剩 {free // (1024 * 1024)}MB，"
            f"本次备份预计需要约 {needed // (1024 * 1024)}MB。"
            "请先把旧备份拷到 U 盘/网盘再删掉一些，或清理 uploads/ 里的旧图。",
        )
    return free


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
        free_before = _check_free_space(backups_dir, db_file, uploads_dir)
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
            "sha256": {
                "scouting.db": _sha256(snapshot),
                "uploads.tar": _sha256(uploads_tar),
            },
            "disk_free_bytes": free_before,
            "retention": {"keep_newest": keep, "daily_first_days": KEEP_DAILY_FIRST_DAYS},
        }
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        pruned = _prune(backups_dir, keep)
        log_event(
            "backup_ok",
            backup_dir=target.name,
            db_bytes=manifest["db_bytes"],
            uploads_bytes=uploads_bytes,
            response_count=response_count,
            pruned=[p.name for p in pruned],
        )
        # 只回相对位置：不暴露服务器磁盘的绝对路径（接口在公网上）
        rel_dir = f"backups/{target.name}"
        return {
            "backup_dir": rel_dir,
            "db_path": f"{rel_dir}/scouting.db",
            "uploads_tar": f"{rel_dir}/uploads.tar",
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


def _prune(backups_dir: Path, keep: int, daily_days: int = KEEP_DAILY_FIRST_DAYS) -> list[Path]:
    """滚动保留：最近 keep 份 + 最近 daily_days 天每天的第一份。

    目录名是 ``YYYYMMDD-HHMMSS``，天然可按名字排序。删不掉的旧目录不影响本次备份。
    """
    if keep <= 0:
        return []
    candidates = sorted(p for p in backups_dir.iterdir() if p.is_dir() and (p / "scouting.db").exists())
    if not candidates:
        return []

    protected = set(candidates[-keep:])
    cutoff = datetime.now() - timedelta(days=daily_days)
    seen_days: set[str] = set()
    for candidate in candidates:
        day = candidate.name[:8]
        try:
            day_date = datetime.strptime(day, "%Y%m%d")
        except ValueError:
            continue
        if day_date < cutoff or day in seen_days:
            continue
        seen_days.add(day)
        protected.add(candidate)

    pruned: list[Path] = []
    for old in candidates:
        if old in protected:
            continue
        try:
            shutil.rmtree(old)
            pruned.append(old)
        except OSError:  # pragma: no cover - 删不掉不影响本次备份可用
            continue
    return pruned
