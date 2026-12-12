"""把前端场地图内联进预设填写器，产出可离线双击打开的单文件 HTML。

用法（仓库根目录）：
    python scripts/build_preset_filler.py

输入：
    frontend/public/field.png         场地图（唯一图片来源）
    docs/presets/_template.html       模板（占位符 __FIELD_IMAGE__）
输出：
    docs/presets/预设填写器.html       直接发给队员，双击即可用
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "docs" / "presets" / "_template.html"
FIELD = ROOT / "frontend" / "public" / "field.png"
OUTPUT = ROOT / "docs" / "presets" / "预设填写器.html"
PLACEHOLDER = "__FIELD_IMAGE__"


def main() -> int:
    if not TEMPLATE.exists():
        print(f"缺少模板：{TEMPLATE}", file=sys.stderr)
        return 1
    if not FIELD.exists():
        print(f"缺少场地图：{FIELD}", file=sys.stderr)
        return 1

    template = TEMPLATE.read_text(encoding="utf-8")
    if PLACEHOLDER not in template:
        print(f"模板里没有占位符 {PLACEHOLDER}", file=sys.stderr)
        return 1

    encoded = base64.b64encode(FIELD.read_bytes()).decode("ascii")
    html = template.replace(PLACEHOLDER, f"data:image/png;base64,{encoded}")
    OUTPUT.write_text(html, encoding="utf-8")

    print(f"字段：{FIELD.name} {FIELD.stat().st_size} 字节")
    print(f"产出：{OUTPUT} {OUTPUT.stat().st_size} 字节")
    print(f"场地图内联为 base64：{len(encoded)} 字符")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
