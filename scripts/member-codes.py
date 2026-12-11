"""生成/查看队员登录码（D-154）。

用法（在仓库根，或双击 ``deploy\\member-codes.bat``）：

    python scripts/member-codes.py            # 缺码补发 + 打印全表（已发的码不动）
    python scripts/member-codes.py --rotate   # 给所有队员重发新码（旧码立即失效）
    python scripts/member-codes.py --json     # 给别的脚本读

码存在 ``data/identities.json``（与数据库同目录、不进 git）；
队员登录后首页「我是」固定、提交人由服务端写死，所以码等于"这个人"。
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
from app.paths import identities_path, members_path  # noqa: E402


def load_members() -> list[dict]:
    try:
        data = json.loads(members_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"读不到队员名单：{members_path()}（{exc.__class__.__name__}）", file=sys.stderr)
        return []
    if isinstance(data, dict):
        data = data.get("members") or []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def main() -> int:
    parser = argparse.ArgumentParser(description="队员登录码：首次生成 / 查看 / 全部重发")
    parser.add_argument("--rotate", action="store_true", help="给所有队员重发新码（旧码立即失效）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（给脚本用）")
    args = parser.parse_args()

    members = load_members()
    if not members:
        return 1

    if args.rotate:
        records = identities.rotate_codes(members)
        fresh = {str(item.get("key") or "") for item in members}
        action = "已全部重发（旧码立刻失效，已登录的会最多再用 1 小时）"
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
    print("补看：重跑本脚本即可（码是明文存在 data 里的）；怀疑泄漏：--rotate 全部重发。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
