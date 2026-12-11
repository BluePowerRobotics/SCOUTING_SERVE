"""队员登录码（D-154）。

一枚码绑定一名队员：登录时输码 → 令牌带身份，首页「我是」固定、提交人由服务端写死。
公共口令登录仍保留（身份为空，继续走「自己选名字」的旧路径）。

取舍（每条都对应现场要求）：
- 码存 ``data/identities.json``，与数据库同目录、同样只给当前 Windows 用户读；
  **故意不做哈希**：它只防陌生人，而拿到 data/ 的人本来就拿到了整个数据库。
  队员码要能补发/贴群里，哈希会让"忘了码"变成一次重启。
- 码空间 8 位 Crockford Base32（去掉 I/L/O/U，投屏/手抄不易看错）≈ 40 位熵；
  登录失败 10 次/分/IP 的限频下，在线穷举不可行。
- 生成/轮换只在 ``scripts/member-codes.py`` 里做，服务端只读。
"""

from __future__ import annotations

import hmac
import json
import secrets
from pathlib import Path
from typing import Any, Iterable

from ..paths import identities_path

# Crockford Base32：0-9 与 A-Z 去掉 I/L/O/U，避免 1/I、0/O 看错
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 8


def generate_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def normalize_code(raw: str | None) -> str:
    """去空格/连字符、转大写：手机输入法补的空格不该让队员白试一次。"""
    return "".join(ch for ch in str(raw or "").upper() if ch.isalnum())


def format_code(code: str) -> str:
    """展示用 ``ABCD-EFGH``（只影响打印，校验仍用无连字符的 8 位）。"""
    text = normalize_code(code)
    if len(text) <= 4:
        return text
    return f"{text[:4]}-{text[4:]}"


def load_identities(path: Path | None = None) -> dict[str, dict[str, str]]:
    """读 ``key -> {name, code}``；文件缺失/损坏一律当空表（登录退化为只能公共口令）。"""
    target = path or identities_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    members = data.get("members") if isinstance(data, dict) else None
    if not isinstance(members, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for key, item in members.items():
        if not isinstance(item, dict):
            continue
        code = normalize_code(item.get("code"))
        name = str(item.get("name") or "").strip()
        if key and code and name:
            out[str(key)] = {"name": name, "code": code}
    return out


def save_identities(records: dict[str, dict[str, str]], path: Path | None = None) -> Path:
    target = path or identities_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "members": {
            key: {"name": item["name"], "code": normalize_code(item["code"])}
            for key, item in sorted(records.items())
        },
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def match_code(code: str | None, path: Path | None = None) -> dict[str, str] | None:
    """按码找队员；找不到返回 None。常数时间比较，不提前 return（不泄漏"前几位对了"）。"""
    candidate = normalize_code(code)
    if not candidate:
        return None
    hit: dict[str, str] | None = None
    for key, item in load_identities(path).items():
        if hmac.compare_digest(item["code"], candidate):
            hit = {"key": key, "name": item["name"]}
    return hit


def ensure_codes(
    members: Iterable[dict[str, Any]], path: Path | None = None
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """按 ``config/members.json`` 补齐缺失的码；**已有码不动**（已发出去的不能悄悄失效）。

    返回 ``(全部码表, 本次新发码的成员 key 列表)``，方便脚本只打印新增的那几行。
    """
    current = load_identities(path)
    created: list[str] = []
    changed = False
    for item in members:
        key = str(item.get("key") or "").strip()
        name = str(item.get("name") or "").strip()
        if not key or not name:
            continue
        if key in current:
            if current[key]["name"] != name:
                current[key]["name"] = name
                changed = True
            continue
        current[key] = {"name": name, "code": generate_code()}
        created.append(key)
        changed = True
    if changed:
        save_identities(current, path)
    return current, created


def rotate_codes(members: Iterable[dict[str, Any]], path: Path | None = None) -> dict[str, dict[str, str]]:
    """给名单里每个人重发新码（旧码全部失效；已登录的会话最多再活 1 小时）。"""
    records: dict[str, dict[str, str]] = {}
    for item in members:
        key = str(item.get("key") or "").strip()
        name = str(item.get("name") or "").strip()
        if not key or not name:
            continue
        records[key] = {"name": name, "code": generate_code()}
    save_identities(records, path)
    return records
