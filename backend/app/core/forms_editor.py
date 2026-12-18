"""在线表单编辑器核心逻辑（docs/03 §13 / docs/29 / docs/decisions/07）。

职责（HTTP 层在 ``app/api/editor.py``，这里不碰 Request）：

- **sync**：把某张表草稿 ``fields`` 校验后原子写入 ``forms.json``，只替换目标表的
  ``fields``；顶层 ``_comment``、另一张表、目标表 form 级元数据、字段里的 ``help``
  与未知旧属性全部原样保留。校验复用 ``ConfigStore`` 的全套规则（``validate_forms_doc``），
  失败不落盘、不升版本、不记历史。
- **发布历史**：按表 append-only JSONL（``data/forms-history/<form_type>.jsonl``）；
  每次成功变更前若历史里没有「当前旧状态」则补一条 ``snapshot``，随后追加
  ``sync`` / ``restore`` 新版本。每次写盘前另存旧 ``forms.json`` 原始字节到
  ``data/forms-history/backups/``。全部落在数据根下（尊重 ``SCOUTING_DATA_ROOT``），
  绝不写 git 跟踪路径。
- **restore**：取历史中最近的、与当前已发布 ``fields`` 不同的版本，走与 sync 相同的
  校验/写盘/重载/DB 更新；成功追加一条 ``restore`` 记录。
- **dry-run**：用已发布 form 级元数据 + 草稿 ``fields`` 拼装候选配置跑完整校验，
  再用 ``core/validation.py`` 的 ``validate_payload`` / ``validate_field_notes``
  校验 payload / field_notes；只读 DB（``SELECT 1`` + ``raw_response`` 表存在），
  不写任何业务数据。

并发：同一进程内 sync / restore 用模块级 ``_WRITE_LOCK`` 串行（最后写入者胜出）；
契约明确不做版本锁、不跨进程加锁。

数据结构（历史记录一行一条 JSON）::

    {"id","saved_at","saved_by","action":"sync|restore|snapshot",
     "config_ver_before","config_ver_after","fields":[...],"field_count":N}

旧版 ``forms.json`` 备份文件名：``forms-<form_type>-<YYYYmmdd-HHMMSS-ffffff>-<ver>.json``。
"""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from ..db.schema import SCHEMA_VER
from ..paths import forms_history_backups_dir, forms_history_path
from .config_store import ConfigStore, bump_config_ver, validate_forms_doc
from .errors import ApiError
from .logging_setup import log_event
from .timeutil import local_iso_now
from .validation import validate_field_notes, validate_payload

# 编辑器只处理这两张表（direct 已下线，D-124）
EDITOR_FORM_TYPES = ("on_field", "off_field")

# 历史记录 action 取值（docs/03 §13.4）
HISTORY_ACTIONS = ("sync", "restore", "snapshot")

DEFAULT_HISTORY_LIMIT = 20
MAX_HISTORY_LIMIT = 100

SNAPSHOT_ACTION = "snapshot"

# 同一进程内 sync / restore 串行；不同进程不保证（契约 §13.4：不做版本锁）
_WRITE_LOCK = threading.Lock()


# ---------------------------------------------------------------------- 通用
def ensure_editor_form_type(form_type: str) -> str:
    """只允许 on_field / off_field；其他（含 direct）→ 400 FORM_TYPE_INVALID。"""
    if form_type not in EDITOR_FORM_TYPES:
        raise ApiError(400, "FORM_TYPE_INVALID", "未知表单类型")
    return form_type


def require_fields_array(fields: Any) -> list[Any]:
    """请求体的 ``fields`` 必须是数组（每项 FieldDef 由 ConfigStore 校验）。"""
    if not isinstance(fields, list):
        raise ApiError(400, "VALIDATION_ERROR", "fields 必填且必须是字段定义数组", "fields")
    return fields


def published_fields(store: ConfigStore, form_type: str) -> list[dict[str, Any]]:
    """当前已发布该表的 fields（来自 ``ctx.config`` 的内存快照）。"""
    form = store.form(form_type)
    if not isinstance(form, dict) or not isinstance(form.get("fields"), list):
        raise ApiError(400, "FORM_TYPE_INVALID", "未知表单类型")
    return form["fields"]


def canonical_fields(fields: Any) -> str:
    """规范化 JSON 串：忽略对象 key 顺序，但区分 1/1.0、true/1 等类型差异。"""
    return json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fields_equal(left: Any, right: Any) -> bool:
    """fields 是否「完全一致」（对象 key 顺序不计；数组顺序与值类型计入）。"""
    return canonical_fields(left) == canonical_fields(right)


# ---------------------------------------------------------------------- 只读 DB
def _open_readonly(db_file: Path) -> sqlite3.Connection:
    """只读打开 SQLite，绝不建库/写库。

    数据目录平时没有 ``-wal/-shm`` 旁路文件（最后一个读写连接关闭时会 checkpoint
    并清掉），所以 WAL 不存在时用 ``immutable=1`` 只读主库，避免只读连接凭空留下
    ``-wal/-shm``；WAL 已存在（有并发写入）时用普通 ``mode=ro`` 正常读 WAL。
    """
    path = Path(db_file)
    uri = path.resolve().as_uri()
    wal = path.with_name(path.name + "-wal")
    journal = path.with_name(path.name + "-journal")
    if wal.exists() or journal.exists():
        return sqlite3.connect(uri + "?mode=ro", uri=True, timeout=5)
    return sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True)


def db_ready(db_file: Path) -> bool:
    """只读连通性探测：``SELECT 1`` + ``raw_response`` 表存在；任何失败返回 False。"""
    try:
        with closing(_open_readonly(db_file)) as conn:
            conn.execute("SELECT 1").fetchone()
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'raw_response'"
            ).fetchone()
            return row is not None
    except (sqlite3.Error, OSError, ValueError) as exc:
        log_event(
            "editor_db_probe_failed",
            db=str(db_file),
            error=f"{exc.__class__.__name__}: {exc}",
        )
        return False


def raw_response_keys(form_type: str, db_file: Path) -> set[str]:
    """该表 ``raw_response.payload``（全量含作废旧行）出现过的顶层 key。

    读库失败只记日志并返回空集：编辑页的 historical_keys 允许退化，不能阻断编辑。
    """
    keys: set[str] = set()
    try:
        with closing(_open_readonly(db_file)) as conn:
            rows = conn.execute(
                "SELECT payload FROM raw_response WHERE form_type = ?", (form_type,)
            ).fetchall()
    except (sqlite3.Error, OSError, ValueError) as exc:
        log_event(
            "editor_raw_keys_failed",
            form_type=form_type,
            error=f"{exc.__class__.__name__}: {exc}",
        )
        return keys
    for row in rows:
        raw = row[0] if not isinstance(row, sqlite3.Row) else row["payload"]
        try:
            payload = json.loads(raw) if raw else {}
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            keys.update(str(key) for key in payload.keys())
    return keys


# ---------------------------------------------------------------------- 历史读写
def read_history(form_type: str) -> list[dict[str, Any]]:
    """读某张表的发布历史（文件顺序：旧 → 新）。坏行跳过并记日志，不让页面崩。"""
    path = forms_history_path(form_type)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        log_event(
            "editor_history_unreadable",
            form_type=form_type,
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
            log_event("editor_history_corrupt", form_type=form_type, line=lineno, error=exc.msg)
            continue
        if not _valid_history_record(record):
            log_event(
                "editor_history_corrupt",
                form_type=form_type,
                line=lineno,
                error="记录形状不合法（需要 id/action/fields）",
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
    return isinstance(record.get("fields"), list)


def history_keys(records: list[dict[str, Any]]) -> set[str]:
    """历史版本 fields 里出现过的全部 key（含 snapshot）。"""
    keys: set[str] = set()
    for record in records:
        fields = record.get("fields")
        if not isinstance(fields, list):
            continue
        for field in fields:
            if isinstance(field, dict) and isinstance(field.get("key"), str):
                keys.add(field["key"])
    return keys


def history_file_state(form_type: str) -> tuple[bool, int]:
    """历史文件当前状态 ``(是否存在, 字节数)``，用于失败时回滚追加。"""
    path = forms_history_path(form_type)
    try:
        return True, path.stat().st_size
    except FileNotFoundError:
        return False, 0
    except OSError:
        return path.exists(), 0


def append_history_records(form_type: str, records: list[dict[str, Any]]) -> tuple[bool, int]:
    """append-only 追加历史记录；失败时把文件截回追加前的状态再抛出。

    返回 ``(追加前是否存在, 追加前字节数)`` 供调用方在后续步骤失败时回滚。
    """
    if not records:
        return history_file_state(form_type)
    path = forms_history_path(form_type)
    existed, size = history_file_state(form_type)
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
        rollback_history_file(form_type, existed, size)
        raise
    return existed, size


def rollback_history_file(form_type: str, existed: bool, size: int) -> None:
    """把历史文件回滚到追加前（文件原本不存在则删除）；失败只记日志。"""
    path = forms_history_path(form_type)
    try:
        if not existed:
            path.unlink(missing_ok=True)
        else:
            with open(path, "r+b") as fh:
                fh.truncate(size)
    except OSError as exc:
        log_event(
            "editor_history_rollback_failed",
            form_type=form_type,
            path=str(path),
            error=f"{exc.__class__.__name__}: {exc}",
        )


def pick_previous(records: list[dict[str, Any]], current_fields: list[Any]) -> dict[str, Any] | None:
    """历史中最近的、与当前已发布 fields 不同的版本（新的在前查找）。"""
    for record in reversed(records):
        fields = record.get("fields")
        if isinstance(fields, list) and not fields_equal(fields, current_fields):
            return record
    return None


# ---------------------------------------------------------------------- 写盘辅助
def _write_backup(form_type: str, old_bytes: bytes, old_ver: str) -> Path:
    """写旧 forms.json 的原始字节备份（先写临时文件再原子改名）。"""
    directory = forms_history_backups_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    safe_ver = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (old_ver or "0"))
    target = directory / f"forms-{form_type}-{stamp}-{safe_ver or '0'}.json"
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
    """原子写：同目录临时文件 + fsync + ``os.replace``，绝不留下半截 forms.json。"""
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


def _effective_config_ver(store: ConfigStore, doc: dict[str, Any]) -> str:
    """当前生效版本：ctx.config.config_ver 优先；缺省/非法时退回 forms.json 里的值。"""
    for candidate in (store.config_ver, doc.get("config_ver")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return ""


def _history_record(
    action: str,
    fields: list[Any],
    saved_by: str,
    before: str,
    after: str,
) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "saved_at": local_iso_now(),
        "saved_by": saved_by,
        "action": action,
        "config_ver_before": before,
        "config_ver_after": after,
        "fields": fields,
        "field_count": len(fields),
    }


def _field_map(fields: list[Any]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for field in fields:
        if isinstance(field, dict) and isinstance(field.get("key"), str):
            mapping[field["key"]] = field
    return mapping


def _field_changes(
    old_fields: list[Any],
    new_fields: list[Any],
    seen_keys: set[str],
) -> tuple[list[str], list[str], list[str]]:
    """计算 added_keys / removed_keys / warnings（docs/03 §13.4、docs/29 §5.4）。"""
    old_map = _field_map(old_fields)
    new_map = _field_map(new_fields)

    added_keys = [key for key in new_map if key not in old_map]
    removed_keys = [key for key in old_map if key not in new_map]

    warnings: list[str] = []
    for key in added_keys:
        if key in seen_keys:
            warnings.append(
                f"复用历史 key：{key}（历史数据可继续读取，简报/总报告数据源暂未调整）"
            )
        else:
            warnings.append(
                f"新增 key：{key}（暂无历史数据，简报/总报告数据源暂未调整）"
            )
    for key in removed_keys:
        warnings.append(
            f"停用 key：{key}（历史数据保留在库中，新表单不再显示，简报/总报告数据源暂未调整）"
        )
    for key, old_field in old_map.items():
        new_field = new_map.get(key)
        if new_field is None:
            continue
        old_type = old_field.get("type")
        new_type = new_field.get("type")
        if old_type != new_type:
            warnings.append(
                f"字段 {key} 类型由 {old_type} 改为 {new_type}（历史数据保留，旧值可能无法按新类型解释）"
            )
    return added_keys, removed_keys, warnings


# ---------------------------------------------------------------------- sync / restore
def sync_form_fields(
    store: ConfigStore,
    conn: sqlite3.Connection,
    db_file: Path,
    form_type: str,
    fields: Any,
    saved_by: str,
) -> dict[str, Any]:
    """把草稿 fields 发布到 forms.json（只替换该表 fields）。"""
    ensure_editor_form_type(form_type)
    require_fields_array(fields)
    with _WRITE_LOCK:
        return _apply_change(
            store, conn, db_file, form_type, fields, saved_by, action="sync"
        )


def restore_previous_fields(
    store: ConfigStore,
    conn: sqlite3.Connection,
    db_file: Path,
    form_type: str,
    saved_by: str,
) -> dict[str, Any]:
    """把该表恢复到历史中最近的、与当前已发布 fields 不同的版本。"""
    ensure_editor_form_type(form_type)
    with _WRITE_LOCK:
        current_fields = published_fields(store, form_type)
        records = read_history(form_type)
        previous = pick_previous(records, current_fields)
        if previous is None:
            raise ApiError(400, "NO_PREVIOUS_VERSION", "没有可恢复的上一版")
        return _apply_change(
            store,
            conn,
            db_file,
            form_type,
            copy.deepcopy(previous["fields"]),
            saved_by,
            action="restore",
            restored_from=previous,
        )


def _apply_change(
    store: ConfigStore,
    conn: sqlite3.Connection,
    db_file: Path,
    form_type: str,
    fields: list[Any],
    saved_by: str,
    *,
    action: str,
    restored_from: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """sync / restore 的共同实现（调用方已持有 ``_WRITE_LOCK``）。"""
    published = published_fields(store, form_type)

    # 与已发布 fields 完全一致：不写文件、不升版本、不记历史（§13.4）
    if action == "sync" and fields_equal(fields, published):
        return {
            "ok": True,
            "changed": False,
            "form_type": form_type,
            "config_ver": store.config_ver,
            "fields_count": len(published),
            "added_keys": [],
            "removed_keys": [],
            "warnings": [],
            "synced_at": local_iso_now(),
            "history_id": None,
        }

    forms_file = store.directory / "forms.json"
    try:
        old_bytes = forms_file.read_bytes()
        doc = json.loads(old_bytes.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        log_event(
            "editor_forms_read_failed",
            form_type=form_type,
            action=action,
            error=f"{exc.__class__.__name__}: {exc}",
        )
        raise ApiError(
            500,
            "CONFIG_WRITE_FAILED",
            "forms.json 读取失败，未写入（当前配置保持不变）",
        ) from exc
    if (
        not isinstance(doc, dict)
        or not isinstance(doc.get("forms"), dict)
        or not isinstance(doc["forms"].get(form_type), dict)
    ):
        raise ApiError(
            500,
            "CONFIG_WRITE_FAILED",
            "forms.json 结构异常，未写入（当前配置保持不变）",
        )

    current_ver = _effective_config_ver(store, doc)
    new_ver = bump_config_ver(current_ver)

    # 完整候选 forms.json：只动目标表 fields + config_ver，其余原样保留
    candidate = copy.deepcopy(doc)
    candidate["config_ver"] = new_ver
    candidate["forms"][form_type]["fields"] = copy.deepcopy(fields)
    errors = validate_forms_doc(candidate)
    if errors:
        log_event(
            "editor_config_rejected",
            form_type=form_type,
            action=action,
            error_count=len(errors),
        )
        raise ApiError(
            400,
            "CONFIG_INVALID",
            "表单校验失败，未写入（当前配置保持不变）",
            extra={"errors": errors},
        )

    records = read_history(form_type)
    seen_keys = history_keys(records) | raw_response_keys(form_type, db_file)
    added_keys, removed_keys, warnings = _field_changes(
        published, candidate["forms"][form_type]["fields"], seen_keys
    )

    # 历史：若历史里还没有当前旧状态，先补 snapshot；随后追加本次新版本
    to_append: list[dict[str, Any]] = []
    if not any(fields_equal(record["fields"], published) for record in records):
        to_append.append(
            _history_record(
                SNAPSHOT_ACTION, copy.deepcopy(published), saved_by, current_ver, current_ver
            )
        )
    new_record = _history_record(
        action, copy.deepcopy(fields), saved_by, current_ver, new_ver
    )
    to_append.append(new_record)

    backup_path: Path | None = None
    history_state: tuple[bool, int] | None = None
    try:
        backup_path = _write_backup(form_type, old_bytes, current_ver)
        history_state = append_history_records(form_type, to_append)
    except OSError as exc:
        log_event(
            "editor_backup_history_failed",
            form_type=form_type,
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
        _atomic_write(forms_file, data)
        wrote = True
        store.reload()
        conn.execute(
            "UPDATE app_config SET config_ver = ?, schema_ver = ? WHERE id = 1",
            (new_ver, SCHEMA_VER),
        )
        # 应用连接是 autocommit（isolation_level=None），这里是 no-op；
        # 对默认隔离级别的调用方也能确保版本号落盘。
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - 写盘/重载/DB 任何一步失败都要尽量回滚
        log_event(
            "editor_write_failed",
            form_type=form_type,
            action=action,
            error=f"{exc.__class__.__name__}: {exc}",
        )
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        if wrote:
            try:
                _atomic_write(forms_file, old_bytes)
            except OSError as restore_exc:
                log_event(
                    "editor_forms_rollback_failed",
                    form_type=form_type,
                    error=f"{restore_exc.__class__.__name__}: {restore_exc}",
                )
        try:
            store.reload()
        except Exception as reload_exc:  # noqa: BLE001 - 内存回到磁盘旧配置
            log_event(
                "editor_config_rollback_reload_failed",
                form_type=form_type,
                error=f"{reload_exc.__class__.__name__}: {reload_exc}",
            )
        if history_state is not None:
            rollback_history_file(form_type, *history_state)
        if backup_path is not None:
            try:
                backup_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise ApiError(
            500,
            "CONFIG_WRITE_FAILED",
            "表单配置写入/重载失败，已尝试回滚（当前配置保持不变）",
        ) from exc

    log_event(
        "editor_form_published",
        form_type=form_type,
        action=action,
        config_ver=new_ver,
        fields_count=len(fields),
        added_keys=added_keys,
        removed_keys=removed_keys,
        history_id=new_record["id"],
        saved_by=saved_by,
        backup=backup_path.name if backup_path is not None else None,
    )

    result: dict[str, Any] = {
        "ok": True,
        "changed": True,
        "form_type": form_type,
        "config_ver": new_ver,
        "fields_count": len(fields),
        "added_keys": added_keys,
        "removed_keys": removed_keys,
        "warnings": warnings,
        "synced_at": new_record["saved_at"],
        "history_id": new_record["id"],
    }
    if restored_from is not None:
        result["restored_from"] = {
            "id": restored_from.get("id"),
            "saved_at": restored_from.get("saved_at"),
            "config_ver_after": restored_from.get("config_ver_after"),
        }
    return result


# ---------------------------------------------------------------------- 读接口
def field_keys_payload(store: ConfigStore, form_type: str, db_file: Path) -> dict[str, Any]:
    """§13.3：当前 key（出现顺序去重）+ 历史 key（含 raw_response 顶层 key，排序去重）。"""
    ensure_editor_form_type(form_type)
    current_fields = published_fields(store, form_type)
    current_keys = list(
        dict.fromkeys(
            field["key"]
            for field in current_fields
            if isinstance(field, dict) and isinstance(field.get("key"), str)
        )
    )
    historical = set(current_keys)
    historical |= history_keys(read_history(form_type))
    # DB 读取失败不阻断编辑：raw_response_keys 内部记日志并返回空集
    historical |= raw_response_keys(form_type, db_file)
    return {
        "form_type": form_type,
        "current_keys": current_keys,
        "historical_keys": sorted(historical),
    }


def history_payload(store: ConfigStore, form_type: str, limit: int) -> dict[str, Any]:
    """§13.5：该表发布历史（新的在前，不含 fields 正文）+ previous_available。"""
    ensure_editor_form_type(form_type)
    if isinstance(limit, bool) or not isinstance(limit, int) or not (
        1 <= limit <= MAX_HISTORY_LIMIT
    ):
        raise ApiError(400, "VALIDATION_ERROR", "limit 必须是 1–100 的整数", "limit")
    records = read_history(form_type)
    current_fields = published_fields(store, form_type)
    items: list[dict[str, Any]] = []
    for record in list(reversed(records))[:limit]:
        fields = record["fields"]
        field_count = record.get("field_count")
        if isinstance(field_count, bool) or not isinstance(field_count, int):
            field_count = len(fields)
        items.append(
            {
                "id": record["id"],
                "saved_at": record.get("saved_at", ""),
                "saved_by": record.get("saved_by", ""),
                "action": record.get("action"),
                "config_ver_before": record.get("config_ver_before", ""),
                "config_ver_after": record.get("config_ver_after", ""),
                "field_count": field_count,
            }
        )
    return {
        "form_type": form_type,
        "current_config_ver": store.config_ver,
        "previous_available": pick_previous(records, current_fields) is not None,
        "items": items,
    }


# ---------------------------------------------------------------------- dry-run
class _DraftFieldsStore:
    """给 ``validate_payload`` / ``validate_field_notes`` 用的草稿字段视图。

    两个校验器只依赖 ``store.fields(form_type)``，所以草稿 fields 不需要伪装成
    完整 ConfigStore；校验规则完全复用 ``core/validation.py``，不另写一套。
    """

    def __init__(self, form_type: str, fields: list[dict[str, Any]]) -> None:
        self._form_type = form_type
        self._fields = {
            field["key"]: field
            for field in fields
            if isinstance(field, dict) and isinstance(field.get("key"), str)
        }

    def fields(self, form_type: str) -> dict[str, dict[str, Any]]:
        return self._fields if form_type == self._form_type else {}


def _error_entry(exc: ApiError) -> dict[str, Any]:
    entry: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.field is not None:
        entry["field"] = exc.field
    return entry


def dry_run_fields(
    store: ConfigStore,
    form_type: str,
    fields: Any,
    payload: Any,
    field_notes: Any,
    db_file: Path,
) -> dict[str, Any]:
    """§13.7：预览测试提交——校验草稿字段 + payload/field_notes，只读探测 DB。"""
    ensure_editor_form_type(form_type)
    if not isinstance(fields, list):
        raise ApiError(400, "VALIDATION_ERROR", "fields 必填且必须是字段定义数组", "fields")
    if not isinstance(payload, dict):
        raise ApiError(400, "VALIDATION_ERROR", "payload 必填且必须是 JSON 对象", "payload")
    if field_notes is not None and not isinstance(field_notes, dict):
        raise ApiError(400, "VALIDATION_ERROR", "field_notes 必须是 JSON 对象", "field_notes")

    form = store.form(form_type)
    if not isinstance(form, dict):
        raise ApiError(400, "FORM_TYPE_INVALID", "未知表单类型")

    # 已发布 form 级元数据 + 草稿 fields：跑完整 ConfigStore 校验
    candidate = {
        "config_ver": store.config_ver or "0.0.0",
        "forms": copy.deepcopy(store.forms),
    }
    target = candidate["forms"].get(form_type)
    if not isinstance(target, dict):  # pragma: no cover - 上面的 form 检查已保证
        raise ApiError(400, "FORM_TYPE_INVALID", "未知表单类型")
    target["fields"] = copy.deepcopy(fields)
    config_errors = validate_forms_doc(candidate)
    if config_errors:
        raise ApiError(400, "CONFIG_INVALID", "表单校验失败", extra={"errors": config_errors})

    # 数据库只做只读连通性检测；不写任何业务数据
    if not db_ready(db_file):
        raise ApiError(503, "DB_UNAVAILABLE", "数据库连接失败")

    draft_fields = target["fields"]
    draft_map = _field_map(draft_fields)
    draft_store = _DraftFieldsStore(form_type, draft_fields)

    known_keys: list[str] = []
    unknown_keys: list[str] = []
    for key in payload.keys():
        if key in draft_map:
            known_keys.append(key)
        else:
            unknown_keys.append(key)

    errors: list[dict[str, Any]] = []
    for key in unknown_keys:
        errors.append(
            {
                "field": key,
                "code": "PAYLOAD_UNKNOWN_FIELD",
                "message": f"payload 含有未定义字段：{key}",
            }
        )

    flags: list[str] = []
    # 逐 key 调用现有校验器：既复用全部规则，也能一次收集多个字段的错误与 flags
    for key in known_keys:
        try:
            _clean, key_flags = validate_payload(draft_store, form_type, {key: payload[key]})
        except ApiError as exc:
            errors.append(_error_entry(exc))
            continue
        flags.extend(key_flags)

    unknown_note_keys: list[str] = []
    if field_notes:
        for key in field_notes.keys():
            if key not in draft_map:
                unknown_note_keys.append(key)
            try:
                validate_field_notes(draft_store, form_type, {key: field_notes[key]})
            except ApiError as exc:
                errors.append(_error_entry(exc))

    valid = not errors and not unknown_keys and not unknown_note_keys
    return {
        "ok": True,
        "valid": valid,
        "db": {"ok": True},
        "known_keys": known_keys,
        "unknown_keys": unknown_keys,
        "unknown_note_keys": unknown_note_keys,
        "errors": errors,
        "flags": flags,
    }
