"""chat_store 真实会话库测试（不是 FakeChatStore）。

锁死 contract.py v5 九 / 第 16~19 条的落库行为：
  - 只建 data/sessions.db，绝不碰 ledger.db；
  - new_session / ensure_session 的 id 规则；
  - append 写失败静默，不影响调用方；
  - 标题取第一条用户消息前 20 字；
  - session_detail 的 payload 复原与坏 JSON 兜底；
  - list_sessions 的排序与轮数统计；
  - delete_session 连消息一起删。

每个用例一套临时库，DB_PATH 指到 TemporaryDirectory，不碰仓库 data/。
"""

import re
import sqlite3
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import chat_store, db  # noqa: E402
from tests._helpers import IsolatedCase  # noqa: E402

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
SID_RE = re.compile(r"^[0-9a-f]{12}$")


class ChatStoreCase(IsolatedCase):
    """在 IsolatedCase 的临时目录上，再把 sessions.db 也指进来。"""

    def setUp(self):
        super().setUp()
        self._saved_sessions = chat_store.DB_PATH
        chat_store.DB_PATH = self.tmpdir / "chatdata" / "sessions.db"
        chat_store.init_sessions()

    def tearDown(self):
        chat_store.DB_PATH = self._saved_sessions
        super().tearDown()

    @contextmanager
    def raw(self):
        conn = sqlite3.connect(chat_store.DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def count(self, table):
        with self.raw() as conn:
            return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


class InitTests(ChatStoreCase):
    def test_init_is_idempotent(self):
        chat_store.init_sessions()
        chat_store.init_sessions()
        with self.raw() as conn:
            names = {r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        # AUTOINCREMENT 会自动建 sqlite_sequence，属 SQLite 内部表。
        self.assertTrue({"sessions", "messages"} <= names, names)

    def test_only_sessions_db_is_created(self):
        chat_store.new_session()
        files = sorted(p.name for p in (self.tmpdir / "chatdata").glob("*.db"))
        self.assertEqual(["sessions.db"], files)


class NewSessionTests(ChatStoreCase):
    def test_new_session_shape(self):
        sid = chat_store.new_session()
        self.assertTrue(SID_RE.match(sid), sid)
        rows = chat_store.list_sessions()
        self.assertEqual(1, len(rows))
        self.assertEqual("新对话", rows[0]["title"])
        self.assertEqual(0, rows[0]["turns"])
        self.assertTrue(TS_RE.match(rows[0]["created_at"]))
        self.assertEqual([], chat_store.session_detail(sid)["messages"])

    def test_ensure_session_creates_then_reuses(self):
        sid = chat_store.ensure_session("abc_123")
        self.assertEqual("abc_123", sid)
        first = chat_store.session_detail(sid)
        self.assertIsNotNone(first)
        again = chat_store.ensure_session("abc_123")
        self.assertEqual(sid, again)
        self.assertEqual(first["created_at"], chat_store.session_detail(sid)["created_at"])
        self.assertEqual(1, self.count("sessions"))

    def test_ensure_session_rejects_bad_ids(self):
        for bad in ("../../etc/passwd", "x" * 33, "", "带中文", None, 123):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    chat_store.ensure_session(bad)

    def test_ensure_session_accepts_32_char_boundary(self):
        sid = "x" * 32
        self.assertEqual(sid, chat_store.ensure_session(sid))
        with self.assertRaises(ValueError):
            chat_store.ensure_session("x" * 33)


class AppendTests(ChatStoreCase):
    def test_two_rounds_detail(self):
        sid = chat_store.new_session()
        payload = {"understood": {"amount": True}, "data": {"amount": 2500, "count": 1}}
        chat_store.append(sid, "user", "午饭 25", "query")
        chat_store.append(sid, "assistant", "这个月餐饮 25 元", "query", payload)
        chat_store.append(sid, "user", "晚饭 30", "query")
        chat_store.append(sid, "assistant", "合计 55 元", "query", payload)

        detail = chat_store.session_detail(sid)
        self.assertEqual(4, len(detail["messages"]))
        self.assertEqual(["user", "assistant", "user", "assistant"],
                         [m["role"] for m in detail["messages"]])
        self.assertEqual(["query"] * 4, [m["kind"] for m in detail["messages"]])
        self.assertEqual(payload, detail["messages"][1]["payload"])
        self.assertIsNone(detail["messages"][0]["payload"])
        for m in detail["messages"]:
            self.assertTrue(TS_RE.match(m["at"]), m["at"])

    def test_title_is_first_user_message_truncated(self):
        sid = chat_store.new_session()
        chat_store.append(sid, "user", "午饭 25", "chat")
        self.assertEqual("午饭 25", chat_store.session_detail(sid)["title"])
        chat_store.append(sid, "user", "晚饭 30", "chat")
        self.assertEqual("午饭 25", chat_store.session_detail(sid)["title"])

        long_sid = chat_store.new_session()
        chat_store.append(long_sid, "user", "一" * 30, "chat")
        self.assertEqual("一" * 20, chat_store.session_detail(long_sid)["title"])

    def test_append_tolerates_missing_and_unserializable_payload(self):
        sid = chat_store.new_session()
        chat_store.append(sid, "user", "你好", "chat", None)
        chat_store.append(sid, "assistant", "你好", "chat", {"bad": object()})
        detail = chat_store.session_detail(sid)
        self.assertIsNone(detail["messages"][0]["payload"])
        self.assertIsNone(detail["messages"][1]["payload"])

    def test_append_with_invalid_id_is_silent(self):
        chat_store.append("../../etc/passwd", "user", "x", "chat")
        self.assertEqual([], chat_store.list_sessions())
        self.assertEqual(0, self.count("messages"))

    def test_append_updates_updated_at(self):
        sid = chat_store.new_session()
        before = chat_store.session_detail(sid)["updated_at"]
        with self.raw() as conn:
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?",
                         ("2000-01-01 00:00:00", sid))
            conn.commit()
        chat_store.append(sid, "user", "你好", "chat")
        self.assertNotEqual("2000-01-01 00:00:00",
                            chat_store.session_detail(sid)["updated_at"])
        self.assertTrue(TS_RE.match(before))


class ContextTests(ChatStoreCase):
    def test_context_returns_last_turns_in_order(self):
        sid = chat_store.new_session()
        for i in range(1, 9):
            chat_store.append(sid, "user", f"u{i}", "chat")
            chat_store.append(sid, "assistant", f"a{i}", "chat")
        rows = chat_store.context(sid, turns=6)
        self.assertEqual(12, len(rows))
        self.assertEqual("u3", rows[0]["text"])
        self.assertEqual("a8", rows[-1]["text"])
        self.assertEqual(["role", "text"], list(rows[0].keys()))

    def test_context_invalid_or_unknown_is_empty(self):
        self.assertEqual([], chat_store.context("../../etc/passwd"))
        self.assertEqual([], chat_store.context("nobody"))

    def test_context_default_turns(self):
        sid = chat_store.new_session()
        for i in range(1, 9):
            chat_store.append(sid, "user", f"u{i}", "chat")
            chat_store.append(sid, "assistant", f"a{i}", "chat")
        self.assertEqual(12, len(chat_store.context(sid)))


class ListTests(ChatStoreCase):
    def test_order_by_updated_at_and_turn_count(self):
        s1 = chat_store.ensure_session("s1")
        s2 = chat_store.ensure_session("s2")
        chat_store.append(s1, "user", "一", "chat")
        chat_store.append(s1, "assistant", "二", "chat")
        chat_store.append(s1, "user", "三", "chat")
        with self.raw() as conn:
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?",
                         ("2026-01-01 00:00:00", s1))
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?",
                         ("2026-02-01 00:00:00", s2))
            conn.commit()
        rows = chat_store.list_sessions()
        self.assertEqual([s2, s1], [r["id"] for r in rows])
        self.assertEqual([0, 2], [r["turns"] for r in rows])

    def test_limit_is_clamped(self):
        for i in range(3):
            chat_store.new_session()
        self.assertEqual(1, len(chat_store.list_sessions(limit=0)))
        self.assertEqual(3, len(chat_store.list_sessions(limit=999)))


class DetailTests(ChatStoreCase):
    def test_unknown_and_invalid_ids_return_none(self):
        self.assertIsNone(chat_store.session_detail("nobody"))
        self.assertIsNone(chat_store.session_detail("../../etc/passwd"))
        self.assertIsNone(chat_store.session_detail(None))

    def test_bad_payload_json_becomes_none(self):
        sid = chat_store.new_session()
        chat_store.append(sid, "assistant", "坏的", "query", {"ok": 1})
        with self.raw() as conn:
            conn.execute("UPDATE messages SET payload = ? WHERE session_id = ?",
                         ("{not-json", sid))
            conn.commit()
        detail = chat_store.session_detail(sid)
        self.assertIsNone(detail["messages"][0]["payload"])


class DeleteTests(ChatStoreCase):
    def test_delete_removes_session_and_messages(self):
        sid = chat_store.new_session()
        chat_store.append(sid, "user", "你好", "chat")
        chat_store.append(sid, "assistant", "你好", "chat")
        self.assertTrue(chat_store.delete_session(sid))
        self.assertIsNone(chat_store.session_detail(sid))
        self.assertEqual(0, self.count("sessions"))
        self.assertEqual(0, self.count("messages"))

    def test_delete_missing_or_invalid_returns_false(self):
        self.assertFalse(chat_store.delete_session("nobody"))
        self.assertFalse(chat_store.delete_session("../../etc/passwd"))
        self.assertFalse(chat_store.delete_session(None))


class LedgerIsolationTests(ChatStoreCase):
    def test_chat_ops_do_not_touch_ledger(self):
        # IsolatedCase 已把账本指到 tmpdir/data/ledger.db 并建表。
        db.add_row("2026-12-01", 2500, "expense", "餐饮", "", "午饭")

        def ledger_snapshot():
            conn = sqlite3.connect(db.DB_PATH)
            try:
                n = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
                return n, Path(db.DB_PATH).read_bytes()
            finally:
                conn.close()

        before = ledger_snapshot()
        sid = chat_store.new_session()
        chat_store.append(sid, "user", "你好", "chat")
        chat_store.append(sid, "assistant", "你好", "chat")
        chat_store.context(sid)
        chat_store.list_sessions()
        chat_store.session_detail(sid)
        chat_store.delete_session(sid)
        after = ledger_snapshot()

        self.assertEqual(before[0], after[0])
        self.assertEqual(before[1], after[1])
        self.assertNotEqual(Path(chat_store.DB_PATH), Path(db.DB_PATH))


if __name__ == "__main__":
    unittest.main()
