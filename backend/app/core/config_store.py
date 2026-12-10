"""配置加载与校验（D-022 / D-075 / D-089 / D-090）。

- ``backend/config/forms.json`` 是**唯一字段真相源**，本模块只读，绝不改写。
- 启动时校验失败 → 进程拒绝启动（`ConfigError` 抛出，main.py 打字段级错误后退出）。
- ``POST /api/admin/reload-config`` 失败 → 返回 400，**旧配置继续生效**（先建新对象再原子替换）。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from ..paths import config_dir, forms_path, members_path

# 契约 §1：题型枚举（冻结）
FIELD_TYPES = {
    "single_choice",
    "multi_choice",
    "number",
    "boolean",
    "text",
    "image",
    "path_list",
    "tap_dots",
}

# raw_response.form_type 的 CHECK 只允许这三种（D-019/D-020/D-021）
FORM_TYPES = ("on_field", "off_field", "direct")

_KEY_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789_")


class ConfigError(Exception):
    """配置校验失败。errors 为字段级中文错误，直接给人看。"""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


class ConfigStore:
    """forms.json + members.json 的内存快照。"""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory: Path = directory or config_dir()
        self.forms_doc: dict[str, Any] = {"config_ver": "", "forms": {}}
        self.members: list[dict[str, str]] = []
        self._fields: dict[str, dict[str, dict[str, Any]]] = {}
        self.reload_count = 0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ 读
    @property
    def config_ver(self) -> str:
        return str(self.forms_doc.get("config_ver") or "")

    @property
    def forms(self) -> dict[str, dict[str, Any]]:
        return self.forms_doc.get("forms") or {}

    def form(self, form_type: str) -> dict[str, Any] | None:
        return self.forms.get(form_type)

    def fields(self, form_type: str) -> dict[str, dict[str, Any]]:
        """form_type → {field_key: field_def}（未知表单返回空 dict）。"""
        return self._fields.get(form_type, {})

    def has_image_field(self, form_type: str) -> bool:
        return any(f.get("type") == "image" for f in self.fields(form_type).values())

    def public_forms_doc(self) -> dict[str, Any]:
        """GET /api/config/forms 的响应体：只保留契约字段（丢掉 _comment 等编辑注释）。"""
        return {"config_ver": self.config_ver, "forms": self.forms}

    # ------------------------------------------------------------------ 载入
    def load(self) -> None:
        """读盘 + 校验。失败抛 ConfigError，且不修改当前对象状态。"""
        forms_doc = _read_json(self.directory / "forms.json", "forms.json")
        members = _read_json(self.directory / "members.json", "members.json")
        errors: list[str] = []
        forms = _validate_forms_doc(forms_doc, errors)
        normalized_members = _normalize_members(members, errors)
        if errors:
            raise ConfigError(errors)
        with self._lock:
            self.forms_doc = {"config_ver": str(forms_doc["config_ver"]), "forms": forms}
            self._fields = {
                form_type: {f["key"]: f for f in form_def["fields"]}
                for form_type, form_def in forms.items()
            }
            self.members = normalized_members
            self.reload_count += 1

    def reload(self) -> "ConfigStore":
        """原子重载：校验通过才替换；失败抛 ConfigError，旧配置保持生效。"""
        fresh = ConfigStore(self.directory)
        fresh.load()
        with self._lock:
            self.forms_doc = fresh.forms_doc
            self._fields = fresh._fields
            self.members = fresh.members
            self.reload_count += 1
        return self

    def set_runtime_config_ver(self, version: str) -> None:
        """设置项变更后同步运行期 ``config_ver``（不写 forms.json）。

        与 reload-config 同一套口径：变更后 /api/health 与 /api/config/forms
        都报这个值；下次 reload/重启时以 forms.json 里的版本为准。
        """
        with self._lock:
            self.forms_doc = {**self.forms_doc, "config_ver": str(version)}


# ---------------------------------------------------------------------- 读取
def _read_json(path: Path, label: str) -> Any:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise ConfigError([f"{label} 不存在：{path}"]) from exc
    except OSError as exc:  # pragma: no cover - 权限类故障
        raise ConfigError([f"{label} 读取失败：{path}（{exc}）"]) from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            [f"{label} 不是合法 JSON：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}"]
        ) from exc


# ---------------------------------------------------------------------- 校验
def _validate_forms_doc(doc: Any, errors: list[str]) -> dict[str, Any]:
    if not isinstance(doc, dict):
        errors.append("forms.json 顶层必须是对象")
        return {}
    version = doc.get("config_ver")
    if not isinstance(version, str) or not version.strip():
        errors.append("forms.json: config_ver 必须是非空字符串（形如 \"0.1.0\"）")
    raw_forms = doc.get("forms")
    if not isinstance(raw_forms, dict) or not raw_forms:
        errors.append("forms.json: forms 必须是按 form_type 为键的非空对象")
        return {}

    forms: dict[str, Any] = {}
    for form_type, form_def in raw_forms.items():
        prefix = f"forms.{form_type}"
        if form_type not in FORM_TYPES:
            errors.append(f"{prefix}: 未知表单类型（只允许 {', '.join(FORM_TYPES)}）")
            continue
        if not isinstance(form_def, dict):
            errors.append(f"{prefix}: 必须是对象")
            continue
        label = form_def.get("label")
        if not isinstance(label, str) or not label.strip():
            errors.append(f"{prefix}.label: 必须是非空字符串")
        fields = form_def.get("fields")
        if not isinstance(fields, list):
            errors.append(f"{prefix}.fields: 必须是数组")
            continue
        seen: set[str] = set()
        clean_fields: list[dict[str, Any]] = []
        for idx, field in enumerate(fields):
            fprefix = f"{prefix}.fields[{idx}]"
            clean = _validate_field(field, fprefix, errors)
            if clean is None:
                continue
            if clean["key"] in seen:
                errors.append(f"{fprefix}.key: 字段 key 重复：{clean['key']}")
                continue
            seen.add(clean["key"])
            clean_fields.append(clean)
        # D-118：extras 引用的子题必须真实存在，且不能嵌套（附加子题不再挂附加子题）
        by_key = {f["key"]: f for f in clean_fields}
        for field in clean_fields:
            extras = field.get("extras")
            if not isinstance(extras, list):
                continue
            for name in extras:
                if not isinstance(name, str):
                    continue
                target = by_key.get(name)
                if target is None:
                    errors.append(
                        f"{prefix}.fields[{field['key']}].extras: 引用了不存在的字段 {name!r}"
                    )
                elif target.get("extras"):
                    errors.append(
                        f"{prefix}.fields[{field['key']}].extras: 附加子题 {name!r} 不能再挂附加子题"
                    )
        forms[form_type] = {**form_def, "fields": clean_fields}

    missing = [ft for ft in FORM_TYPES if ft not in forms]
    if missing:
        errors.append(f"forms.json: 缺少表单 {', '.join(missing)}（raw_response 的 CHECK 只允许这三型）")
    return forms


def _validate_field(field: Any, prefix: str, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(field, dict):
        errors.append(f"{prefix}: 必须是对象")
        return None
    key = field.get("key")
    if not isinstance(key, str) or not key:
        errors.append(f"{prefix}.key: 必须是非空字符串")
        return None
    if not set(key) <= _KEY_CHARS or not key[0].isalpha():
        errors.append(f"{prefix}.key: 只允许小写字母/数字/下划线且以字母开头，实际 {key!r}")
        return None
    ftype = field.get("type")
    if ftype not in FIELD_TYPES:
        errors.append(f"{prefix}.type: 未知题型 {ftype!r}（允许 {', '.join(sorted(FIELD_TYPES))}）")
        return None
    label = field.get("label")
    if not isinstance(label, str) or not label.strip():
        errors.append(f"{prefix}.label: 必须是非空字符串")

    if ftype in ("single_choice", "multi_choice"):
        options = field.get("options", [])
        if not isinstance(options, list):
            errors.append(f"{prefix}.options: 必须是数组")
        else:
            opt_keys: set[str] = set()
            for oi, opt in enumerate(options):
                oprefix = f"{prefix}.options[{oi}]"
                if not isinstance(opt, dict):
                    errors.append(f"{oprefix}: 必须是 {{key,label}} 对象")
                    continue
                okey = opt.get("key")
                if not isinstance(okey, str) or not okey:
                    errors.append(f"{oprefix}.key: 必须是非空字符串")
                elif okey in opt_keys:
                    errors.append(f"{oprefix}.key: 选项 key 重复：{okey}")
                else:
                    opt_keys.add(okey)
                if not isinstance(opt.get("label"), str) or not str(opt.get("label")).strip():
                    errors.append(f"{oprefix}.label: 必须是非空字符串")
    elif ftype == "number":
        lo, hi = field.get("min"), field.get("max")
        for name, value in (("min", lo), ("max", hi)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                errors.append(f"{prefix}.{name}: 必须是数字")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo > hi:
            errors.append(f"{prefix}: min({lo}) 不能大于 max({hi})")
    elif ftype == "text":
        limit = field.get("max_length")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
            errors.append(f"{prefix}.max_length: 必须是正整数")
    elif ftype == "image":
        limit = field.get("max_count")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
            errors.append(f"{prefix}.max_count: 必须是正整数")
    elif ftype == "path_list":
        limit = field.get("max_points_per_path")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
            errors.append(f"{prefix}.max_points_per_path: 必须是正整数")
    elif ftype == "tap_dots":
        limit = field.get("max_points")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
            errors.append(f"{prefix}.max_points: 必须是正整数")
    # D-118：可选键 extras = 本题下方「更多（可选）」里挂的子题 key 列表
    extras = field.get("extras")
    if extras is not None:
        if not isinstance(extras, list):
            errors.append(f"{prefix}.extras: 必须是字段 key 数组")
        else:
            for ei, name in enumerate(extras):
                if not isinstance(name, str) or not name:
                    errors.append(f"{prefix}.extras[{ei}]: 必须是非空字段 key")
                elif name == key:
                    errors.append(f"{prefix}.extras[{ei}]: 不能引用自己")
    return dict(field)


# ---------------------------------------------------------------------- 队员
def _normalize_members(doc: Any, errors: list[str]) -> list[dict[str, str]]:
    """members.json 兼容三种写法（D-090 说「纯数组」）：

    - ``["张同学", ...]``
    - ``[{"key": "m1", "name": "张同学"}, ...]``
    - ``{"members": [...]}``
    """
    raw = doc.get("members") if isinstance(doc, dict) else doc
    if not isinstance(raw, list):
        errors.append("members.json: 必须是数组（或 {members: [...]}）")
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        prefix = f"members[{idx}]"
        if isinstance(item, str) and item.strip():
            key, name = item.strip(), item.strip()
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            key = str(item.get("key") or name).strip()
            if not name:
                errors.append(f"{prefix}: 缺少 name")
                continue
        else:
            errors.append(f"{prefix}: 必须是字符串或 {{key,name}} 对象")
            continue
        if key in seen:
            errors.append(f"{prefix}: key 重复：{key}")
            continue
        seen.add(key)
        result.append({"key": key, "name": name})
    return result
