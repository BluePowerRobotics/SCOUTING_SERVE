"""报告编辑器核心逻辑（docs/03 §14 / docs/30 / docs/decisions/08）。

职责（HTTP 层在 ``app/api/editor_reports.py``，这里不碰 Request）：

- **sync**：把某份报告草稿（overview: ``columns``；tactic: ``blocks``/``settings``）
  校验后原子写入 ``reports.json``，只替换 ``reports[report_type]``；顶层 ``_comment``、
  另一份报告与未知顶层键原样保留。校验复用 ``report_config`` 的全套规则，
  失败不落盘、不升版本、不记历史。
- **发布历史**：按报告类型 append-only JSONL（``data/report-history/<report_type>.jsonl``）；
  每次成功变更前若历史里没有「当前旧状态」则补一条 ``snapshot``，随后追加
  ``sync`` / ``restore`` 新版本。每次写盘前另存旧 ``reports.json`` 原始字节到
  ``data/report-history/backups/``。全部落在数据根下（尊重 ``SCOUTING_DATA_ROOT``），
  绝不写 git 跟踪路径。
- **restore**：取历史中最近的、与当前已发布报告定义不同的版本，走与 sync 相同的
  校验/写盘/重载；成功追加一条 ``restore`` 记录。
- **preview**：由 HTTP 层调用报告引擎的 builder，只读计算；本模块只提供草稿校验。

并发：同一进程内 sync / restore 用模块级 ``_WRITE_LOCK`` 串行（最后写入者胜出）；
契约明确不做版本锁、不跨进程加锁。

历史记录一行一条 JSON::

    {"id","saved_at","saved_by","action":"sync|restore|snapshot","report_type",
     "report_ver_before","report_ver_after","report":{...},"item_count":N}

旧版 ``reports.json`` 备份文件名：``reports-<report_type>-<YYYYmmdd-HHMMSS-ffffff>-<ver>.json``。
"""

from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from ..paths import report_history_backups_dir, report_history_path
from .config_store import bump_config_ver
from .errors import ApiError
from .logging_setup import log_event
from .report_config import (
    REPORT_TYPES,
    collect_warnings,
    diff_reports,
    report_item_count,
    same_definition,
    validate_report_definition,
    validate_reports_doc,
)
from .report_defaults import DEFAULT_REPORT_VER, default_reports_doc
from .timeutil import local_iso_now

# 历史记录 action 取值（docs/03 §14.7）
HISTORY_ACTIONS = ("sync", "restore", "snapshot")

DEFAULT_HISTORY_LIMIT = 20
MAX_HISTORY_LIMIT = 100

SNAPSHOT_ACTION = "snapshot"

# 同一进程内 sync / restore 串行；不同进程不保证（契约 §14.7：不做版本锁）
_WRITE_LOCK = threading.Lock()


# ---------------------------------------------------------------------- 通用
def ensure_report_type(report_type: str) -> str:
    """只允许 overview / tactic；其他 → 400 REPORT_TYPE_INVALID。"""
    if report_type not in REPORT_TYPES:
        raise ApiError(400, "REPORT_TYPE_INVALID", "未知报告类型")
    return report_type


def normalize_report(report_type: str, report: dict[str, Any]) -> dict[str, Any]:
    """只取该报告类型允许的字段（overview 只取 columns；tactic 取 blocks/settings）。"""
    if report_type == "overview":
        return {"columns": copy.deepcopy(report.get("columns"))}
    normalized: dict[str, Any] = {"blocks": copy.deepcopy(report.get("blocks"))}
    if "settings" in report:
        normalized["settings"] = copy.deepcopy(report.get("settings"))
    return normalized


def _invalid(errors: list[str], message: str = "报告配置校验失败") -> ApiError:
    return ApiError(400, "REPORT_CONFIG_INVALID", message, extra={"errors": errors})


def validate_draft_report(
    report_type: str,
    body: Any,
    *,
    message: str = "报告配置校验失败",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """从请求体取 ``report``、归一化并完整校验；返回 (归一化报告, 原始 report)。

    校验失败抛 400 ``REPORT_CONFIG_INVALID``（顶层 ``errors`` 为字符串数组）。
    """
    ensure_report_type(report_type)
    if not isinstance(body, dict):
        raise _invalid(["请求体必须是 JSON 对象"], message)
    raw = body.get("report")
    if not isinstance(raw, dict):
        raise _invalid(["report 必填且必须是对象"], message)
    # 先对原始 report 做完整校验（含未知顶层字段），再只取允许的字段归一化
    errors = validate_report_definition(report_type, raw)
    if errors:
        raise _invalid(errors, message)
    normalized = normalize_report(report_type, raw)
    return normalized, raw


def published_report(store: Any, report_type: str) -> dict[str, Any]:
    """当前已发布的报告定义（来自 ``ctx.reports`` 的内存快照，返回深拷贝）。"""
    return store.report(report_type)


def report_warnings(report_type: str, report: dict[str, Any], config_store: Any) -> list[str]:
    """未知来源 key 警告（去重、保序）——未知 key 不算错误。"""
    return collect_warnings(report_type, report, config_store)


# ---------------------------------------------------------------------- 历史读写
def read_history(report_type: str) -> list[dict[str, Any]]:
    """读某报告类型的发布历史（文件顺序：旧 → 新）。坏行跳过并记日志，不让页面崩。"""
    path = report_history_path(report_type)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        log_event(
            "report_history_unreadable",
            report_type=report_type,
            path=str(path),
            error=f"{exc.__class__.__name__}: {exc}",
        )
        return []
    records: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        raw = line.strip()
        if not raw:
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError as exc:
            log_event(
                "report_history_corrupt", report_type=report_type, line=lineno, error=exc.msg
            )
            continue
        if not _valid_history_record(record):
            log_event(
                "report_history_corrupt",
                report_type=report_type,
                line=lineno,
                error="记录形状不合法（需要 id/action/report）",
            )
            continue
        records.append(record)
    return records


def _valid_history_record(record: Any) -> bool:
    if not isinstance(record, dict):
        return False
    if not isinstance(record.get("id"), str) or not record["id"]:
        return False
    if record.get("action") not in HISTORY_ACTIONS:
        return False
    return isinstance(record.get("report"), dict)


def history_file_state(report_type: str) -> tuple[bool, int]:
    """历史文件当前状态 ``(是否存在, 字节数)``，用于失败时回滚追加。"""
    path = report_history_path(report_type)
    try:
        return True, path.stat().st_size
    except FileNotFoundError:
        return False, 0
    except OSError:
        return path.exists(), 0


def append_history_records(report_type: str, records: list[dict[str, Any]]) -> tuple[bool, int]:
    """append-only 追加历史记录；失败时把文件截回追加前的状态再抛出。"""
    if not records:
        return history_file_state(report_type)
    path = report_history_path(report_type)
    existed, size = history_file_state(report_type)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n" for record in records
    )
    try:
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        rollback_history_file(report_type, existed, size)
        raise
    return existed, size


def rollback_history_file(report_type: str, existed: bool, size: int) -> None:
    """把历史文件回滚到追加前（文件原本不存在则删除）；失败只记日志。"""
    path = report_history_path(report_type)
    try:
        if not existed:
            path.unlink(missing_ok=True)
        else:
            with open(path, "r+b") as fh:
                fh.truncate(size)
    except OSError as exc:
        log_event(
            "report_history_rollback_failed",
            report_type=report_type,
            path=str(path),
            error=f"{exc.__class__.__name__}: {exc}",
        )


def pick_previous(
    records: list[dict[str, Any]], current_report: dict[str, Any]
) -> dict[str, Any] | None:
    """历史中最近的、与当前已发布定义不同的版本（新的在前查找）。"""
    for record in reversed(records):
        report = record.get("report")
        if isinstance(report, dict) and not same_definition(report, current_report):
            return record
    return None


# ---------------------------------------------------------------------- 写盘辅助
def _write_backup(report_type: str, old_bytes: bytes, old_ver: str) -> Path:
    """写旧 reports.json 的原始字节备份（先写临时文件再原子改名）。"""
    directory = report_history_backups_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    safe_ver = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (old_ver or "0"))
    target = directory / f"reports-{report_type}-{stamp}-{safe_ver or '0'}.json"
    temp = target.with_name(target.name + ".tmp")
    try:
        with open(temp, "wb") as fh:
            fh.write(old_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, target)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return target


def _atomic_write(path: Path, data: bytes) -> None:
    """原子写：同目录临时文件 + fsync + ``os.replace``，绝不留下半截 reports.json。"""
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _effective_report_ver(store: Any, doc: dict[str, Any]) -> str:
    """当前生效版本：ctx.reports.report_ver 优先；缺省/非法时退回文件里的值。"""
    for candidate in (getattr(store, "report_ver", None), doc.get("report_ver")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return DEFAULT_REPORT_VER


def _history_record(
    action: str,
    report_type: str,
    report: dict[str, Any],
    saved_by: str,
    before: str,
    after: str,
) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "saved_at": local_iso_now(),
        "saved_by": saved_by,
        "action": action,
        "report_type": report_type,
        "report_ver_before": before,
        "report_ver_after": after,
        "report": report,
        "item_count": report_item_count(report_type, report),
    }


# ---------------------------------------------------------------------- sync / restore
def sync_report(
    store: Any,
    config_store: Any,
    report_type: str,
    body: Any,
    saved_by: str,
) -> dict[str, Any]:
    """把草稿报告发布到 reports.json（只替换目标报告）。"""
    ensure_report_type(report_type)
    normalized, _raw = validate_draft_report(
        report_type, body, message="报告配置校验失败，未写入（当前配置保持不变）"
    )
    with _WRITE_LOCK:
        return _apply_change(
            store,
            config_store,
            report_type,
            normalized,
            saved_by,
            action="sync",
        )


def restore_previous_report(
    store: Any,
    config_store: Any,
    report_type: str,
    saved_by: str,
) -> dict[str, Any]:
    """把该报告恢复到历史中最近的、与当前已发布定义不同的版本。"""
    ensure_report_type(report_type)
    with _WRITE_LOCK:
        current = published_report(store, report_type)
        records = read_history(report_type)
        previous = pick_previous(records, current)
        if previous is None:
            raise ApiError(400, "NO_PREVIOUS_VERSION", "没有可恢复的上一版")
        raw_report = previous.get("report")
        if not isinstance(raw_report, dict):
            raise _invalid(
                ["历史记录中的报告配置不合法"], "报告配置校验失败，未写入（当前配置保持不变）"
            )
        errors = validate_report_definition(report_type, raw_report)
        if errors:
            raise _invalid(errors, "报告配置校验失败，未写入（当前配置保持不变）")
        normalized = normalize_report(report_type, raw_report)
        return _apply_change(
            store,
            config_store,
            report_type,
            normalized,
            saved_by,
            action="restore",
            restored_from=previous,
        )


def _apply_change(
    store: Any,
    config_store: Any,
    report_type: str,
    report: dict[str, Any],
    saved_by: str,
    *,
    action: str,
    restored_from: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """sync / restore 的共同实现（调用方已持有 ``_WRITE_LOCK``）。"""
    published = published_report(store, report_type)

    # 与已发布定义完全一致：不写文件、不升版本、不记历史（§14.7）
    if action == "sync" and same_definition(report, published):
        return {
            "ok": True,
            "changed": False,
            "report_type": report_type,
            "report_ver": store.report_ver,
            "item_count": report_item_count(report_type, published),
            "added_ids": [],
            "removed_ids": [],
            "changed_ids": [],
            "warnings": [],
            "synced_at": local_iso_now(),
            "history_id": None,
        }

    reports_file: Path = store.path
    old_bytes: bytes | None = None
    try:
        if reports_file.exists():
            old_bytes = reports_file.read_bytes()
            doc = json.loads(old_bytes.decode("utf-8-sig"))
        else:
            doc = default_reports_doc()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        log_event(
            "report_config_read_failed",
            report_type=report_type,
            action=action,
            error=f"{exc.__class__.__name__}: {exc}",
        )
        raise ApiError(
            500,
            "CONFIG_WRITE_FAILED",
            "reports.json 读取失败，未写入（当前配置保持不变）",
        ) from exc
    if (
        not isinstance(doc, dict)
        or not isinstance(doc.get("reports"), dict)
        or not isinstance(doc["reports"].get(report_type), dict)
    ):
        raise ApiError(
            500,
            "CONFIG_WRITE_FAILED",
            "reports.json 结构异常，未写入（当前配置保持不变）",
        )

    current_ver = _effective_report_ver(store, doc)
    new_ver = bump_config_ver(current_ver)

    # 完整候选 reports.json：只替换目标报告 + report_ver，其余原样保留
    candidate = copy.deepcopy(doc)
    candidate["report_ver"] = new_ver
    candidate["reports"][report_type] = copy.deepcopy(report)
    errors = validate_reports_doc(candidate)
    if errors:
        log_event(
            "report_config_rejected",
            report_type=report_type,
            action=action,
            error_count=len(errors),
        )
        raise _invalid(errors, "报告配置校验失败，未写入（当前配置保持不变）")

    added_ids, removed_ids, changed_ids = diff_reports(report_type, published, report)
    warnings = collect_warnings(report_type, report, config_store)

    records = read_history(report_type)
    to_append: list[dict[str, Any]] = []
    if not any(
        same_definition(record["report"], published)
        for record in records
        if isinstance(record.get("report"), dict)
    ):
        to_append.append(
            _history_record(
                SNAPSHOT_ACTION,
                report_type,
                copy.deepcopy(published),
                saved_by,
                current_ver,
                current_ver,
            )
        )
    new_record = _history_record(
        action, report_type, copy.deepcopy(report), saved_by, current_ver, new_ver
    )
    to_append.append(new_record)

    backup_path: Path | None = None
    history_state: tuple[bool, int] | None = None
    try:
        if old_bytes is not None:
            backup_path = _write_backup(report_type, old_bytes, current_ver)
        history_state = append_history_records(report_type, to_append)
    except OSError as exc:
        log_event(
            "report_backup_history_failed",
            report_type=report_type,
            action=action,
            error=f"{exc.__class__.__name__}: {exc}",
        )
        if backup_path is not None:
            try:
                backup_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise ApiError(
            500,
            "CONFIG_WRITE_FAILED",
            "发布历史/备份写入失败，未写入（当前配置保持不变）",
        ) from exc

    data = (json.dumps(candidate, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    wrote = False
    try:
        _atomic_write(reports_file, data)
        wrote = True
        store.reload()
    except Exception as exc:  # noqa: BLE001 - 写盘/重载任何一步失败都要尽量回滚
        log_event(
            "report_config_write_failed",
            report_type=report_type,
            action=action,
            error=f"{exc.__class__.__name__}: {exc}",
        )
        if wrote:
            if old_bytes is not None:
                try:
                    _atomic_write(reports_file, old_bytes)
                except OSError as restore_exc:
                    log_event(
                        "report_config_rollback_failed",
                        report_type=report_type,
                        error=f"{restore_exc.__class__.__name__}: {restore_exc}",
                    )
            else:
                try:
                    reports_file.unlink(missing_ok=True)
                except OSError as restore_exc:
                    log_event(
                        "report_config_rollback_failed",
                        report_type=report_type,
                        error=f"{restore_exc.__class__.__name__}: {restore_exc}",
                    )
        try:
            store.reload()
        except Exception as reload_exc:  # noqa: BLE001 - 内存回到磁盘旧配置
            log_event(
                "report_config_rollback_reload_failed",
                report_type=report_type,
                error=f"{reload_exc.__class__.__name__}: {reload_exc}",
            )
        if history_state is not None:
            rollback_history_file(report_type, *history_state)
        if backup_path is not None:
            try:
                backup_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise ApiError(
            500,
            "CONFIG_WRITE_FAILED",
            "报告配置写入/重载失败，已尝试回滚（当前配置保持不变）",
        ) from exc

    log_event(
        "report_config_published",
        report_type=report_type,
        action=action,
        report_ver=new_ver,
        item_count=new_record["item_count"],
        added_ids=added_ids,
        removed_ids=removed_ids,
        changed_ids=changed_ids,
        history_id=new_record["id"],
        saved_by=saved_by,
        backup=backup_path.name if backup_path is not None else None,
    )

    result: dict[str, Any] = {
        "ok": True,
        "changed": True,
        "report_type": report_type,
        "report_ver": new_ver,
        "item_count": new_record["item_count"],
        "added_ids": added_ids,
        "removed_ids": removed_ids,
        "changed_ids": changed_ids,
        "warnings": warnings,
        "synced_at": new_record["saved_at"],
        "history_id": new_record["id"],
    }
    if restored_from is not None:
        result["restored_from"] = {
            "id": restored_from.get("id"),
            "saved_at": restored_from.get("saved_at"),
            "report_ver_after": restored_from.get("report_ver_after"),
        }
    return result


# ---------------------------------------------------------------------- 读接口
def history_payload(store: Any, report_type: str, limit: int) -> dict[str, Any]:
    """§14.8：该报告发布历史（新的在前，不含 report 正文）+ previous_available。"""
    ensure_report_type(report_type)
    if isinstance(limit, bool) or not isinstance(limit, int) or not (
        1 <= limit <= MAX_HISTORY_LIMIT
    ):
        raise ApiError(400, "VALIDATION_ERROR", "limit 必须是 1–100 的整数", "limit")
    records = read_history(report_type)
    current = published_report(store, report_type)
    items: list[dict[str, Any]] = []
    for record in list(reversed(records))[:limit]:
        report = record["report"]
        item_count = record.get("item_count")
        if isinstance(item_count, bool) or not isinstance(item_count, int):
            item_count = report_item_count(report_type, report)
        items.append(
            {
                "id": record["id"],
                "saved_at": record.get("saved_at", ""),
                "saved_by": record.get("saved_by", ""),
                "action": record.get("action"),
                "report_ver_before": record.get("report_ver_before", ""),
                "report_ver_after": record.get("report_ver_after", ""),
                "item_count": item_count,
            }
        )
    return {
        "report_type": report_type,
        "current_report_ver": store.report_ver,
        "previous_available": pick_previous(records, current) is not None,
        "items": items,
    }
