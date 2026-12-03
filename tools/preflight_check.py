#!/usr/bin/env python3
"""演示前预检：一条命令过完 API / 会话 / 导出 / 小票错误码。

用法（服务已在 127.0.0.1:8000 启动）：
    python preflight_check.py            # 默认 AI_ENABLED=0 的口径
    python preflight_check.py --ai on    # 开了 AI 的口径（小票正常图应为 200）
    python preflight_check.py --base http://127.0.0.1:8001
只用标准库，不装依赖。
"""
import argparse
import base64
import json
import sys
import urllib.error
import urllib.request

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
BIG = b"\x89PNG\r\n\x1a\n" + b"\x00" * (5 * 1024 * 1024 + 16)

fails = []

def check(name, cond, detail=""):
    if not cond:
        fails.append(name)
    print(("[PASS] " if cond else "[FAIL] ") + name + (" | " + detail if detail else ""))

def req(base, method, path, body=None, raw=None, ctype=None, timeout=20):
    url = base.rstrip("/") + path
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"Content-Type": ctype} if ctype else ({"Content-Type": "application/json"} if body is not None else {})
    r = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type", "")

def upload(base, name, blob, ctype):
    boundary = "----preflight"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode() + blob + f"\r\n--{boundary}--\r\n".encode()
    return req(base, "POST", "/api/receipt", raw=body,
               ctype=f"multipart/form-data; boundary={boundary}")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--ai", choices=["on", "off"], default="off")
    args = ap.parse_args()
    base = args.base

    code, body, _ = req(base, "GET", "/api/health")
    health = json.loads(body or b"{}")
    check("健康检查 200", code == 200 and "ai" in health, json.dumps(health, ensure_ascii=False)[:120])

    code, body, _ = req(base, "GET", "/api/sessions")
    check("会话列表 200", code == 200 and isinstance(json.loads(body or b"{}").get("items"), list), f"HTTP {code}")

    code, body, _ = req(base, "POST", "/api/sessions", {})
    sid = json.loads(body or b"{}").get("id")
    check("新建会话 200", code == 200 and bool(sid), f"HTTP {code} id={sid}")

    code, body, _ = req(base, "GET", f"/api/sessions/{sid}")
    check("会话回放 200", code == 200 and "messages" in json.loads(body or b"{}"), f"HTTP {code}")

    code, _, _ = req(base, "DELETE", f"/api/sessions/{sid}")
    check("删除会话 200", code == 200, f"HTTP {code}")
    code, _, _ = req(base, "GET", f"/api/sessions/{sid}")
    check("删除后 404", code == 404, f"HTTP {code}")

    code, body, _ = req(base, "POST", "/api/parse", {"text": "午饭 25"})
    parsed = json.loads(body or b"{}")
    check("解析记账 200 且 2500 分", code == 200 and parsed.get("amount") == 2500, f"HTTP {code} amount={parsed.get('amount')}")

    code, body, _ = req(base, "POST", "/api/chat", {"question": "你好"})
    chat = json.loads(body or b"{}")
    check("闲聊 200 kind=chat", code == 200 and chat.get("kind") == "chat", f"HTTP {code} kind={chat.get('kind')}")

    code, body, _ = req(base, "POST", "/api/chat", {"question": "这个月花了多少"})
    query = json.loads(body or b"{}")
    check("查账 200 kind=query", code == 200 and query.get("kind") == "query", f"HTTP {code} kind={query.get('kind')}")

    code, body, ctype = req(base, "GET", "/api/export")
    text = body.decode("utf-8-sig", "replace")
    check("导出 CSV 200", code == 200 and "日期" in text, f"HTTP {code} type={ctype}")

    code, _, _ = upload(base, "a.txt", b"hello", "text/plain")
    check("小票非图片 400", code == 400, f"HTTP {code}")
    code, _, _ = upload(base, "e.png", b"", "image/png")
    check("小票空文件 400", code == 400, f"HTTP {code}")
    code, _, _ = upload(base, "b.png", BIG, "image/png")
    check("小票 >5MB 400", code == 400, f"HTTP {code}")
    code, body, _ = upload(base, "ok.png", PNG, "image/png")
    if args.ai == "on":
        check("小票正常图 200", code == 200, f"HTTP {code} {body[:80]}")
    else:
        check("AI 关闭小票 503", code == 503, f"HTTP {code} {body[:80]}")

    code, body, _ = req(base, "GET", "/api/ai/mode")
    text = body.decode("utf-8", "replace")
    leaked = [s for s in ("api_key", "base_url", "11500") if s in text]
    check("ai/mode 不泄露凭据", code == 200 and not leaked, f"HTTP {code} leaked={leaked}")

    print("\n失败项:", fails if fails else "无")
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
