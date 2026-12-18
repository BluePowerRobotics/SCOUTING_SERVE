"""配置加载与校验（D-022 / D-075 / D-089 / D-090）。

- ``backend/config/forms.json`` 是**唯一字段真相源**，本模块只读，绝不改写。
- 启动时校验失败 → 进程拒绝启动（`ConfigError` 抛出，main.py 打字段级错误后退出）。
- ``POST /api/admin/reload-config`` 失败 → 返回 400，**旧配置继续生效**（先建新对象再原子替换）。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from ..paths import config_dir, effective_members_path, forms_path, members_path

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
# 注意：CHECK 里保留 direct，是为了让 v0.1 的历史行仍能读出来（D-124）。
FORM_TYPES = ("on_field", "off_field", "direct")

# 可以「新提交」的表单类型（契约 §10.1 / D-124）：v0.2 起 direct 已下线，
# forms.json 里不再有它；提交 direct 一律 400 unknown_form_type。
SUBMIT_FORM_TYPES = ("on_field", "off_field")

_KEY_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789_")
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def bump_config_ver(version: str) -> str:
    """补丁位 +1（0.1.0 → 0.1.1）。

    forms.json 保证 config_ver 是非空字符串；万一不是 x.y.z，退化为「末尾数字 +1」，
    空串给 0.1.1——宁可版本号难看，也不要让设置接口 500。
    """
    candidate = (version or "").strip()
    match = _SEMVER_RE.match(candidate)
    if match:
        major, minor, patch = match.groups()
        return f"{major}.{minor}.{int(patch) + 1}"
    head, sep, tail = candidate.rpartition(".")
    if sep and tail.isdigit():
        return f"{head}.{int(tail) + 1}"
    if candidate.isdigit():
        return str(int(candidate) + 1)
    return f"{candidate}.1" if candidate else "0.1.1"


def validate_forms_doc(doc: Any) -> list[str]:
    """校验一份完整的 forms.json 候选配置（不读写磁盘、不修改入参）。

    在线表单编辑器写盘前 / dry-run 拼装草稿时复用 ConfigStore 的全套校验规则：
    与启动、``/api/admin/reload-config`` 走同一个 ``_validate_forms_doc``。
    返回字段级中文错误列表，空列表 = 通过。
    """
    errors: list[str] = []
    _validate_forms_doc(doc, errors)
    return errors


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
        members_file = effective_members_path()
        members = _read_json(members_file, members_file.name)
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
        _validate_form_optionals(form_def, prefix, errors)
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
        # docs/03 §10.1（presets）：path_list 的纯前端便利配置，选预设只帮填表、不新增存储键。
        for field in clean_fields:
            _validate_presets(field, by_key, prefix, errors)
        forms[form_type] = {**form_def, "fields": clean_fields}
        # 契约 §10.1：field.section 必须指向本表单真实存在的分区，否则前端渲染会丢题。
        section_keys = {
            s.get("key") for s in (form_def.get("sections") or []) if isinstance(s, dict) and s.get("key")
        }
        if section_keys:
            for field in clean_fields:
                name = field.get("section")
                if name is not None and name not in section_keys:
                    errors.append(
                        f"{prefix}.fields[{field['key']}].section: 引用了不存在的分区 {name!r}"
                    )

    missing = [ft for ft in SUBMIT_FORM_TYPES if ft not in forms]
    if missing:
        errors.append(f"forms.json: 缺少表单 {', '.join(missing)}（v0.2 只要求 on_field 与 off_field；direct 已下线）")
    return forms


def _validate_form_optionals(form_def: dict[str, Any], prefix: str, errors: list[str]) -> None:
    """契约 §10.1 的 form 级可选键：sections / more_group_label / other_group_label。"""
    sections = form_def.get("sections")
    if sections is not None:
        if not isinstance(sections, list):
            errors.append(f"{prefix}.sections: 必须是数组")
        else:
            keys: set[str] = set()
            for si, section in enumerate(sections):
                sprefix = f"{prefix}.sections[{si}]"
                if not isinstance(section, dict):
                    errors.append(f"{sprefix}: 必须是 {{key,title}} 对象")
                    continue
                skey = section.get("key")
                if not isinstance(skey, str) or not skey:
                    errors.append(f"{sprefix}.key: 必须是非空字符串")
                elif skey in keys:
                    errors.append(f"{sprefix}.key: 分区 key 重复：{skey}")
                else:
                    keys.add(skey)
                if not isinstance(section.get("title"), str) or not str(section.get("title")).strip():
                    errors.append(f"{sprefix}.title: 必须是非空字符串")
                hint = section.get("hint")
                if hint is not None and not isinstance(hint, str):
                    errors.append(f"{sprefix}.hint: 必须是字符串")
    for name in ("more_group_label", "other_group_label"):
        value = form_def.get(name)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            errors.append(f"{prefix}.{name}: 必须是非空字符串")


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
        # 契约 §10.1（v0.2）：一条路径最多 5 个点、一份记录最多 5 条路径
        paths_limit = field.get("max_paths")
        if paths_limit is not None and (
            isinstance(paths_limit, bool) or not isinstance(paths_limit, int) or paths_limit <= 0
        ):
            errors.append(f"{prefix}.max_paths: 必须是正整数")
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

    # 契约 §10.1（v0.2）新增可选键：全部可选、缺省有值，写错了要能当场发现。
    _validate_field_optionals(field, prefix, ftype, errors)
    return dict(field)


def _validate_presets(
    field: dict[str, Any], by_key: dict[str, dict[str, Any]], prefix: str, errors: list[str]
) -> None:
    """path_list 的可选键 ``presets``（docs/03 §10.1）。

    每项 = ``{key,label,note?,points,fills?}``：
    - ``points`` 是 0–1 归一化坐标（与 DrawingCanvas 同一套，y 向下），数量 ≤ max_points_per_path；
    - ``fills`` 只允许指向本表已存在的 boolean/number 题，且值类型必须匹配——
      预设点一下就把「尝试发射次数 / 是否进 PARK」填好，写错键等于静默改错数据。
    """
    presets = field.get("presets")
    if presets is None:
        return
    if field.get("type") != "path_list":
        errors.append(f"{prefix}.presets: 只有 path_list 字段能挂预设")
        return
    if not isinstance(presets, list) or not presets:
        errors.append(f"{prefix}.presets: 必须是非空数组")
        return
    max_points = field.get("max_points_per_path") or 20
    seen: set[str] = set()
    for pi, preset in enumerate(presets):
        pprefix = f"{prefix}.presets[{pi}]"
        if not isinstance(preset, dict):
            errors.append(f"{pprefix}: 必须是 {{key,label,points,fills?}} 对象")
            continue
        pkey = preset.get("key")
        if not isinstance(pkey, str) or not pkey:
            errors.append(f"{pprefix}.key: 必须是非空字符串")
        elif pkey in seen:
            errors.append(f"{pprefix}.key: 预设 key 重复：{pkey!r}")
        else:
            seen.add(pkey)
        if not isinstance(preset.get("label"), str) or not str(preset.get("label")).strip():
            errors.append(f"{pprefix}.label: 必须是非空字符串")
        note = preset.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > 120):
            errors.append(f"{pprefix}.note: 必须是不超过 120 字的字符串")
        points = preset.get("points")
        if not isinstance(points, list) or not points:
            errors.append(f"{pprefix}.points: 必须是非空数组（按顺序的途经点）")
        elif len(points) > max_points:
            errors.append(f"{pprefix}.points: 超过 {max_points} 个点（实际 {len(points)}）")
        else:
            for qi, point in enumerate(points):
                qprefix = f"{pprefix}.points[{qi}]"
                if not isinstance(point, (list, tuple)) or len(point) != 2:
                    errors.append(f"{qprefix}: 必须是 [x, y] 两个数字（归一化坐标）")
                    continue
                for axis, value in zip(("x", "y"), point):
                    if (
                        isinstance(value, bool)
                        or not isinstance(value, (int, float))
                        or not 0 <= value <= 1
                    ):
                        errors.append(
                            f"{qprefix}.{axis}: 必须是 0–1 之间的数字（归一化坐标，不是 0–100）"
                        )
        fills = preset.get("fills")
        if fills is None:
            continue
        if not isinstance(fills, dict):
            errors.append(f"{pprefix}.fills: 必须是 {{字段key: 值}} 对象")
            continue
        for target_key, value in fills.items():
            target = by_key.get(target_key)
            if target is None:
                errors.append(f"{pprefix}.fills: 引用了不存在的字段 {target_key!r}")
                continue
            target_type = target.get("type")
            if target_type == "boolean":
                if not isinstance(value, bool):
                    errors.append(f"{pprefix}.fills.{target_key}: boolean 题只能填 true/false")
            elif target_type == "number":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    errors.append(f"{pprefix}.fills.{target_key}: number 题只能填数字")
            else:
                errors.append(f"{pprefix}.fills.{target_key}: 只能自动填 boolean/number 题")


def _validate_field_optionals(field: dict[str, Any], prefix: str, ftype: str, errors: list[str]) -> None:
    """契约 §10.1 的 field 级可选键：section / notes / step / hidden_when / primary / core。"""
    section = field.get("section")
    if section is not None and (not isinstance(section, str) or not section.strip()):
        errors.append(f"{prefix}.section: 必须是非空字符串（对应 form.sections 里的 key）")
    notes = field.get("notes")
    if notes is not None and not isinstance(notes, bool):
        errors.append(f"{prefix}.notes: 必须是 true/false")
    step = field.get("step")
    if step is not None:
        if isinstance(step, bool) or not isinstance(step, (int, float)) or step <= 0:
            errors.append(f"{prefix}.step: 必须是正数")
    primary = field.get("primary")
    if primary is not None and not isinstance(primary, bool):
        errors.append(f"{prefix}.primary: 必须是 true/false")
    core = field.get("core")
    if core is not None and not isinstance(core, bool):
        errors.append(f"{prefix}.core: 必须是 true/false")
    hidden = field.get("hidden_when")
    if hidden is not None:
        if not isinstance(hidden, dict):
            errors.append(f"{prefix}.hidden_when: 必须是 {{field, in?, not_in?}} 对象")
        else:
            target = hidden.get("field")
            if not isinstance(target, str) or not target:
                errors.append(f"{prefix}.hidden_when.field: 必须是被联动字段的 key")
            for cond in ("in", "not_in"):
                values = hidden.get(cond)
                if values is None:
                    continue
                if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                    errors.append(f"{prefix}.hidden_when.{cond}: 必须是字符串数组")
            if hidden.get("in") is None and hidden.get("not_in") is None:
                errors.append(f"{prefix}.hidden_when: in 与 not_in 至少要有一个")
    if ftype in ("single_choice", "multi_choice"):
        for oi, opt in enumerate(field.get("options") or []):
            if not isinstance(opt, dict):
                continue
            oprefix = f"{prefix}.options[{oi}]"
            opt_primary = opt.get("primary")
            if opt_primary is not None and not isinstance(opt_primary, bool):
                errors.append(f"{oprefix}.primary: 必须是 true/false")
            group = opt.get("group")
            if group is not None and group != "other":
                errors.append(f"{oprefix}.group: 目前只支持 \"other\"（收进「其他」展开区）")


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
