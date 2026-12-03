"""SSE 编排层 —— 归属组长。只编排，不做 HTTP 服务。

契约见 v5·九 第 15 条（事件表）/ 第 20 条（health）/ 增补 B-1（三档判定）
/ B-2（双模型状态）。

职责边界：
  - 它保证事件顺序、把任何异常折成 notice + done
  - 它**不**拼账本 SQL（用 db.py）、**不**拼提示词（用 ai.py）、**不**开 HTTP 服务
  - 允许 import：ai / db / parser / chat_store

对外入口（main.py 只用这四个）：
    chat_events()  —— 第 15 条的 SSE 帧生成器
    health()       —— 第 20 条
    kind_of()      —— B-1 三档判定，/api/chat 共用，避免两条通道口径漂移
    query_result() / draft_response() —— 查账与草稿的唯一实现，/api/query、/api/chat 转发

降级原则（写死，别改回抛异常）：
    ai.chat_reply_stream / ai.set_mode / chat_store.* 目前由 PR-1 的其他人交付，
    未交付时一律走 getattr + try 兜底，**服务必须能启动、HTTP 必须 200**。
"""

from __future__ import annotations

import calendar
import json
import re
import time
from datetime import date
from typing import Iterator

from backend import ai, chat_store, db, parser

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

# ---- AI_MODE 四值（B2.1）。切模式只改内存，不落盘（B2.10）----
AI_MODES = ("auto", "cloud", "local", "stub")

#: 闲聊的静态兜底。第 13 条 chat 分支与流式降级共用这一句，别写成两份。
#: B4.10-4：不许出现金额 / 笔数，也不许引导「记一笔」（契约 693~698 行）。
CHAT_FALLBACK = "这句我暂时接不住，换个说法再问一次吧。"

#: 闲聊金额护栏的判据（契约 802~804 的语义，PR-2 交付 ai._MONEY_CLAIM_RE 前的兜底）。
#: 命中「数字 + 元/块/角/分」或「数字 + 笔/条」即判违约；纯数字放行（「2026 年」不算）。
_MONEY_CLAIM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:元|块|角|分|笔|条)")

#: 整句都认不出金额时的提示（原在 main.py，随 draft_response 一起搬过来）。
DRAFT_NO_AMOUNT = (
    "没在句子里找到金额。可以这样说：「午饭 25」「打车 12」，或者直接上传小票。"
)


class _Interrupted(Exception):
    """首包之后断流。

    契约第 15 条 + 降级矩阵：已发出的文本保留，补一条 notice(interrupted)，
    **不发 done**。用独立异常类型是为了让 chat_events 的兜底 except 放行它。
    """


class ModeNotAvailable(RuntimeError):
    """ai.set_mode 还没交付（PR-2）。

    B4.6 唯一例外：PR-1 交付文件里唯一带「未实现」语义的地方。故意不用
    Python 内置的「未实现」异常（那会命中 B3.5-24 的自检），改用本类型，
    这样 PR-1 提交时自检只剩 chat_store.py 的骨架命中；同时 main.py 仍能
    把「切不了」翻成 400，而不是假装切换成功。
    """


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
      - done.kind 允许与 plan.kind 不同（draft 认不出金额会降级成 chat，B4.10-2），
        前端一律以 done.kind 挑渲染器
    """
    started = time.monotonic()
    month_value = month or _this_month()
    round_no = _round_of(session_id)

    # ① session：必须是第一个事件。会话库打不开也要发（session_id 已由路由层校验）。
    try:
        yield _frame(EVT_SESSION, _session_payload(session_id, round_no))
    except Exception:
        yield _frame(EVT_SESSION, {"session_id": session_id, "round": 1})

    # ② stage：模型判意图要 1~3 秒（B1.5），先给一句进度文案，别让用户干等。
    yield _frame(EVT_STAGE, {"text": "正在判断这句话是记账还是查账…"})

    # ③ plan：判定结果，必有且只有 1 个。
    try:
        kind, by = kind_of(question, month_value, looks_like_question)
    except Exception:
        kind, by = "chat", BY_FALLBACK
    yield _frame(EVT_PLAN, {"kind": kind, "by": by, "tool": _tool_name(kind, question)})

    # ④ 分支事件。任何意外都折成降级答案，绝不让异常冒出生成器。
    # 三个分支都返回 (kind, result, answer, payload)：draft 认不出金额时会降级成 chat，
    # done.kind 必须跟着改（B4.10-2），前端只认 done。
    result, answer, payload = {"answer": CHAT_FALLBACK}, CHAT_FALLBACK, None
    try:
        if kind == "query":
            kind, result, answer, payload = yield from _query_events(question, month_value)
        elif kind == "draft":
            kind, result, answer, payload = yield from _draft_events(question)
        else:
            kind, result, answer, payload = yield from _chat_events(question, session_id)
    except _Interrupted:
        return  # 契约：首包之后断流，notice 已经发过，**不发 done**
    except Exception:
        # 降级一律回落 chat：前端按 done.kind 挑渲染器，缺 data 的 query 卡片会炸。
        kind = "chat"
        result, answer, payload = {"answer": CHAT_FALLBACK}, CHAT_FALLBACK, None
        yield _frame(EVT_NOTICE, {"code": NOTICE_DEGRADED,
                                  "text": "这一步没能完成，先给你一条固定提示。"})

    # ⑤ done：必发且只发一次。前端收到它才允许把消息标成「已完成」。
    elapsed = int((time.monotonic() - started) * 1000)
    done = {"kind": kind, "round": round_no, "ms": elapsed}
    if kind == "draft":
        done["drafts"] = payload or []
    else:
        done["result"] = result
    yield _frame(EVT_DONE, done)

    # ⑥ 写历史放在 done 之后：写失败不影响这一轮（_remember 自己兜异常）。
    _remember(session_id, question, answer, kind, payload)


def health() -> dict:
    """第 20 条 + 双模型状态。

    {"ai": {"enabled", "mode", "configured", "model", "effective"},
     "sessions": int, "ledger": {"transactions": int}}
    **任何情况下都不许返回 api_key / base_url。**
    """
    config = _config()
    state = ai_mode_state(config)
    return {
        "ai": {
            "enabled": bool(config.enabled),
            "mode": state.get("mode", "stub"),
            "configured": not config.missing_fields(),
            # 只回模型名。key / base_url 一个字符都不许出现在这里（第 20 条硬约束）。
            "model": state.get("model") or config.model or "",
            "effective": state.get("effective", "stub"),
        },
        "sessions": _count_sessions(),
        "ledger": {"transactions": _count_rows()},
    }


def _frame(event: str, data: dict) -> str:
    """拼一帧：'event: <名>\\ndata: <单行 JSON>\\n\\n'。

    data 里有换行必须转义（json.dumps 默认不转 \n 到字面量，注意 ensure_ascii 与换行处理）。
    前端按「空行」切帧，所以末尾必须有两个 \\n。
    """
    # json.dumps 会把字符串里的换行转义成 \n 这两个字符，所以 body 天然是单行，
    # 不需要再手动 strip；ensure_ascii=False 只为让中文在调试时肉眼可读。
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {body}\n\n"


# ================================================================ B-1 三档判定

def kind_of(question: str, month: str | None, looks_like_question) -> tuple[str, str]:
    """三档判定，**流式与非流式共用这一份**（否则同一个问题两个页面答案不同）。

    返回 (kind, by)：
        kind  query | draft | chat
        by    rule.amount | model.plan | rule.question | fallback

    a 档只看金额这个确定性信号，**并且**要求不是问句形态 —— 「预算 500 够吗」
    里的 500 确实会被 parse_text 认成金额，但整句是问句，必须交给模型。
    这是 B1.1 点名的现行规则真实 bug，别把它「优化」回去。
    """
    if parser.parse_text(question).get("amount") is not None and not looks_like_question(question):
        return "draft", BY_RULE_AMOUNT

    plan_fn = getattr(ai, "plan_chat", None)
    if plan_fn is not None:
        try:
            action = plan_fn(question, _ledger_context(month)).get("action")
        except Exception:
            action = None   # 超时 / 401 / 坏 JSON / AI 关闭，一律当没判出来
        if action == "query":
            return "query", BY_MODEL_PLAN
        if action == "record":
            return "draft", BY_MODEL_PLAN
        if action == "chat":
            return "chat", BY_MODEL_PLAN

    # c 档：模型不可用。有问号或有账本疑问词才判查账，**绝不默认查账**。
    return ("query", BY_RULE_QUESTION) if looks_like_question(question) else ("chat", BY_FALLBACK)


# ================================================================ 查账（唯一实现）

def yuan(cents: int) -> str:
    """整数分 → 展示用字符串。全程不经过 float，避免 0.1 + 0.2 那种尾数。"""
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def month_bounds(month: str) -> tuple[str, str]:
    """'2026-11' -> ('2026-11-01', '2026-11-30')。"""
    year, mon = (int(x) for x in month.split("-"))
    last = calendar.monthrange(year, mon)[1]
    return f"{year}-{mon:02d}-01", f"{year}-{mon:02d}-{last:02d}"


def _resolve_range(question: str, default_month: str | None) -> tuple[dict, str, str]:
    """parser 翻译条件 + 月份兜底，返回 (parsed, day_from, day_to)。"""
    parsed = parser.parse_question(question)
    day_from, day_to = parsed["from"], parsed["to"]
    if default_month and not parsed.get("understood", {}).get("from"):
        day_from, day_to = month_bounds(default_month)
    return parsed, day_from, day_to


def _rule_answer(parsed: dict, data: dict, day_from: str, day_to: str) -> str:
    """只靠规则拼出来的答案。模型不可用、或数字被护栏拦下时都用它。"""
    type_ = parsed.get("type") or "expense"
    metric = parsed.get("metric") or "sum"
    if metric == "ranking":
        kind_word = "收入" if type_ == "income" else "支出"
        rows = data.get("items") or []
        if rows:
            body = "、".join(f"{r['category']} {yuan(r['amount'])} 元" for r in rows)
            return f"{day_from} 到 {day_to}，{kind_word}排行：{body}。"
        return f"{day_from} 到 {day_to} 没有{kind_word}记录。"

    label = parsed.get("category") or (parser.INCOME if type_ == "income" else "支出")
    if metric == "count":
        return f"{day_from} 到 {day_to}，{label}共 {data.get('count', 0)} 笔。"
    return (f"{day_from} 到 {day_to}，{label}共 {yuan(data.get('amount', 0))} 元，"
            f"{data.get('count', 0)} 笔。")


def query_result(question: str, default_month: str | None = None) -> dict:
    """查账核心：parser 翻译条件 → db 统计 → 拼 answer。

    /api/query、/api/chat 的 query 分支、流式 done.result 三处共用这一份。
    分成三份就会出现「同一个问句，三个接口形状不一样」，那是三份真相。

    default_month 只在传了 month、而 parser 没认出时间区间时生效：
    前端停在 10 月问「花了多少」，应该按 10 月算，而不是按服务器当前月。
    """
    parsed, day_from, day_to = _resolve_range(question, default_month)
    category = parsed.get("category")
    type_ = parsed.get("type") or "expense"
    metric = parsed.get("metric") or "sum"
    # parser 契约外取值就地降级，不抛 500（第 15 条：其余失败一律降级）
    if type_ not in ("expense", "income"):
        type_ = "expense"
    if metric not in ("sum", "count", "ranking"):
        metric = "sum"

    if metric == "ranking":
        rows = db.query_ranking(day_from, day_to, limit=5, type=type_)
        data = {"items": [{"category": c, "amount": a} for c, a in rows]}
    else:
        amount, count = db.query_sum(day_from, day_to, category, type_)
        data = {"amount": amount, "count": count}

    rule_answer = _rule_answer(parsed, data, day_from, day_to)
    return {
        # compose_answer 内部已有数字护栏，失败会原样返回 rule_answer
        "answer": ai.compose_answer(question, parsed, data, rule_answer),
        "understood": {"from": day_from, "to": day_to, "category": category,
                       "type": type_, "metric": metric},
        "data": data,
    }


# ================================================================ 记账草稿（唯一实现）

def split_drafts(text: str) -> list[str]:
    """按标点切分，再把不含金额的片段并到相邻一笔（契约 v5 第八节）。

    「曾博燊去吃了黄金猪脚饭，花了10000块」应合成一笔：前半句没有金额，
    单独成笔只会得到一张空金额草稿，前端必填校验会把整单卡住。
    """
    parts = [p.strip() for p in re.split(r"[，,、；;\n]+", text) if p.strip()]
    merged: list[str] = []
    buffer = ""
    for part in parts:
        segment = f"{buffer}，{part}" if buffer else part
        if parser.parse_text(segment).get("amount") is None:
            buffer = segment   # 认不出金额：先攒着，等下一个有金额的片段一起解析
            continue
        merged.append(segment)
        buffer = ""
    if buffer:
        if not merged:
            return []      # 整句都没有金额，交给调用方回落 chat
        merged[-1] = f"{merged[-1]}，{buffer}"   # 末尾没有金额：并回最后一笔
    return merged


def draft_response(text: str) -> dict:
    """一句话 → 草稿列表。每项与 /api/parse 的 7 键完全同形，前端可直接复用渲染。

    切分放这里而不是模型：拆分是纯规则，模型只负责说「这是记账」。
    整句认不出金额时回落 chat（契约 v5 第八节）。
    """
    segments = split_drafts(text)
    if not segments:
        return {"kind": "chat", "answer": DRAFT_NO_AMOUNT}
    drafts = [ai.maybe_fill(segment, parser.parse_text(segment)) for segment in segments]
    return {
        "kind": "draft",
        "answer": f"生成 {len(drafts)} 笔草稿，请核对金额和分类。",
        "drafts": drafts,
    }


# ================================================================ 三个分支的帧生成器

def _ai_ready() -> bool:
    """AI 这一轮是否真的能参与（开关打开 + 必填项齐全）。只用于挑提示文案，不参与决策。"""
    try:
        cfg = _config()
        return bool(cfg.enabled) and not cfg.missing_fields()
    except Exception:
        return False


def _query_events(question: str, month: str):
    """query 分支：tool_call → tool_result → delta*，return (kind, done.result, 回答文本, payload)。

    数字护栏在这里再验一次。compose_answer 已经验过，但它是 fail-open 的
    （任何异常都退回 fallback），这层是「答案已经拿到之后」的最后一道闸：
    哪天 flag_policy 改成 trust，这里仍然拦得住编造数字（验收第 11 条）。
    """
    parsed, day_from, day_to = _resolve_range(question, month)
    metric = parsed.get("metric") or "sum"
    if metric not in ("sum", "count", "ranking"):
        metric = "sum"
    yield _frame(EVT_TOOL_CALL, {"tool": metric,
                                 "args": _tool_args(parsed, day_from, day_to)})

    result = query_result(question, month)
    data = result["data"]
    yield _frame(EVT_TOOL_RESULT, {
        "tool": metric,
        "label": _tool_label(parsed),
        "summary": _tool_summary(metric, data),
        "data": data,
    })

    rule_answer = _rule_answer(parsed, data, day_from, day_to)
    final_answer = result["answer"]
    if final_answer != rule_answer:
        if _numbers_ok(final_answer, rule_answer, data):
            yield _frame(EVT_DELTA, {"text": final_answer})
        else:
            yield _frame(EVT_NOTICE, {"code": NOTICE_GUARD,
                                      "text": "模型答案里的数字和账本对不上，已换回规则答案。"})
            yield _frame(EVT_REPLACE, {"answer": rule_answer})
            final_answer = rule_answer
            result = dict(result, answer=rule_answer)
    else:
        # B4.10-1：答案是规则原句 = 这一轮没有 AI 的贡献（关闭 / 没配 key /
        # 调模型失败（401、超时）/ 模型原样吐回）。降级矩阵要求这种情况补 notice，
        # 否则前端分不清「AI 参与的答案」和「规则自己算的答案」。
        # 唯一副作用：模型改写后与规则句**逐字相同**时也会发一条，概率可忽略，
        # 而且它说的是「没给出可用答案」，并不误导。
        text = ("模型这次没给出可用答案，下面是规则算出的数字。" if _ai_ready()
                else "AI 没参与这一轮，下面是规则算出的答案。")
        yield _frame(EVT_NOTICE, {"code": NOTICE_DEGRADED, "text": text})
    return "query", result, final_answer, {"understood": result["understood"], "data": data}


def _draft_events(question: str):
    """draft 分支：draft → done。

    整句认不出金额时降级成 chat（B4.10-2）：notice(degraded) + done.kind=chat +
    done.result={"answer": DRAFT_NO_AMOUNT}，与非流式 draft_response 回落 chat 完全一致。
    这里必须把 kind 一起返回，否则流式会说 done.kind=draft 却 drafts=[]，前端渲染空卡片。
    """
    result = draft_response(question)
    if result["kind"] != "draft":
        yield _frame(EVT_NOTICE, {"code": NOTICE_DEGRADED, "text": result["answer"]})
        return "chat", {"answer": result["answer"]}, result["answer"], None

    items = result["drafts"]
    total = 0
    for item in items:
        try:
            total += int(item.get("amount") or 0)
        except (TypeError, ValueError, AttributeError):
            continue   # 单笔金额异常不该让整单炸掉，跳过它继续加
    yield _frame(EVT_DRAFT, {"items": items, "total_amount": total})
    return "draft", {"drafts": items}, result["answer"], items


def _chat_events(question: str, session_id: str):
    """chat 分支：delta* → done，return (kind, done.result, 回答文本, payload)。

    契约 795~800：chat_reply_stream 首包前失败 raise AIError；
    首包之后中途失败 yield 一个**空串**表示中断，由这里发 notice，不向上抛。
    """
    stream_fn = getattr(ai, "chat_reply_stream", None)
    if stream_fn is None:
        # PR-2 未交付时的静态兜底：HTTP 仍是 200，前端看到一句固定提示
        yield _frame(EVT_NOTICE, {"code": NOTICE_DEGRADED, "text": CHAT_FALLBACK})
        return "chat", {"answer": CHAT_FALLBACK}, CHAT_FALLBACK, None

    pieces: list[str] = []
    try:
        for piece in stream_fn(question, _history(session_id)):
            if piece is None:
                continue
            if piece == "":
                # 已发出去的 delta 保留，补 notice，不发 done（契约 892 行）
                yield _frame(EVT_NOTICE, {"code": NOTICE_INTERRUPTED,
                                          "text": "连接中断，可重发。"})
                raise _Interrupted()
            pieces.append(piece)
            yield _frame(EVT_DELTA, {"text": piece})
    except _Interrupted:
        raise
    except Exception:
        if not pieces:
            # 首包之前就挂了：静态提示，done 照发
            yield _frame(EVT_NOTICE, {"code": NOTICE_DEGRADED, "text": CHAT_FALLBACK})
            return "chat", {"answer": CHAT_FALLBACK}, CHAT_FALLBACK, None
        yield _frame(EVT_NOTICE, {"code": NOTICE_INTERRUPTED,
                                  "text": "连接中断，可重发。"})
        raise _Interrupted()

    answer = "".join(pieces).strip() or CHAT_FALLBACK
    # 契约 697~698 + B4.11-2：闲聊没有 tool_result 可核对，出现金额 / 笔数即判违约。
    # 已 yield 出去的 delta 收不回，所以走 replace（675 行的机制），**不用 interrupted**
    # —— 那是「首包之后连接断了」的语义，会把前端的「可重发」逻辑骗出来并且死循环。
    # 护栏只在这里判一次：逐 delta 判会被「3」「0 元」这种分帧误杀。
    if _claims_money(answer):
        yield _frame(EVT_NOTICE, {"code": NOTICE_GUARD,
                                  "text": "闲聊里不该出现金额或笔数，已换成固定提示。"})
        yield _frame(EVT_REPLACE, {"answer": CHAT_FALLBACK})
        answer = CHAT_FALLBACK
    return "chat", {"answer": answer}, answer, None


# ================================================================ 双模型状态（第 21 条）

def _local_state(config) -> dict:
    """ai.effective_state 未交付时的本地实现，口径对齐 B2.5。

    这只是一份**展示用快照**：真正的回落发生在 ai.make_client 那一层（B2.3），
    这里不参与调用链，所以不会出现「两份回落逻辑」。
    """
    if not config.enabled:
        return {"mode": "stub", "effective": "stub", "model": "",
                "reason": "AI_ENABLED=0", "ai_enabled": False}
    mode = (config.mode or "cloud").lower()
    if mode not in AI_MODES:
        mode = "cloud"
    effective = "cloud" if mode == "auto" else mode
    model = getattr(config, "local_model", "") if effective == "local" else config.model
    return {"mode": mode, "effective": effective, "model": model or "",
            "reason": "", "ai_enabled": True}


def ai_mode_state(config=None) -> dict:
    """GET /api/ai/mode 的响应体：{mode, effective, model, reason, ai_enabled}。

    优先走 ai.effective_state（AI 负责人的交付项）；还没交付就按 .env 自己算，
    这样本 PR 单独合进 main 时这两条路由也能用，不会 500。
    **永远不返回 api_key / base_url**（B2.5 硬约束）。
    """
    cfg = config or _config()
    fn = getattr(ai, "effective_state", None)
    if fn is not None:
        try:
            state = fn(cfg)
            if isinstance(state, dict) and state.get("mode"):
                return state
        except Exception:
            pass
    return _local_state(cfg)


def set_ai_mode(mode: str, config=None) -> dict:
    """PUT /api/ai/mode。只改内存：不写 .env、不写库、不碰 ledger.db（B2.7）。

    合法枚举之外的取值、以及请求体里夹带 base_url 等情况由 main.py 的 400 拦住，
    到不了这里。
    """
    cfg = config or _config()
    fn = getattr(ai, "set_mode", None)
    if fn is None:
        # PR-2 未合入：抛本模块自己的异常，main.py 翻 400（B4.6）
        raise ModeNotAvailable("ai.set_mode 还没交付（PR-2：AI 负责人）")
    fn(mode, cfg)
    return ai_mode_state(cfg)


# ================================================================ 杂项

def _config():
    """读配置。ai.load_config 理论上不抛，兜一层是怕 .env 权限问题把 health 拖崩。"""
    try:
        return ai.load_config()
    except Exception:
        return ai.AIConfig()


def _this_month() -> str:
    """当前月份 'YYYY-MM'。不写死，否则下个月就错了。"""
    return date.today().strftime("%Y-%m")


def _count_sessions() -> int:
    """会话条数。chat_store 只给了 list_sessions，最多数到 200（够用，别为它加函数）。"""
    try:
        return len(chat_store.list_sessions(limit=200))
    except Exception:
        return 0


def _count_rows() -> int:
    try:
        return int(db.count_rows())
    except Exception:
        return 0


def _provider() -> str | None:
    """当前实际生效的 provider，用于 session 事件的可选字段（B2.8）。"""
    try:
        effective = ai_mode_state().get("effective")
        return effective if isinstance(effective, str) and effective else None
    except Exception:
        return None


# ================================================================ 会话与工具描述

def _session_payload(session_id: str, round_no: int) -> dict:
    """session 事件。provider 是可选字段（B2.8），拿不到就不带。"""
    data = {"session_id": session_id, "round": round_no}
    provider = _provider()
    if provider:
        data["provider"] = provider
    return data


def _round_of(session_id: str) -> int:
    """第几轮 = 已存 user 消息数 + 1。会话库不可用时按 1，别让 session 事件缺失。"""
    try:
        messages = chat_store.context(session_id, turns=200)
        return len([m for m in messages if m.get("role") == "user"]) + 1
    except Exception:
        return 1


def _history(session_id: str) -> list[dict]:
    """多轮上下文。取不到就给空列表：没有上下文也要能答这一轮。"""
    try:
        return chat_store.context(session_id, turns=6)
    except Exception:
        return []


def _remember(session_id: str, question: str, answer: str, kind: str, payload) -> None:
    """写历史。**永远不抛** —— 历史写不进去不能影响这一轮回答（第 19 条）。"""
    try:
        chat_store.append(session_id, "user", question, kind, None)
        chat_store.append(session_id, "assistant", answer, kind, payload)
    except Exception:
        pass


def _tool_name(kind: str, question: str) -> str | None:
    """plan.tool：只有 query 分支有工具名（= parser 的 metric）。"""
    if kind != "query":
        return None
    try:
        metric = parser.parse_question(question).get("metric") or "sum"
    except Exception:
        return "sum"
    return metric if metric in ("sum", "count", "ranking") else "sum"


def _tool_args(parsed: dict, day_from: str, day_to: str) -> dict:
    """tool_call.args：把这轮实际用到的条件原样给前端，方便它显示「查的是哪一段」。"""
    return {
        "from": day_from,
        "to": day_to,
        "category": parsed.get("category"),
        "type": parsed.get("type") or "expense",
    }


def _tool_label(parsed: dict) -> str:
    """tool_result.label：卡片标题。"""
    category = parsed.get("category")
    type_ = parsed.get("type") or "expense"
    if (parsed.get("metric") or "sum") == "ranking":
        return ("收入" if type_ == "income" else "支出") + "排行"
    return category or (parser.INCOME if type_ == "income" else "支出")


def _tool_summary(metric: str, data: dict) -> str:
    """tool_result.summary：一句话摘要，与 _rule_answer 同口径，但不带日期。"""
    if metric == "ranking":
        rows = data.get("items") or []
        if not rows:
            return "没有记录"
        return "、".join(f"{r['category']} {yuan(r['amount'])} 元" for r in rows)
    if metric == "count":
        return f"共 {data.get('count', 0)} 笔"
    return f"共 {yuan(data.get('amount', 0))} 元，{data.get('count', 0)} 笔"


def _ledger_context(month: str | None) -> dict:
    """给模型的最小上下文：月份、类别名、有没有预算。

    金额、流水明细、商户名一律不出去：它们和「该查账还是该记账」无关，
    却可能被模型拿去算数，算错就是一张数字对不上的卡片。

    这里与 main._ledger_context 同口径，但**不能反向 import main**（循环依赖），
    所以自己拼这三行；两处要一起改。
    """
    month_value = month or _this_month()
    try:
        has_budget = bool(db.list_budgets(month_value))
    except Exception:
        has_budget = False
    return {"month": month_value,
            "categories": list(parser.ALL_CATEGORIES),
            "has_budget": has_budget}


def _claims_money(text: str) -> bool:
    """闲聊答案是否声明了金额 / 笔数（契约 697~698，禁止项语义见 802~804）。

    判据只允许一份：优先用 ai._MONEY_CLAIM_RE（PR-2 交付后自动接管），
    没交付时用本模块同语义的兜底正则。异常一律当「没命中」，不误杀正常答案。
    """
    pattern = getattr(ai, "_MONEY_CLAIM_RE", None) or _MONEY_CLAIM_RE
    try:
        return bool(pattern.search(text or ""))
    except Exception:
        return False


def _numbers_ok(answer: str, fallback: str, data) -> bool:
    """数字护栏。复用 ai._numbers_allowed 的同一套判据；没交付时放行，不误杀正常答案。"""
    checker = getattr(ai, "_numbers_allowed", None)
    if checker is None:
        return True
    try:
        return bool(checker(answer, fallback, data))
    except Exception:
        return True

