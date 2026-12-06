"""PR-7 测试公用件：环境隔离、临时账本、SSE 帧解析。

不引入 pytest：用例全是 unittest.TestCase。
    python -m unittest discover -s tests -t . -v
装了 pytest 也可以直接跑（它会收集 unittest 用例）。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

#: 与 backend/main.py 的 _QUESTION_WORDS 同口径。
#: test_kind_golden 里有一条「和 main 对齐」的守卫用例，表变了会红。
QUESTION_WORDS = (
    "多少", "几笔", "哪类", "最高", "排行", "预算", "超支",
    "趋势", "占比", "对比", "结余", "余额", "明细", "统计", "分析",
    "怎么", "如何", "怎样", "为什么", "为啥", "吗", "呢",
)


def looks_like_question(text: str) -> bool:
    """问号或账本疑问词 → 查账。与 main._looks_like_question 逐条一致。"""
    if "?" in text or "？" in text:
        return True
    return any(word in text for word in QUESTION_WORDS)


def parse_frames(frames) -> list[tuple[str, dict]]:
    """把 chat_events() yield 的字符串帧解析成 [(event, data), ...]。"""
    parsed: list[tuple[str, dict]] = []
    for raw in frames:
        event = None
        data = None
        for line in raw.splitlines():
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data = json.loads(line[len("data:"):].strip())
        if event is None:
            raise AssertionError(f"帧里没有 event 行：{raw!r}")
        parsed.append((event, data))
    return parsed


def event_names(frames) -> list[str]:
    return [event for event, _ in frames]


def payloads(frames, name: str) -> list[dict]:
    return [data for event, data in frames if event == name]


class FakeChatStore:
    """最小会话库替身，用来验证轮次累加，不依赖 PR-3 是否合入。"""

    def __init__(self) -> None:
        self.data: dict[str, list[dict]] = {}

    def context(self, session_id: str, turns: int = 6) -> list[dict]:
        rows = self.data.get(session_id, [])
        return list(rows[-turns:]) if turns else list(rows)

    def append(self, session_id: str, role: str, content: str,
               kind=None, payload=None) -> None:
        self.data.setdefault(session_id, []).append({
            "role": role, "content": content, "kind": kind, "payload": payload,
        })

    def list_sessions(self, limit: int = 200) -> list[str]:
        return list(self.data)[:limit]


class IsolatedCase(unittest.TestCase):
    """每个用例一套临时账本 + 强制关闭 AI，绝不碰 data/、不发真实网络请求。"""

    AI_ENV = {
        "AI_ENABLED": "0",
        "AI_MODE": "cloud",
        "AI_BASE_URL": "",
        "AI_API_KEY": "",
        "AI_MODEL": "",
        "AI_JSON_MODE": "0",
        "AI_RETRIES": "0",
        "AI_DEBUG": "0",
        "AI_VISION_BASE_URL": "",
        "AI_VISION_MODEL": "",
        "AI_VISION_API_KEY": "",
    }

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmp.name)

        from backend import db
        self._saved_db_path = db.DB_PATH
        db.DB_PATH = self.tmpdir / "data" / "ledger.db"
        db.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        db.init_db()

        self._env = mock.patch.dict(os.environ, self.AI_ENV, clear=False)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        from backend import db
        db.DB_PATH = self._saved_db_path
        self._tmp.cleanup()
