"""SSE 编排层 —— 归属组长。只编排，不做 HTTP 服务。

⚠️ 骨架：函数体全部待实现。契约见 v5·九 第 15 条（事件表）与第 20 条（health）。

职责边界：
  - 它保证事件顺序、把任何异常折成 notice + done
  - 它**不**拼账本 SQL（用 db.py）、**不**拼提示词（用 ai.py）、**不**开 HTTP 服务
  - 允许 import：ai / db / parser / chat_store
"""

from __future__ import annotations

from typing import Iterator

# ---- 事件名（10 个）：契约钉死，前端按名字分发，一个字母都不许改 ----
EVT_SESSION = "session"
EVT_STAGE = "stage"
EVT_PLAN = "plan"
EVT_TOOL_CALL = "tool_call"
EVT_TOOL_RESULT = "tool_result"
EVT_DRAFT = "draft"
EVT_DELTA = "delta"
EVT_NOTICE = "notice"
EVT_REPLACE = "replace"
EVT_DONE = "done"
# 注意：**不存在 error 事件**。任何错误都必须折成 notice + done。

# ---- notice.code 枚举 ----
NOTICE_GUARD = "guard"              # 模型答案含编造数字，已 replace
NOTICE_FALLBACK = "fallback"        # 走了静态兜底话术
NOTICE_DEGRADED = "degraded"        # AI 不可用 / 历史没写进去，功能仍可用
NOTICE_INTERRUPTED = "interrupted"  # 首包之后断了，不发 done

# ---- plan.by 枚举（决策 3「三档」之后的最终口径）----
BY_RULE_AMOUNT = "rule.amount"        # a 档：有金额且不是问句 → 直接记账草稿
BY_MODEL_PLAN = "model.plan"          # b 档：交给 ai.plan_chat 判
BY_FALLBACK = "fallback"              # c 档：模型不可用，规则兜底
BY_RULE_QUESTION = "rule.question"    # 只在 c 档兜底里用（不再参与正常路径）


def chat_events(question: str, session_id: str, month: str, *,
                looks_like_question) -> Iterator[str]:
    """SSE 帧生成器，yield 已格式化好的字符串帧（不是 dict）。

    固定顺序：session → stage* → plan → 分支事件* → done
      query 分支：plan → tool_call/tool_result* → delta* → done
      draft 分支：plan → draft → done
      chat  分支：plan → delta* → done
    铁律：
      - session 必须是第一个，done 必发且只发一次
      - 首包之后异常 → notice(interrupted)，**不发 done**
      - 事件永远不冒泡出本生成器（except 里自己折成 notice）
      - looks_like_question 由 main.py 传进来，词表只有 main.py 一份（v4 第 8 条）
    """
    raise NotImplementedError("TODO(组长)")


def health() -> dict:
    """第 20 条 + 双模型状态。

    {"ai": {"enabled", "mode", "configured", "model", "effective"},
     "sessions": int, "ledger": {"transactions": int}}
    **任何情况下都不许返回 api_key / base_url。**
    """
    raise NotImplementedError("TODO(组长)")


def _frame(event: str, data: dict) -> str:
    """拼一帧：'event: <名>\\ndata: <单行 JSON>\\n\\n'。

    data 里有换行必须转义（json.dumps 默认不转 \n 到字面量，注意 ensure_ascii 与换行处理）。
    前端按「空行」切帧，所以末尾必须有两个 \\n。
    """
    raise NotImplementedError("TODO(组长)")
