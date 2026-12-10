"""_tmp_dom.py —— 把某个页面的可见文本 dump 出来（可读性人眼检查用）。

用法：
    python scripts/_tmp_dom.py /tactic
    python scripts/_tmp_dom.py "/responses?team_key=15343"
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

path = sys.argv[1] if len(sys.argv) > 1 else "/tactic"
url = path if path.startswith("http") else "http://127.0.0.1:8000" + path

with tempfile.TemporaryDirectory() as profile:
    run = subprocess.run(
        [
            EDGE,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--no-first-run",
            f"--user-data-dir={profile}",
            "--virtual-time-budget=15000",
            "--dump-dom",
            url,
        ],
        capture_output=True,
        timeout=180,
    )
    dom = run.stdout.decode("utf-8", "replace")

body = re.sub(r"<script.*?</script>", " ", dom, flags=re.S | re.I)
body = re.sub(r"<style.*?</style>", " ", body, flags=re.S | re.I)
body = re.sub(r"<[^>]+>", "\n", body)
lines = [line.strip() for line in body.split("\n") if line.strip()]
print(f"[{url}] 文本 {sum(len(x) for x in lines)} 字，{len(lines)} 行")
print("-" * 60)
print("\n".join(lines))
