"""生成/查看队员登录码（D-154）。

用法（在仓库根，或双击 ``deploy\\member-codes.bat``）：

    python scripts/member-codes.py            # 缺码补发 + 打印全表（已发的码不动）
    python scripts/member-codes.py --rotate   # 给普通队员重发新码（旧码立即失效）
    python scripts/member-codes.py --json     # 给别的脚本读

名单优先读本机 ``data/members.json``（真实姓名，不入 git），缺失时回退
``backend/config/members.json``（占位名单，供新克隆/测试）——与 set-member-codes.py 一致。

码存在 ``data/identities.json``（与数据库同目录、不进 git）；
队员登录后首页「我是」固定、提交人由服务端写死，所以码等于"这个人"。

``--rotate`` 只给名单里的**普通队员**重发随机码：``admin``（D-155 固定管理号）、
``editor``（D-173 表单编辑，用户指定口令，用 scripts/set-editor-code.py 设置/改码）
以及任何不在名单里的身份，码一律原样保留（写盘一次完成，不会中途丢掉它们）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core import identities  # noqa: E402
from app.paths import effective_members_path, identities_path  # noqa: E402

# --rotate 时**不改码**的特殊身份：admin（管理号）、editor（表单编辑）。
# 注意：真实名单 data/members.json 里也包含 admin，所以不能只看"是否在名单里"。
ROTATE_KEEP_KEYS = frozenset({"admin", "editor"})


def load_members() -> list[dict]:
    path = effective_members_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"读不到队员名单：{path}（{exc.__class__.__name__}）", file=sys.stderr)
        return []
    if isinstance(data, dict):
        data = data.get("members") or []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def rotate_roster_codes(members: list[dict]) -> tuple[dict[str, dict[str, str]], list[str]]:
    """给名单里的普通队员重发随机码；admin/editor 与所有非名单身份原样保留。

    一次性写盘（不是先 ``rotate_codes()`` 再补回），避免中途失败把 admin/editor 丢掉。
    返回 ``(新码表, 保留不变的身份 key 列表)``。
    """
    current = identities.load_identities()
    records: dict[str, dict[str, str]] = {}
    kept: list[str] = []
    for item in members:
        key = str(item.get("key") or "").strip()
        name = str(item.get("name") or "").strip()
        if not key or not name:
            continue
        if key in ROTATE_KEEP_KEYS:
            # admin/editor 绝不随机发码：已有就原样保留，没有就跳过
            # （admin 用 scripts/set-member-codes.py，editor 用 scripts/set-editor-code.py）。
            if key in current:
                records[key] = {"name": current[key]["name"], "code": current[key]["code"]}
                kept.append(key)
            continue
        records[key] = {"name": name, "code": identities.generate_code()}
    for key, item in current.items():
        if key not in records:
            records[key] = {"name": item["name"], "code": item["code"]}
            kept.append(key)
    identities.save_identities(records, identities_path())
    return records, kept


def main() -> int:
    parser = argparse.ArgumentParser(description="队员登录码：首次生成 / 查看 / 全部重发")
    parser.add_argument(
        "--rotate",
        action="store_true",
        help="给名单里的普通队员重发新码（admin/editor 与不在名单里的身份码不变）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON（给脚本用）")
    args = parser.parse_args()

    members = load_members()
    if not members:
        return 1

    kept: list[str] = []
    if args.rotate:
        records, kept = rotate_roster_codes(members)
        roster_keys = {str(item.get("key") or "").strip() for item in members}
        fresh = (roster_keys & set(records)) - set(kept)
        action = (
            f"已重发 {len(fresh)} 名普通队员的码（旧码立刻失效，已登录的会最多再用 1 小时）；"
            f"保留 {len(kept)} 个特殊/非名单身份（码不变）"
        )
    else:
        records, created = identities.ensure_codes(members)
        fresh = set(created)
        action = f"本次新发 {len(created)} 人；已有码保持不变"

    target = identities_path()
    if args.json:
        payload = {
            "file": str(target),
            "rotated": bool(args.rotate),
            "members": records,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"码文件：{target}")
    print(f"状态：{action}")
    if kept:
        print("保留不变（码未改动）：" + "、".join(sorted(kept)))
    print()
    print(f"{'姓名':<10}{'登录码':<12}备注")
    print("-" * 40)
    for item in members:
        key = str(item.get("key") or "")
        record = records.get(key)
        if not record:
            continue
        mark = "  ←新发" if key in fresh else ""
        print(f"{record['name']:<10}{identities.format_code(record['code']):<12}{mark}")
    print()
    print("发法：每个人的码单独发给本人，不要贴大群（贴了就等于大家都能当别人）。")
    print("补看：重跑本脚本即可（码是明文存在 data 里的）；怀疑泄漏：--rotate 重发队员码。")
    print("注意：--rotate 不改 admin/editor 的码；改 editor 码用 scripts/set-editor-code.py。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
