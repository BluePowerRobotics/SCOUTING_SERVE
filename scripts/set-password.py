"""设置/重置赛场情报系统的登录口令（D-122 / A1）。

用法：双击 ``deploy\\set-password.bat``，或在本目录的上一级运行
``python scripts\\set-password.py``。

口令只以 scrypt 派生值保存在 ``data\\auth.json``（不入库、不进 git），
明文不落盘、不进日志、不出现在命令行历史里（用 getpass 隐藏输入）。
改完立即生效，不需要重启服务；已登录设备的旧令牌最多 1 小时后失效。
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.core.auth import MIN_PASSWORD_LEN, write_password_hash  # noqa: E402
from app.paths import auth_path, ensure_runtime_dirs  # noqa: E402


def main() -> int:
    print("=== 设置赛场情报系统登录口令 ===")
    print(f"要求：至少 {MIN_PASSWORD_LEN} 个字符；用一句队内好记、外人猜不到的，")
    print("      例如「我们的机器人最棒」——别用 1234、队名、校名。")
    print()

    first = getpass.getpass("输入新口令：").strip()
    if len(first) < MIN_PASSWORD_LEN:
        print(f"[错误] 口令太短，至少 {MIN_PASSWORD_LEN} 个字符。")
        return 1
    if len(first) > 128:
        print("[错误] 口令太长，请控制在 128 个字符以内。")
        return 1

    second = getpass.getpass("再输入一次：").strip()
    if first != second:
        print("[错误] 两次输入不一致，未做任何修改。")
        return 1

    ensure_runtime_dirs()
    path = auth_path()
    write_password_hash(first, path)
    print()
    print(f"[完成] 口令已写入：{path}")
    print("当前已登录的手机/电脑会在 1 小时内陆续需要重新登录。")
    print("把这个口令发到队内群里即可（口令本身就是账号，不再单独发账号）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
