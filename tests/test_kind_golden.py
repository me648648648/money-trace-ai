"""三档判定黄金集：`chat_stream.kind_of`。

a 档 = rule.amount   有金额且不是问句
b 档 = model.plan    交给 ai.plan_chat
c 档 = rule.question / fallback   模型不可用时规则兜底

黄金句的口径来自契约 B-1/B-4，重点是两条反例：
  - 「预算 500 够吗」有金额，但整句是问句，**不许**被 a 档吞掉；
  - c 档绝不默认查账，没有问号/疑问词就判闲聊。
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import ai, chat_stream  # noqa: E402
from tests._helpers import IsolatedCase, looks_like_question  # noqa: E402

MONTH = "2026-11"


def _plan(action, seen=None):
    """假的 ai.plan_chat：固定返回 action，可选记录调用参数。"""
    def fake(question, context):
        if seen is not None:
            seen.append({"question": question, "context": context})
        return {"action": action}
    return fake


def _kind(question, plan=None):
    with mock.patch.object(ai, "plan_chat", plan):
        return chat_stream.kind_of(question, MONTH, looks_like_question)


class A档RuleAmount(IsolatedCase):
    """有金额、不是问句 → 直接记账草稿，模型不该被调用。"""

    CASES = ("午饭 25", "打车 30", "100", "工资到账 8000")

    def test_amount_without_question_is_draft(self):
        for text in self.CASES:
            with self.subTest(text=text):
                seen = []
                result = _kind(text, _plan("chat", seen))
                self.assertEqual(result, ("draft", "rule.amount"))
                self.assertEqual(seen, [], "a 档不该调用模型")

    def test_budget_question_must_not_be_draft(self):
        # 「预算 500 够吗」里 500 会被 parse_text 认成金额，但整句是问句。
        # 这是 B1.1 点名的真实 bug，回归守卫。
        seen = []
        result = _kind("预算 500 够吗", _plan("query", seen))
        self.assertEqual(result, ("query", "model.plan"))
        self.assertEqual(len(seen), 1)

    def test_advice_question_with_amount_is_not_draft(self):
        # 组员实测：句子含金额但不是记账（「…五万收入…怎么存钱」），
        # 不能被 a 档吞成草稿（否则生成一笔假流水）。应交给模型判断。
        seen = []
        result = _kind("我要买一辆比亚迪每个月五万收入我可以怎么存钱", _plan("chat", seen))
        self.assertEqual(result, ("chat", "model.plan"))
        self.assertEqual(len(seen), 1, "应交给模型，而不是直接出草稿")


class B档ModelPlan(IsolatedCase):
    """没有确定的金额信号 → 交给模型路由。"""

    CASES = (
        ("预算 500 够吗", "query", "query"),
        ("今天几号了？", "chat", "chat"),
        ("吃了顿饭", "record", "draft"),
        ("我是不是该省点钱了", "query", "query"),
        ("支付宝账单能不能导入", "chat", "chat"),
    )

    def test_model_action_is_used(self):
        for text, action, expected_kind in self.CASES:
            with self.subTest(text=text, action=action):
                self.assertEqual(
                    _kind(text, _plan(action)),
                    (expected_kind, "model.plan"),
                )

    def test_context_carries_no_money(self):
        # B4：模型只拿 month / categories / has_budget，金额和流水不许出去。
        seen = []
        _kind("支付宝账单能不能导入", _plan("chat", seen))
        self.assertEqual(len(seen), 1)
        context = seen[0]["context"]
        self.assertEqual(set(context), {"month", "categories", "has_budget"})
        self.assertEqual(context["month"], MONTH)
        self.assertNotIn("amount", context)

    def test_unknown_action_falls_to_c(self):
        self.assertEqual(
            _kind("支付宝账单能不能导入", _plan("delete")),
            ("chat", "fallback"),
        )
        self.assertEqual(
            _kind("这个月吃饭花了多少", _plan("delete")),
            ("query", "rule.question"),
        )

    def test_model_exception_falls_to_c(self):
        def boom(question, context):
            raise RuntimeError("模型超时")

        self.assertEqual(
            _kind("这个月吃饭花了多少", boom),
            ("query", "rule.question"),
        )
        self.assertEqual(
            _kind("帮我记一下午饭", boom),
            ("chat", "fallback"),
        )


class C档RuleFallback(IsolatedCase):
    """模型不可用：有疑问信号才查账，否则闲聊。"""

    QUESTION_CASES = ("这个月吃饭花了多少", "今天几号了？", "打车花了多少")
    CHAT_CASES = ("帮我记一下午饭", "我是不是该省点钱了")

    def test_without_plan_function(self):
        for text in self.QUESTION_CASES:
            with self.subTest(text=text):
                self.assertEqual(
                    _kind(text, None),
                    ("query", "rule.question"),
                )
        for text in self.CHAT_CASES:
            with self.subTest(text=text):
                self.assertEqual(
                    _kind(text, None),
                    ("chat", "fallback"),
                )

    def test_real_ai_disabled_goes_to_c(self):
        # 不 monkeypatch：AI_ENABLED=0 时 ai.plan_chat 自己会 raise AIError，
        # kind_of 必须把它折成 c 档，而不是让异常冒出去。
        self.assertEqual(
            chat_stream.kind_of("这个月吃饭花了多少", MONTH, looks_like_question),
            ("query", "rule.question"),
        )
        self.assertEqual(
            chat_stream.kind_of("帮我记一下午饭", MONTH, looks_like_question),
            ("chat", "fallback"),
        )


class QuestionTableDrift(IsolatedCase):
    """测试里的问句词表必须和 main.py 那份一致，防止两套口径。"""

    SENTENCES = (
        "预算 500 够吗", "今天几号了？", "这个月吃饭花了多少",
        "支付宝账单能不能导入", "帮我记一下午饭", "查看明细",
    )

    def test_matches_main(self):
        try:
            from backend import main
        except Exception as exc:  # fastapi 没装就跳过，不把依赖问题算成失败
            self.skipTest(f"backend.main 不可用：{exc}")
        for text in self.SENTENCES:
            with self.subTest(text=text):
                self.assertEqual(
                    looks_like_question(text),
                    main._is_question_form(text),
                )


if __name__ == "__main__":
    unittest.main()
