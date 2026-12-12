"""设置队员专属口令（姓名拼音首字母 + 19725）与测试号口令（D-155，2026-12-12）。

用法（在仓库根目录）::

    python scripts/set-member-codes.py                          # 按名单重写 data/identities.json
    python scripts/set-member-codes.py --test-password test19725 # 同时把公共口令设成测试号口令
    python scripts/set-member-codes.py --dry-run                # 只看会写成什么，不落盘

名单优先读 ``data/members.json``（本机真实姓名，不入 git、不上公网仓库），
文件不存在时回退 ``backend/config/members.json``（占位名单，供新克隆/测试）。

口令规则（用户 2026-12-12 定的）：:

    key = member_xxx  →  xxx19725     （姓名拼音首字母 + 固定后缀）
    key = admin       →  管理号，同规则（码表只写本机 data/identities.json）

注意：真实代号不进仓、不进日志、不显示在界面上；姓名首字母 + 固定数字很容易被猜到，
配合登录失败 10 次/分/IP 的限频；怀疑泄漏就跑 ``python scripts/member-codes.py --rotate``
全员换随机码，再改本脚本规则。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.core import auth as auth_mod  # noqa: E402
from app.core import identities  # noqa: E402
from app.paths import auth_path, effective_members_path, identities_path, local_members_path  # noqa: E402

PASSWORD_SUFFIX = "19725"
ADMIN_CODE = "admin19725"


def load_members() -> list[dict[str, str]]:
    path = effective_members_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"读不到队员名单：{path}（{exc.__class__.__name__}: {exc}）", file=sys.stderr)
        return []
    items = raw.get("members") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        print(f"队员名单格式不对：{path}", file=sys.stderr)
        return []
    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        name = str(item.get("name") or "").strip()
        if key and name:
            out.append({"key": key, "name": name})
    return out


def code_for(key: str) -> str | None:
    """按「首字母 + 19725」规则算口令；占位名单（member_01…）返回 None。"""
    if key == "admin":
        return ADMIN_CODE
    if key.startswith("member_"):
        initials = key[len("member_") :]
        if initials.isalpha() and initials.isascii():
            return initials.lower() + PASSWORD_SUFFIX
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="队员专属口令：首字母+19725（可顺带设测试号口令）")
    parser.add_argument("--test-password", default="", help="同时把公共口令设成这个值（测试号用）")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    args = parser.parse_args()

    members = load_members()
    if not members:
        return 1

    source = "data/members.json（本机真实姓名）" if local_members_path().exists() else "backend/config/members.json（占位）"
    print(f"名单来源：{source}")
    print()

    records: dict[str, dict[str, str]] = {}
    skipped: list[str] = []
    for item in members:
        code = code_for(item["key"])
        if code is None:
            skipped.append(f"{item['key']}（{item['name']}）")
            continue
        records[item["key"]] = {"name": item["name"], "code": code}

    if not records:
        print("[错误] 这份名单里没有可用口令的成员。", file=sys.stderr)
        print("提示：真实名单要放 data/members.json，且 key 形如 member_tzh / admin。", file=sys.stderr)
        return 1

    print(f"{'姓名':<8}{'口令':<14}key")
    print("-" * 44)
    for item in members:
        record = records.get(item["key"])
        code = record["code"] if record else "（占位，跳过）"
        print(f"{item['name']:<8}{code:<14}{item['key']}")
    print()
    if skipped:
        print(f"跳过 {len(skipped)} 条占位/无规则成员：" + "、".join(skipped))
        print("（真实名单写到 data/members.json 后重跑本脚本即可）")
        print()

    if args.test_password:
        print(f"测试号口令（公共口令）将设为：{args.test_password}（{len(args.test_password)} 字符）")
        print("警告：公共口令登录后没有固定身份，能自由选名字；别把口令贴大群。")
        print()

    if args.dry_run:
        print("[dry-run] 未写任何文件。")
        return 0

    target = identities.save_identities(records, identities_path())
    print(f"[完成] 队员口令已写入：{target}")

    if args.test_password:
        if len(args.test_password) < auth_mod.MIN_PASSWORD_LEN:
            print(f"[错误] 口令太短：至少 {auth_mod.MIN_PASSWORD_LEN} 个字符。", file=sys.stderr)
            return 1
        auth_mod.write_password_hash(args.test_password, auth_path())
        print(f"[完成] 测试号公共口令已写入：{auth_path()}")

    print()
    print("发法：每人只发自己的口令，不要贴大群；忘了重跑本脚本就能看全表。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
