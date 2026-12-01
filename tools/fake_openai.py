#!/usr/bin/env python3
"""假 OpenAI 兼容服务（owner: B，PR-7 测试基建）。

用途：
1. 顶替云端 / 本地模型，让 plan_chat / maybe_fill / compose_answer / chat_reply /
   ocr_receipt 在没有真 key 的情况下也能跑。
2. 注入失败（401/403/404/408/429/500/503、超时、非 JSON、空内容），
   复现 auto 模式的回落 + 冷却链路——真 key 造不出 429，这是它存在的理由。

启动：
    python tools/fake_openai.py --port 11500
    # 然后把 app 指过来（.env）：
    #   AI_BASE_URL=http://127.0.0.1:11500/v1
    #   AI_MODEL=fake-model
    #   AI_API_KEY=anything

测试控制（仅测试用，app 本身不会调）：
    POST /__control  {"mode": "429"}           # 之后每个请求都 429（持久）
    POST /__control  {"mode": "timeout"}       # 请求挂起，等客户端超时
    POST /__control  {"mode": "429", "next": 1}# 只让下一个请求 429，之后恢复 ok
    POST /__control  {"mode": "ok", "action": "query"}  # 强制意图判定结果
    POST /__control  {"mode": "ok", "content": "..."}   # 强制返回内容
    POST /__reset                              # 清空状态
    GET  /__state                              # 当前状态 + 最近一次请求（供断言）

主端点：
    POST /v1/chat/completions   （任何以 /chat/completions 结尾的路径都受理）

模式取值：
    ok 401 403 404 408 429 500 503
    timeout bad_json empty no_choices list_content echo
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

HTTP_MODES = {"401", "403", "404", "408", "429", "500", "503"}
OTHER_MODES = {"timeout", "bad_json", "empty", "no_choices", "list_content", "echo"}
VALID_MODES = {"ok"} | HTTP_MODES | OTHER_MODES

# 金额（数字 + 元/块）用于最简单的意图猜测
_AMOUNT_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:元|块)")
_QUERY_HINT = ("多少", "几", "哪", "花", "?", "？", "预算", "统计", "趋势")


class _State:
    """全局测试状态。ThreadingHTTPServer 下会被多线程访问，统一加锁。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.mode = "ok"
        self.delay = 0.0
        self.remaining = 0          # 0=持久；>0=只对接下来 N 个请求生效
        self.action = ""            # 强制 plan 的 action：query|record|chat
        self.content = ""           # 强制返回内容
        self.requests = 0
        self.last: dict | None = None
        self.history: list[dict] = []

    def set(self, data: dict) -> dict:
        with self.lock:
            if "mode" in data:
                m = str(data.get("mode") or "ok")
                self.mode = m if m in VALID_MODES else "ok"
            if "delay" in data:
                try:
                    self.delay = max(0.0, float(data.get("delay") or 0))
                except (TypeError, ValueError):
                    self.delay = 0.0
            if "next" in data:
                try:
                    self.remaining = max(0, int(data.get("next") or 0))
                except (TypeError, ValueError):
                    self.remaining = 0
            if "action" in data:
                self.action = str(data.get("action") or "")
            if "content" in data:
                self.content = str(data.get("content") or "")
            return self.snapshot()

    def reset(self) -> dict:
        with self.lock:
            self.mode = "ok"
            self.delay = 0.0
            self.remaining = 0
            self.action = ""
            self.content = ""
            self.requests = 0
            self.last = None
            self.history = []
            return self.snapshot()

    def take(self) -> dict:
        """取出本轮要用的行为；若设了 next，用一次就递减，减到 0 恢复 ok。"""
        with self.lock:
            mode = self.mode
            delay = self.delay
            action = self.action
            content = self.content
            if mode != "ok" and self.remaining > 0:
                self.remaining -= 1
                if self.remaining == 0:
                    self.mode = "ok"
            return {"mode": mode, "delay": delay, "action": action, "content": content}

    def record(self, entry: dict) -> None:
        with self.lock:
            self.requests += 1
            self.last = entry
            self.history.append(entry)
            del self.history[:-50]  # 只留最近 50 条

    def snapshot(self) -> dict:
        return {
            "mode": self.mode,
            "delay": self.delay,
            "remaining": self.remaining,
            "action": self.action,
            "content": self.content,
            "requests": self.requests,
            "last": self.last,
        }


STATE = _State()


def _system_text(messages: list) -> str:
    parts = []
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "system":
            c = m.get("content")
            if isinstance(c, str):
                parts.append(c)
    return "\n".join(parts)


def _last_user_text(messages: list) -> str:
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c
    return ""


def _guess_action(user: str) -> str:
    if _AMOUNT_RE.search(user) and not any(h in user for h in _QUERY_HINT):
        return "record"
    if any(h in user for h in _QUERY_HINT):
        return "query"
    return "chat"


def _content_for(payload: dict, action: str, override: str) -> str:
    """按 system 提示词判断是哪种任务，返回合法的 content 字符串。"""
    if override:
        return override

    messages = payload.get("messages") or []
    system = _system_text(messages)
    user = _last_user_text(messages)

    # 意图路由（CHAT_PLAN_TEMPLATE）
    if "意图路由" in system:
        return json.dumps({"action": action or _guess_action(user)}, ensure_ascii=False)

    # 解析兜底（SYSTEM_TEMPLATE）
    if "信息抽取器" in system:
        return json.dumps({
            "day": None,
            "amount_text": None,
            "type": "expense",
            "category": "其他",
            "merchant": "",
        }, ensure_ascii=False)

    # 小票识别（RECEIPT_SYSTEM_TEMPLATE）
    if "小票识别器" in system:
        return json.dumps({
            "merchant": "假云端超市",
            "date": None,
            "total": "18.50",
            "category": "购物",
            "type": "expense",
            "note": "假云端小票",
            "items": [{"name": "商品", "amount": "18.50"}],
        }, ensure_ascii=False)

    # 查账改写（ANSWER_SYSTEM_TEMPLATE，不许引入新数字）
    if "记账 App 的助手" in system:
        return "这段时间的账已经按规则算好了。"

    # 闲聊 / 其他
    return "好的，我明白了。"


def _openai_body(content: str) -> dict:
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "model": "fake-model",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": content},
             "finish_reason": "stop"}
        ],
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "FakeOpenAI/1.0"

    # 每请求一行，联调时能直接看到注入的状态码
    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        mode = getattr(self, "_mode", "")
        suffix = f" mode={mode}" if mode else ""
        print(f"[fake_openai] {self.command} {self.path} -> {code}{suffix}",
              file=sys.stderr, flush=True)

    # 连接异常（客户端超时断开等）不刷屏
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        pass

    # ------------------------------------------------------------ 响应工具
    def _send_json(self, code: int, obj: Any) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 客户端已超时断开（timeout 注入时常见）

    def _send_text(self, code: int, text: str, ctype: str = "text/plain; charset=utf-8") -> None:
        data = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            body = json.loads(raw.decode("utf-8", "replace"))
            return body if isinstance(body, dict) else {}
        except json.JSONDecodeError:
            return {}

    # ------------------------------------------------------------ 路由
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/__state", "/__status"):
            self._send_json(200, STATE.snapshot())
            return
        if path in ("/__health", "/health", "/"):
            self._send_json(200, {"ok": True})
            return
        self._send_json(404, {"detail": f"未知路径 {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/__control":
            self._send_json(200, {"ok": True, **STATE.set(self._read_json())})
            return
        if path == "/__reset":
            self._send_json(200, {"ok": True, **STATE.reset()})
            return
        if path.endswith("/chat/completions"):
            self._handle_completion()
            return
        self._send_json(404, {"detail": f"未知路径 {path}"})

    # ------------------------------------------------------------ 主端点
    def _handle_completion(self) -> None:
        payload = self._read_json()
        STATE.record({
            "path": self.path,
            "model": payload.get("model"),
            "has_auth": bool(self.headers.get("Authorization")),
            "messages": payload.get("messages"),
            "response_format": payload.get("response_format"),
        })

        behavior = STATE.take()
        mode = behavior["mode"]
        self._mode = mode
        delay = behavior["delay"]

        if mode == "timeout":
            # 挂起，等客户端 AI_TIMEOUT 超时；然后关连接
            import time
            time.sleep(delay if delay > 0 else 30.0)
            self._send_json(200, _openai_body("太晚了，客户端应该已经超时。"))
            return

        if mode in HTTP_MODES:
            code = int(mode)
            self._send_json(code, {"error": {
                "message": f"fake_openai 注入的 HTTP {code}",
                "type": "fake_failure",
                "code": code,
            }})
            return

        if mode == "bad_json":
            self._send_text(200, "this-is-not-json{", "application/json; charset=utf-8")
            return

        if mode == "empty":
            self._send_json(200, _openai_body(""))
            return

        if mode == "no_choices":
            self._send_json(200, {"id": "chatcmpl-fake", "object": "chat.completion"})
            return

        if mode == "list_content":
            self._send_json(200, {
                "choices": [{"index": 0, "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "列表形式的 content"}],
                }}],
            })
            return

        # ok / echo
        content = _content_for(payload, behavior["action"], behavior["content"])
        self._send_json(200, _openai_body(content))


def main() -> None:
    parser = argparse.ArgumentParser(description="假 OpenAI 兼容服务（PR-7 测试基建）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=11500)
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"fake_openai 监听 http://{args.host}:{args.port}/v1  "
          f"（控制：POST /__control, 状态：GET /__state）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
