"""_tmp_fields.py —— 打印 forms.json 里数值字段的 min/max 与标签，核对标签与校验是否一致。"""

import json
from pathlib import Path

forms = json.loads(
    (Path(__file__).resolve().parents[1] / "backend/config/forms.json").read_text(encoding="utf-8")
)["forms"]

for form_name, form_def in forms.items():
    print(f"== {form_name} ==")
    for field in form_def["fields"]:
        if field["type"] == "number":
            print(
                f"  {field['key']:<24} min={field.get('min')!s:<6} max={field.get('max')!s:<6} "
                f"unit={field.get('unit')!s:<6} label={field.get('label')}"
            )
