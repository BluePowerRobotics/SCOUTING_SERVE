"""_tmp_overflow.py —— 直接打 API，验证数值字段的 min/max 是否真的被服务端拦截。

on_field 必须带 match_label，否则先撞上「先选场次」的校验，测不到数值边界。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"

CASES = [
    ("auto_tips", 9, "on_field", "标签写 0–3，max=3"),
    ("auto_tips", -1, "on_field", "负数"),
    ("teleop_tips", 99, "on_field", "标签写 0–4，max=4"),
    ("speed_rating", 77, "on_field", "标签写 0–10，max=10"),
    ("teleop_score", 9999, "on_field", "max=500"),
    ("robot_weight_kg", 97, "off_field", "max=100，但真车不可能 97kg"),
]


def post(body: dict) -> tuple[int, object]:
    req = urllib.request.Request(
        BASE + "/api/responses",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw or b"null")
        except json.JSONDecodeError:
            return exc.code, raw.decode("utf-8", "replace")


for key, value, form_type, note in CASES:
    body = {
        "form_type": form_type,
        "team_key": "15343",
        "submitter": "越界探针",
        "payload": {key: value},
    }
    if form_type == "on_field":
        body["match_label"] = "Q-100"
    status, resp = post(body)
    verdict = "拦截" if status >= 400 else "!! 收下了"
    print(f"{key:<18} = {value:<6} -> HTTP {status} {verdict}   ({note})")
    if status >= 400:
        print(f"    {json.dumps(resp, ensure_ascii=False)[:220]}")
