"""SSE 直调：不经过 HTTP，直接消费 `chat_stream.chat_events()`。

锁死契约第 15 条的事件顺序与降级口径：
  - session 必须是第一帧，done 必发且只发一次；
  - query / draft / chat 三个分支各自的事件序列；
  - 首包之后断流 → notice(interrupted)，**不发 done**；
  - 模型答案数字对不上 → notice(guard) + replace，绝不把编造数字给前端；
  - draft 认不出金额 → done.kind 降级成 chat（B4.10-2）。
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import ai, chat_store, chat_stream, db  # noqa: E402
from tests._helpers import (  # noqa: E402
    FakeChatStore,
    IsolatedCase,
    event_names,
    looks_like_question,
    parse_frames,
    payloads,
)

MONTH = "2026-11"
QUERY = "吃饭花了多少"


class SseCase(IsolatedCase):
    def collect(self, question, *, month=MONTH, session_id="s-test"):
        return parse_frames(chat_stream.chat_events(
            question, session_id, month,
            looks_like_question=looks_like_question,
        ))

    def seed_november(self):
        db.add_row("2026-11-05", 2500, "expense", "餐饮", "", "午饭")
        db.add_row("2026-11-06", 1500, "expense", "餐饮", "", "晚饭")

    def assert_done_once(self, frames, kind):
        self.assertEqual(event_names(frames).count("done"), 1)
        done = payloads(frames, "done")[0]
        self.assertEqual(done["kind"], kind, done)
        self.assertIsInstance(done["round"], int)
        self.assertIsInstance(done["ms"], int)
        return done


class QueryBranch(SseCase):
    def test_rule_answer_emits_degraded_notice(self):
        frames = self.collect(QUERY)
        self.assertEqual(
            event_names(frames),
            ["session", "stage", "plan", "tool_call", "tool_result", "notice", "done"],
        )
        plan = payloads(frames, "plan")[0]
        self.assertEqual(plan, {"kind": "query", "by": "rule.question", "tool": "sum"})
        self.assertEqual(payloads(frames, "notice")[0]["code"], "degraded")
        done = self.assert_done_once(frames, "query")
        self.assertIn("answer", done["result"])
        self.assertIn("understood", done["result"])
        self.assertIn("data", done["result"])

    def test_query_uses_ledger_numbers(self):
        self.seed_november()
        frames = self.collect(QUERY)
        tool_result = payloads(frames, "tool_result")[0]
        self.assertEqual(tool_result["data"], {"amount": 4000, "count": 2})
        self.assertEqual(tool_result["label"], "餐饮")
        self.assertEqual(tool_result["summary"], "共 40.00 元，2 笔")

        done = self.assert_done_once(frames, "query")
        self.assertIn("40.00", done["result"]["answer"])
        self.assertIn("2 笔", done["result"]["answer"])
        self.assertEqual(done["result"]["understood"]["from"], "2026-11-01")
        self.assertEqual(done["result"]["understood"]["to"], "2026-11-30")

    def test_safe_model_rewrite_streams_delta(self):
        self.seed_november()

        def fake_compose(question, parsed, data, fallback, **kwargs):
            # 护栏只放行 fallback 里的金额/笔数，复述日期会被当成新数字；
            # 这里模拟一句合法的改写，数字与规则答案完全一致。
            return "这段时间餐饮一共 40.00 元，2 笔，都是正常开销。"

        with mock.patch.object(ai, "compose_answer", fake_compose):
            frames = self.collect(QUERY)

        self.assertEqual(
            event_names(frames),
            ["session", "stage", "plan", "tool_call", "tool_result", "delta", "done"],
        )
        delta = payloads(frames, "delta")[0]["text"]
        self.assertEqual(delta, "这段时间餐饮一共 40.00 元，2 笔，都是正常开销。")
        done = self.assert_done_once(frames, "query")
        self.assertEqual(done["result"]["answer"], delta)

    def test_fabricated_number_is_guarded(self):
        self.seed_november()

        def fake_compose(question, parsed, data, fallback, **kwargs):
            return "一共 999999 元。"

        with mock.patch.object(ai, "compose_answer", fake_compose):
            frames = self.collect(QUERY)

        self.assertEqual(
            event_names(frames),
            ["session", "stage", "plan", "tool_call", "tool_result",
             "notice", "replace", "done"],
        )
        notice = payloads(frames, "notice")[0]
        self.assertEqual(notice["code"], "guard")
        replace = payloads(frames, "replace")[0]["answer"]
        self.assertIn("40.00", replace)
        self.assertNotIn("999999", replace)

        done = self.assert_done_once(frames, "query")
        self.assertEqual(done["result"]["answer"], replace)
        self.assertNotIn("999999", done["result"]["answer"])

    def test_result_ranking_shape(self):
        self.seed_november()
        frames = self.collect("支出排行", month=MONTH)
        plan = payloads(frames, "plan")[0]
        self.assertEqual(plan["tool"], "ranking")
        tool_result = payloads(frames, "tool_result")[0]
        self.assertIn("items", tool_result["data"])
        self.assertEqual(tool_result["data"]["items"][0]["category"], "餐饮")


class DraftBranch(SseCase):
    def test_multiple_items_in_one_sentence(self):
        frames = self.collect("午饭25，打车18，书45")
        self.assertEqual(
            event_names(frames),
            ["session", "stage", "plan", "draft", "done"],
        )
        plan = payloads(frames, "plan")[0]
        self.assertEqual(plan["kind"], "draft")
        self.assertEqual(plan["by"], "rule.amount")

        draft = payloads(frames, "draft")[0]
        self.assertEqual(len(draft["items"]), 3)
        self.assertEqual(draft["total_amount"], 8800)  # 2500 + 1800 + 4500

        done = self.assert_done_once(frames, "draft")
        self.assertEqual(len(done["drafts"]), 3)
        self.assertEqual(sum(item["amount"] for item in done["drafts"]), 8800)

    def test_no_amount_degrades_to_chat(self):
        # 模型说这是记账，但句子里认不出金额：plan=draft，done 必须改 chat。
        with mock.patch.object(ai, "plan_chat", lambda q, c: {"action": "record"}):
            frames = self.collect("吃了顿饭")

        self.assertEqual(
            event_names(frames),
            ["session", "stage", "plan", "notice", "done"],
        )
        plan = payloads(frames, "plan")[0]
        self.assertEqual(plan["kind"], "draft")
        self.assertEqual(plan["by"], "model.plan")

        notice = payloads(frames, "notice")[0]
        self.assertEqual(notice["code"], "degraded")
        self.assertEqual(notice["text"], chat_stream.DRAFT_NO_AMOUNT)

        done = self.assert_done_once(frames, "chat")
        self.assertEqual(done["result"], {"answer": chat_stream.DRAFT_NO_AMOUNT})
        self.assertNotIn("drafts", done)


class ChatBranch(SseCase):
    def test_stream_missing_uses_static_fallback(self):
        frames = self.collect("帮我记一下午饭")
        self.assertEqual(
            event_names(frames),
            ["session", "stage", "plan", "notice", "done"],
        )
        plan = payloads(frames, "plan")[0]
        self.assertEqual(plan, {"kind": "chat", "by": "fallback", "tool": None})
        self.assertEqual(payloads(frames, "notice")[0]["code"], "degraded")

        done = self.assert_done_once(frames, "chat")
        self.assertEqual(done["result"], {"answer": chat_stream.CHAT_FALLBACK})

    def test_stream_pieces_become_deltas(self):
        def fake_stream(question, history):
            yield "你好"
            yield "，我在"

        with mock.patch.object(ai, "chat_reply_stream", fake_stream, create=True):
            frames = self.collect("帮我记一下午饭")

        self.assertEqual(
            event_names(frames),
            ["session", "stage", "plan", "delta", "delta", "done"],
        )
        self.assertEqual(
            [p["text"] for p in payloads(frames, "delta")],
            ["你好", "，我在"],
        )
        done = self.assert_done_once(frames, "chat")
        self.assertEqual(done["result"], {"answer": "你好，我在"})

    def test_interruption_after_first_packet_has_no_done(self):
        def broken_stream(question, history):
            yield "部分回答"
            yield ""  # 契约约定的中断信号

        with mock.patch.object(ai, "chat_reply_stream", broken_stream, create=True):
            frames = self.collect("帮我记一下午饭")

        self.assertEqual(
            event_names(frames),
            ["session", "stage", "plan", "delta", "notice"],
        )
        self.assertEqual(payloads(frames, "notice")[0]["code"], "interrupted")
        self.assertEqual(event_names(frames).count("done"), 0)
        self.assertEqual(payloads(frames, "delta")[0]["text"], "部分回答")

    def test_round_increments_when_history_store_works(self):
        store = FakeChatStore()
        with mock.patch.object(chat_store, "context", store.context), \
                mock.patch.object(chat_store, "append", store.append), \
                mock.patch.object(chat_store, "list_sessions", store.list_sessions):
            first = self.collect("帮我记一下午饭", session_id="s-round")
            second = self.collect("帮我记一下午饭", session_id="s-round")

        self.assertEqual(payloads(first, "session")[0]["round"], 1)
        self.assertEqual(payloads(second, "session")[0]["round"], 2)
        self.assertEqual(len(store.data["s-round"]), 4)  # 两轮 × (user + assistant)


class FrameFormat(unittest.TestCase):
    def test_frames_are_single_line_sse(self):
        from backend import chat_stream as cs
        raw = cs._frame("notice", {"code": "degraded", "text": "第一行\n第二行"})
        self.assertTrue(raw.endswith("\n\n"), raw)
        lines = raw.rstrip("\n").split("\n")
        self.assertEqual(len(lines), 2, lines)  # 换行被 json 转义，不会破帧
        self.assertTrue(lines[0].startswith("event: "), lines)
        self.assertTrue(lines[1].startswith("data: "), lines)


if __name__ == "__main__":
    unittest.main()
