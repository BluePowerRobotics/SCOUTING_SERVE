"""设置/修改/删除「表单编辑（editor）」登录身份（D-173，2026-12-18）。

用法（在仓库根目录运行）：

    python scripts/set-editor-code.py                         # 交互输入口令（不回显），创建/改码
    python scripts/set-editor-code.py --code <口令>            # 直接传口令（会进命令行历史，慎用）
    python scripts/set-editor-code.py --dry-run --code <口令>  # 只看会写成什么，不落盘
    python scripts/set-editor-code.py --remove                # 回滚：删除 editor 身份（其他身份不动）
    python scripts/set-editor-code.py --name <显示名> ...      # 改显示名（默认「表单编辑」）

只改 ``data/identities.json``（``paths.identities_path()``，遵循 ``SCOUTING_DATA_ROOT``）里的
``editor`` 一项：``admin`` 与全部队员/其他身份原样保留（读—改—写都是整表，写前有结构校验，
写后自检 ``identities.match_code`` 能解析到 editor，自检失败自动恢复原文件）。

口令按 ``identities.normalize_code`` 归一化（去空格/连字符、转大写），登录时同样归一化；
脚本不回显、不打印口令，任何真实口令都不写进源码/示例/仓库/输出。
**真实口令只经用户输入落在本机 data/identities.json（data/ 不进 git）。**

改码立即生效：服务端每次登录现读该文件，不用重启；旧口令立刻失效。
已用旧口令登录的会话最多还能用 1 小时（令牌在内存里，重启服务可立即清空）。
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.core import auth as auth_mod  # noqa: E402
from app.core import identities  # noqa: E402
from app.paths import identities_path  # noqa: E402

EDITOR_KEY = "editor"
ADMIN_KEY = "admin"
EDITOR_NAME = "表单编辑"
# 归一化后短于这个长度只提醒、不拒绝（口令由用户指定，脚本不替用户拍板）。
SHORT_CODE_HINT = 6


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="set-editor-code.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "写入/修改本机「表单编辑（editor）」登录身份（data/identities.json；口令不入仓）。\n"
            "只改 editor 这一项，admin 与其他全部身份原样保留。\n"
            "真实口令不要写进仓库/文档/群公告；不带 --code 运行会隐藏输入。"
        ),
        epilog=(
            "常用写法（在仓库根目录运行）：\n"
            "  python scripts/set-editor-code.py                         # 交互输入口令（不回显），创建/改码\n"
            "  python scripts/set-editor-code.py --code <口令>            # 直接传口令（会进命令行历史，慎用）\n"
            "  python scripts/set-editor-code.py --dry-run --code <口令>  # 只看会写成什么，不落盘\n"
            "  python scripts/set-editor-code.py --remove                # 回滚：删除 editor 身份（其他身份不动）\n"
            "  python scripts/set-editor-code.py --name <显示名> ...      # 改显示名（默认「表单编辑」）\n"
            "\n"
            "口令按 backend/app/core/identities.py 的 normalize_code 归一化（去空格/连字符、转大写），\n"
            "登录时大小写与空格/连字符不敏感；脚本任何模式都不回显口令。\n"
            "改码立即生效（服务端每次登录现读该文件，不用重启）；旧口令立刻失效，\n"
            "已用旧口令登录的会话最多还能用 1 小时（重启服务可立即清空全部会话）。\n"
            "写前校验：口令归一化后不能为空、不能与现有身份/公共口令冲突；写后自检 match_code。\n"
            "完整说明见 docs/29-在线表单编辑器-2026-12-18.md §3、§9。\n"
        ),
    )
    parser.add_argument("--code", default=None, metavar="口令", help="editor 登录码；不传则交互输入（不回显）")
    parser.add_argument("--name", default=None, metavar="显示名", help=f"editor 显示名（默认「{EDITOR_NAME}」）")
    parser.add_argument("--remove", action="store_true", help="删除 editor 身份（回滚用）；其他身份保持不变")
    parser.add_argument("--dry-run", action="store_true", help="只打印将写入什么，不写任何文件")
    return parser


def load_existing_for_write(target: Path) -> tuple[dict[str, dict[str, str]] | None, str | None]:
    """读现有身份表；文件缺失当空表，**损坏/结构不对/有条目读不出来就拒绝覆盖**（不丢 admin 与队员）。"""
    if not target.exists():
        return {}, None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, (
            f"现有身份文件读不了或不是合法 JSON：{target}（{exc.__class__.__name__}）；"
            "为不丢 admin 与队员身份，拒绝覆盖。请先备份并修复该文件后重试。"
        )
    members = data.get("members") if isinstance(data, dict) else None
    if not isinstance(members, dict):
        return None, (
            f"现有身份文件结构不符合预期（缺 members 对象）：{target}；"
            "为不丢 admin 与队员身份，拒绝覆盖。请先备份并修复该文件后重试。"
        )
    records = identities.load_identities(target)
    broken = sorted(str(key) for key in members if str(key) not in records)
    if broken:
        return None, (
            f"现有身份文件里有缺少 name/code 的条目（{'、'.join(broken)}）；"
            "为避免丢身份，拒绝覆盖。请先手工修复该文件后重试。"
        )
    return records, None


def prompt_code() -> str | None:
    """交互输入口令（两次、不回显）；取消/不一致返回 None。"""
    try:
        first = getpass.getpass("输入 editor 登录码（不回显）：").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n未输入口令，已取消。", file=sys.stderr)
        return None
    if not first:
        print("[错误] 口令不能为空，未做任何修改。", file=sys.stderr)
        return None
    try:
        second = getpass.getpass("再输入一次：").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n未输入口令，已取消。", file=sys.stderr)
        return None
    if first != second:
        print("[错误] 两次输入不一致，未做任何修改。", file=sys.stderr)
        return None
    return first


def collides_with_public_password(raw: str, normalized: str) -> bool:
    """口令是否就是当前公共口令（登录先验公共口令，命中则身份为空、进不了编辑页）。"""
    record = auth_mod.load_record()
    if not record:
        return False
    if auth_mod.verify_password(raw, record):
        return True
    return normalized != raw and auth_mod.verify_password(normalized, record)


def restore_file(target: Path, before: bytes | None) -> None:
    """把身份文件恢复成写入前的字节（原来没有就删掉）。"""
    if before is None:
        target.unlink(missing_ok=True)
    else:
        target.write_bytes(before)


def do_remove(target: Path, existing: dict[str, dict[str, str]], dry_run: bool) -> int:
    print("=== 删除（回滚）表单编辑 editor 登录身份 ===")
    print(f"身份文件：{target}")
    if EDITOR_KEY not in existing:
        print("当前没有 editor 身份，无需删除；其他身份未改动。")
        return 0
    kept = sorted(key for key in existing if key != EDITOR_KEY)
    new_records = {key: existing[key] for key in kept}
    print(f"将删除：editor（显示名「{existing[EDITOR_KEY]['name']}」）")
    print(f"保留：{len(kept)} 个身份（码不变" + ("，含 admin" if ADMIN_KEY in new_records else "") + "）")
    if dry_run:
        print("[dry-run] 未写任何文件。")
        return 0

    before = target.read_bytes()
    identities.save_identities(new_records, target)
    reloaded = identities.load_identities(target)
    ok = EDITOR_KEY not in reloaded and reloaded == new_records
    if not ok:
        restore_file(target, before)
        print("[错误] 写入后自检失败（editor 未删净或其他身份被改动），已恢复原文件。", file=sys.stderr)
        return 1
    print()
    print(f"[完成] 已删除 editor 身份：{target}")
    print("其他身份保持原样。已登录的 editor 会话最多还能用 1 小时（重启服务可立即清空）。")
    print("之后用 editor 口令登录会被当成无效口令；表单编辑页需要重新运行本脚本设码。")
    return 0


def do_set(
    target: Path,
    existing: dict[str, dict[str, str]],
    raw: str,
    name_arg: str | None,
    dry_run: bool,
) -> int:
    raw = raw.strip()
    if not raw:
        print("[错误] 口令不能为空，未做任何修改。", file=sys.stderr)
        return 1
    if len(raw) > auth_mod.MAX_PASSWORD_LEN:
        print(
            f"[错误] 口令太长：{len(raw)} 个字符；登录接口上限 {auth_mod.MAX_PASSWORD_LEN} 个字符。",
            file=sys.stderr,
        )
        return 1
    code = identities.normalize_code(raw)
    if not code:
        print("[错误] 口令去掉空格/连字符后为空；请用字母、数字或中文。", file=sys.stderr)
        return 1
    name = (name_arg if name_arg is not None else EDITOR_NAME).strip()
    if not name:
        print("[错误] 显示名不能为空。", file=sys.stderr)
        return 1

    others = {key: item for key, item in existing.items() if key != EDITOR_KEY}
    clash = next((key for key, item in others.items() if item["code"] == code), None)
    if clash is not None:
        print(
            f"[错误] 这个口令与现有身份「{clash}」的登录码相同（登录时会分不清是谁）；请换一个。",
            file=sys.stderr,
        )
        return 1
    if collides_with_public_password(raw, code):
        print(
            "[错误] 这个口令与当前公共登录口令相同/冲突：登录时会先按公共口令处理"
            "（身份为空、进不了编辑页）；请换一个。",
            file=sys.stderr,
        )
        return 1

    new_records = dict(existing)
    new_records[EDITOR_KEY] = {"name": name, "code": code}

    print("=== 设置在线表单编辑器（editor）登录码 ===")
    print(f"身份文件：{target}")
    if EDITOR_KEY in existing:
        old = existing[EDITOR_KEY]
        print(f"editor：改码（显示名「{name}」）")
        if old["code"] == code:
            print("口令：与现有 editor 口令相同（重复执行，没有变化）")
        else:
            print("口令：已按现有规则归一化，将替换旧口令（旧口令立即失效）")
        if old["name"] != name:
            print(f"显示名：由「{old['name']}」改为「{name}」")
    else:
        print(f"editor：新建（显示名「{name}」）")
        print("口令：已按现有规则归一化（不回显）")
    if code != raw:
        print("注意：口令里的空格/连字符会被忽略、大小写不敏感（登录时同样处理）。")
    if len(code) < SHORT_CODE_HINT:
        print(f"提醒：归一化后口令只有 {len(code)} 个字符，偏短；能记住的前提下建议 {SHORT_CODE_HINT} 位以上。")
    print(
        f"保留现有身份：{len(others)} 个（码均不变"
        + ("，含 admin" if ADMIN_KEY in others else "")
        + "）"
    )
    if dry_run:
        print("[dry-run] 未写任何文件。")
        return 0

    before = target.read_bytes() if target.exists() else None
    saved = identities.save_identities(new_records, target)
    hit = identities.match_code(raw, target)
    reloaded = identities.load_identities(target)
    ok = (
        hit is not None
        and hit.get("key") == EDITOR_KEY
        and reloaded.get(EDITOR_KEY) == {"name": name, "code": code}
        and all(reloaded.get(key) == item for key, item in others.items())
    )
    if not ok:
        restore_file(target, before)
        print(
            "[错误] 写入后自检失败（match_code 未解析到 editor 或身份未完整保留），已恢复原文件。",
            file=sys.stderr,
        )
        return 1
    print()
    print(f"[完成] 已写入 editor 身份：{saved}")
    print("新口令立即生效：服务端每次登录现读该文件，不用重启。")
    print("旧口令立即失效；已用旧口令登录的会话最多还能用 1 小时（重启服务可立即清空）。")
    print("请只把 editor 口令交给表单编辑本人；不要写进仓库、文档或群公告。")
    print("（editor 只用于 /editor 与 /api/editor/*；/api/admin/* 仍需 admin。）")
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if len(sys.argv) == 1:
        parser.print_help()
        print()
        print("提示：不带参数不会改任何文件；不带 --code 运行会交互输入口令（不回显）。")
        return 2
    if args.remove and args.code is not None:
        parser.error("--remove 删除 editor 身份，不能和 --code 同时用")
    if args.remove and args.name is not None:
        parser.error("--remove 不接受 --name")

    target = identities_path()
    existing, error = load_existing_for_write(target)
    if error or existing is None:
        print(f"[错误] {error}", file=sys.stderr)
        return 1

    if args.remove:
        return do_remove(target, existing, args.dry_run)

    raw = args.code
    if raw is None:
        print("=== 设置在线表单编辑器（editor）登录码 ===")
        print(f"身份文件：{target}")
        print("提示：口令就是登录后进入编辑页用的那串；大小写、空格、连字符不敏感。")
        print("      口令只写本机 data/identities.json，不进仓库/文档/日志。")
        print()
        raw = prompt_code()
        if raw is None:
            return 1
    return do_set(target, existing, raw, args.name, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
