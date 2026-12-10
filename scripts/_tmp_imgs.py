"""_tmp_imgs.py —— 数一数 /tactic 页面里真实渲染出来的 <img> 数量与地址。"""
from __future__ import annotations

import re
import subprocess
import tempfile

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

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
            "http://127.0.0.1:8000/tactic",
        ],
        capture_output=True,
        timeout=180,
    )
    dom = run.stdout.decode("utf-8", "replace")

print("img tags:", dom.count("<img"))
for match in re.finditer(r'<img[^>]*?src="([^"]+)"', dom):
    print(" ", match.group(1)[:120])
