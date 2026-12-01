"""等 /api/health 就绪后打开浏览器（start.bat 用）。

start.bat 先用 start 拉起本脚本，再前台跑 uvicorn，所以不会阻塞服务启动。
"""

import sys
import time
import urllib.request
import webbrowser

base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
health = base + "/api/health"

for _ in range(30):
    try:
        with urllib.request.urlopen(health, timeout=1) as resp:
            if resp.status == 200:
                break
    except Exception:
        time.sleep(1)

webbrowser.open(base)
