"""main.py —— 路由层（组长负责）

v2 · 2026-11-18

接口形状以 contract.py 为准。这一层只做三件事：

    1. 把 HTTP 请求翻译成对 parser / db 的调用；
    2. 做契约里写明「由路由层负责」的事：类别补零、日期补天、limit 夹取；
    3. 把业务错误翻译成 400 / 404，detail 写人话。

这一层不写 SQL，也不做文本解析，那两件事分别在 backend/db.py 和 backend/parser.py。

注意：B 的 parser v2 和 C 的 db v2 交付前，下面的路由调不到对应函数。
服务能启动（顶层只调了 v1 也有的 db.init_db），但请求会 500。这是预期状态，
不是路由写错了。等 B、C 合并后逐条联调。
"""

import csv
import io
import re
import uuid
from datetime import date, timedelta
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend import ai, chat_store, chat_stream, db, parser
from backend.ai import AIError, maybe_fill, ocr_receipt

# v5 九 / B-1：三档判定、查账、草稿的唯一实现都在 chat_stream.py，这里只做转发。
# chat_store 的 8 个函数由 C 交付；骨架文件本身没有副作用，所以模块级 import 是安全的，
# 未实现的函数由各调用点自己兜（见 /api/chat/stream 的降级逻辑）。

APP_DIR = Path(__file__).resolve().parent.parent
FRONTEND = APP_DIR / "frontend" / "finora-ai"

app = FastAPI(title="账页 mini API")

# 建表。必须放在模块顶层，服务一启动就执行。
# 不 try 包：ledger.db 是账本，迁移失败必须让启动失败（v5 七节 fail-fast）；
# 吞掉异常只会让之后每次读写都变成 500，问题反而更难查。
db.init_db()


# v5 九 B3.7-1：chat_store 建表没有别的调用点，必须挂在 startup 上。
# 与上面的 db.init_db 同一个思路：C 还没交实现时不能让服务起不来。
# 漏了这段，第一次 POST /api/chat/stream 会报 no such table: sessions。
@app.on_event("startup")
def _startup() -> None:
    """启动钩子：建会话库。**不许把异常抛出去**（B4.9）。

    比照 v5 七节：只有 ledger.db 迁移失败才 fail-fast；sessions.db 打不开只是
    「历史存不了」，服务必须照常起来，流式接口仍 200 + notice(degraded)。
    PR-3 未合入时 init_sessions 会抛「未实现」异常，sqlite 也可能抛
    OperationalError / PermissionError，这里一律吞掉只记日志。
    """
    try:
        chat_store.init_sessions()
    except Exception as exc:   # noqa: BLE001 —— 故意兜住，见上面的注释
        print(f"[startup] sessions.db 初始化跳过（历史将不可用）：{exc!r}")


# ---------------------------------------------------------------- 全局错误形状

@app.exception_handler(RequestValidationError)
async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """把 FastAPI 默认的 422 翻译成契约要求的 400。

    契约第 35～36 行（v2 第 89～90 行重申）写死：错误一律 {"detail": "人话说明"}，
    状态码 400/404/500。
    不装这个处理器的话，?limit=abc 这种参数会返回 422，前端按契约只认 400，
    就会把错误当成功处理。
    """
    errors = exc.errors()
    first = errors[0] if errors else {}
    loc = ".".join(str(x) for x in first.get("loc", []) if x != "body")
    msg = first.get("msg", "参数不合法")
    detail = f"{loc} 参数不合法：{msg}" if loc else f"参数不合法：{msg}"
    return JSONResponse(status_code=400, content={"detail": detail})


# ---------------------------------------------------------------- 工具函数

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_DAY_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")

# v4：问句词表。这张表属于契约第 13 条，改词表视同改契约，要先广播。
# 它只解决一件事：能靠规则判断「这是查账」的，就别花一次模型调用。
_QUESTION_WORDS = (
    "多少", "几笔", "哪类", "最高", "排行", "预算", "超支",
    "趋势", "占比", "对比", "结余", "余额", "明细", "统计", "分析",
    # 疑问/征询语气也算问句：避免「…五万收入怎么存钱」这类含数字的开放式问题
    # 被 a 档当记账草稿（否则会写进一笔假流水）。扩这条词表视同改契约第 13 条。
    "怎么", "如何", "怎样", "为什么", "为啥", "吗", "呢",
)


def _looks_like_question(text: str) -> bool:
    """问句词或问号 → 查账。

    先判这一条，是为了让「这个月餐饮花了多少」在模型挂掉时也能答出来；
    如果把它丢给模型，403 一来就只剩一句「没太听懂」。
    """
    if "?" in text or "？" in text:
        return True
    return any(word in text for word in _QUESTION_WORDS)


def _categories() -> list[str]:
    """返回 8 个类别的键，顺序固定：7 个有词表的 + 「其他」。"""
    return list(parser.ALL_CATEGORIES)


def _this_month() -> str:
    """当前月份 'YYYY-MM'。不把默认值写死成 2026-11，否则下个月就错了。"""
    return date.today().strftime("%Y-%m")


def _require_month(month: object) -> None:
    """月份必须是 'YYYY-MM'，否则 400。"""
    if not isinstance(month, str) or not _MONTH_RE.match(month):
        raise HTTPException(status_code=400, detail="month 格式必须是 YYYY-MM，例如 2026-11")


def _require_day(day: object) -> None:
    """日期必须是补零的 'YYYY-MM-DD'，而且得是真实存在的日期。

    正则只能挡住格式，挡不住 2026-02-30；所以再用 date.fromisoformat 验一次。
    日期不补零（'2026-11-5'）会让那笔账在 SQL 的字典序比较里静默漏掉。
    """
    if not isinstance(day, str) or not _DAY_RE.match(day):
        raise HTTPException(status_code=400, detail="day 格式必须是 YYYY-MM-DD，并且月、日要补零")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"day 不是有效日期：{day}")


def _require_type(type_: object, allow_none: bool = False) -> None:
    if allow_none and type_ is None:
        return
    if type_ not in ("expense", "income"):
        raise HTTPException(status_code=400, detail="type 只能是 'expense' 或 'income'")


# _yuan 已迁到 chat_stream.yuan：查账与流式两条通道共用一份格式化，别在这里再写一遍。
# _fill_zero 留在本层，它是路由层的补零责任，跟金额格式化无关。


def _fill_zero(bucket: dict, keys: list[str]) -> dict:
    """把 {类别: 值} 补成全部 keys 都有，缺的填 0。

    为什么不放在 db.py：类别清单是业务知识，db.py 只该回答「我库里有什么」。
    GROUP BY 只对存在的行分堆，一条购物记录都没有就没有「购物」这一堆，
    前端柱子会凭空少几根而且不报错。这层补零是路由层的责任。
    """
    return {k: bucket.get(k, 0) for k in keys}


def _days_in(month: str) -> list[str]:
    """'2026-11' -> ['2026-11-01', ..., '2026-11-30']，给折线图补天用。"""
    year, mon = (int(x) for x in month.split("-"))
    if mon == 12:
        nxt = f"{year + 1}-01-01"
    else:
        nxt = f"{year}-{mon + 1:02d}-01"
    d, end, out = date(year, mon, 1), date.fromisoformat(nxt), []
    while d < end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _month_range(month: str) -> tuple[str, str]:
    """'2026-11' -> ('2026-11-01', '2026-11-30')，算预算已用和分类笔数要用。

    实现走 chat_stream.month_bounds：查账那边也用它，别再写第二份日期推算。
    """
    return chat_stream.month_bounds(month)


# ---------------------------------------------------------------- 接口（v2 11 条 + v3 receipt + v4 chat）

@app.post("/api/parse")
def api_parse(payload: dict) -> dict:
    """解析一句话。收 {text}，原样返回 parser.parse_text 的结果。

    这里不补字段、不改形状：契约把 parse 的返回定死在 parser 层，
    路由层再加工一次就会出现两份真相。
    """
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=400, detail="text 不能为空")
    return maybe_fill(text.strip(), parser.parse_text(text.strip()))


MAX_RECEIPT_BYTES = 5 * 1024 * 1024  # 小票图片上限 5MB

# 契约 v6：小票错误码三档。这些是「请求/内容」问题 → 400；
# 其余 AIError（未开启、未配置、超时、401/403/429、非 JSON）→ 503。
_RECEIPT_400_HINTS = (
    "图片内容为空",
    "不能超过 5MB",
    "不是 PNG / JPEG / WebP",
    "没有识别到小票内容",
)


@app.post("/api/receipt")
def api_receipt(file: UploadFile = File(...)) -> dict:
    """小票识别。收图片，交给 ai.ocr_receipt。

    一期只返回一笔，形状与 /api/parse 相同。
    错误码按契约 v6：400 = 请求/内容不合法；503 = 识别服务不可用；
    500 只留给未预期异常。
    """
    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(status_code=400, detail="只接受图片文件")
    data = file.file.read()
    if not data:
        raise HTTPException(status_code=400, detail="图片内容为空")
    if len(data) > MAX_RECEIPT_BYTES:
        raise HTTPException(status_code=400, detail="图片不能超过 5MB")
    try:
        return ocr_receipt(data, mime=file.content_type or "")
    except AIError as exc:
        message = str(exc)
        if any(hint in message for hint in _RECEIPT_400_HINTS):
            raise HTTPException(status_code=400, detail=f"小票识别失败：{message}")
        raise HTTPException(status_code=503, detail=f"识别服务不可用：{message}")


@app.get("/api/transactions")
def api_list(limit: int = 20, offset: int = 0, month: str | None = None,
             category: str | None = None, type: str | None = None,
             q: str | None = None) -> dict:
    """流水页。limit 夹到 1~100，offset 不能为负。

    items 来自 db.list_rows，total 来自 db.count_rows，两个函数必须收到
    完全相同的筛选条件，否则会出现「本页 20 条、总数 18 条」。
    """
    limit = max(1, min(100, limit))
    offset = max(0, offset)
    if month is not None:
        _require_month(month)
    _require_type(type, allow_none=True)
    if category == "all":
        category = None
    if q is not None:
        q = q.strip() or None

    items = db.list_rows(limit=limit, offset=offset, month=month,
                         category=category, type=type, q=q)
    total = db.count_rows(month=month, category=category, type=type, q=q)
    return {"items": items, "count": len(items), "total": total}


@app.post("/api/transactions")
def api_create(payload: dict) -> dict:
    """记一笔。必填 day / amount / type / category，缺一个就 400。

    金额进库前必须已经是整数分。这里挡住 float 和负数：如果前端传 30.5，
    说明它没乘 100，直接报错比静默存成 30 分要好。
    """
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")

    missing = [k for k in ("day", "amount", "type", "category")
               if payload.get(k) is None or payload.get(k) == ""]
    if missing:
        raise HTTPException(status_code=400, detail=f"缺少必填字段：{', '.join(missing)}")

    day = payload["day"]
    amount = payload["amount"]
    type_ = payload["type"]
    category = payload["category"]

    _require_day(day)
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise HTTPException(status_code=400, detail="amount 必须是正整数（单位：分）")
    _require_type(type_)
    if type_ == "income":
        if category != parser.INCOME:
            raise HTTPException(status_code=400, detail=f"收入记录的 category 必须是「{parser.INCOME}」")
    elif category not in _categories():
        raise HTTPException(status_code=400, detail="category 必须是 8 个类别之一")

    merchant = payload.get("merchant") or ""
    note = payload.get("note") or ""
    if not isinstance(merchant, str) or not isinstance(note, str):
        raise HTTPException(status_code=400, detail="merchant / note 必须是字符串")

    new_id = db.add_row(day, amount, type_, category, merchant, note)
    return {"id": new_id, "day": day, "amount": amount, "type": type_,
            "category": category, "merchant": merchant, "note": note}


@app.delete("/api/transactions/{tx_id}")
def api_delete(tx_id: int) -> dict:
    """删一笔。db.delete_row 返回 0 说明 id 不存在，按契约给 404。"""
    if db.delete_row(tx_id) == 0:
        raise HTTPException(status_code=404, detail=f"没有 id={tx_id} 的记录")
    return {"deleted": True, "id": tx_id}


_EXPORT_HEADERS = ["日期", "类型", "类别", "金额(元)", "商家", "备注"]
_TYPE_LABEL = {"expense": "支出", "income": "收入"}


def _export_rows(month: str | None) -> list[dict]:
    """取导出用的全量流水，按 day ASC, id ASC 排好。

    契约 v5 要求走 db.export_rows；C 还没交付时退回到 list_rows 分页，
    保证 /api/export 在联调期也能用。两者都只读，不写库。
    """
    fn = getattr(db, "export_rows", None)
    if fn is not None:
        return fn(month=month)

    rows: list[dict] = []
    offset = 0
    while True:
        batch = db.list_rows(limit=500, offset=offset, month=month)
        rows.extend(batch)
        if len(batch) < 500:
            break
        offset += 500
    # list_rows 是 day DESC, id DESC；整段反转后才是契约要求的升序。
    rows.reverse()
    return rows


@app.get("/api/export")
def api_export(month: str | None = None) -> Response:
    """导出流水 CSV（契约 v5 第 14 条）。

    month 不传导出整库，传了只导该月；空月份返回 200 + 只有表头。
    金额在这里由整数分转成元，且只用整数运算，避免浮点误差。
    """
    if month is not None:
        _require_month(month)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(_EXPORT_HEADERS)
    for row in _export_rows(month):
        amount = row["amount"]
        writer.writerow([
            row["day"],
            _TYPE_LABEL.get(row["type"], row["type"]),
            row["category"],
            f"{amount // 100}.{amount % 100:02d}",
            row["merchant"],
            row["note"],
        ])

    filename = f"ledger-{month}.csv" if month else "ledger-all.csv"
    # utf-8-sig 的 BOM 让 Excel 认出 UTF-8，否则中文表头会乱码。
    body = "\ufeff" + buf.getvalue()
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/summary")
def api_summary(month: str | None = None) -> dict:
    """总览页顶部。balance 可以为负；没有数据返回 0，不返回 404。"""
    month = month or _this_month()
    _require_month(month)
    expense, income, count = db.month_summary(month)
    return {"month": month, "expense": expense, "income": income,
            "balance": income - expense, "count": count}


@app.get("/api/categories")
def api_categories(month: str | None = None, type: str = "expense") -> dict:
    """分析页柱状图。

    db.category_totals 只返回库里有的类别，这里用 _fill_zero 补满 8 类。
    契约写死「必须返回全部 8 个类别，没有记录的返回 0」，所以收入也返回
    8 类（除「收入」外都是 0），不按 type 少返回。
    契约还要 count，但 db 没有按类别计数的函数，所以每个类别再调一次
    query_sum（它同时返回金额和笔数）。量级很小，不用为它改契约。
    """
    month = month or _this_month()
    _require_month(month)
    _require_type(type)

    keys = _categories()
    totals = _fill_zero(db.category_totals(month=month, type=type), keys)
    first, last = _month_range(month)
    items = []
    for cat in keys:
        _, cnt = db.query_sum(first, last, cat, type)
        items.append({"category": cat, "amount": totals[cat], "count": cnt})
    return {"month": month, "type": type, "items": items}


@app.get("/api/trend")
def api_trend(month: str | None = None, type: str = "expense") -> dict:
    """分析页折线图。db.daily_totals 只返回有记录的天，这里补满整月。

    一天都不能少：缺一天折线就断了，而且不会报错。
    """
    month = month or _this_month()
    _require_month(month)
    _require_type(type)
    by_day = dict(db.daily_totals(month, type))
    items = [{"day": d, "amount": by_day.get(d, 0)} for d in _days_in(month)]
    return {"month": month, "items": items}


def _query_result(question: str, default_month: str | None = None) -> dict:
    """查账的核心实现已迁到 chat_stream.query_result。

    /api/query、/api/chat 的 query 分支、流式 done.result 三处共用同一份，
    分成三份就会出现「同一个问句，三个接口形状不一样」，那是三份真相。
    这里保留函数名只作为本层的适配点，别再往里塞逻辑。
    """
    return chat_stream.query_result(question, default_month)


@app.post("/api/query")
def api_query(payload: dict) -> dict:
    """AI 查账。收 {question}，返回 {answer, understood, data}。

    answer 只是展示，真正的数字全在 data 里，前端要核对也方便。
    实现在 _query_result，与 /api/chat 的 query 分支共用。
    """
    question = payload.get("question") if isinstance(payload, dict) else None
    if not isinstance(question, str) or not question.strip():
        raise HTTPException(status_code=400, detail="question 不能为空")
    return _query_result(question.strip())


# ---------------------------------------------------------------- v5 意图路由（B-1 三档）

# 静态兜底与草稿提示已迁到 chat_stream，这里留别名：老代码与文案还能对上名字。
CHAT_FALLBACK = chat_stream.CHAT_FALLBACK


def _is_question_form(text: str) -> bool:
    """问句形态：有问号，或含账本疑问词。

    B-1 的 a 档用它在判金额之前先挡住「预算 500 够吗」—— parse_text 会把 500
    认成金额，这是现行规则的真实 bug，别把这一条删了。
    """
    return _looks_like_question(text)


def _chat_kind(question: str, month: str | None) -> tuple[str, str]:
    """三档判定，实现在 chat_stream.kind_of，词表从本层的 _looks_like_question 注入。

    流式与非流式共用同一份判定，否则同一个问题在首页和查账页会给出不同结论。
    返回 (kind, by)：kind = query|draft|chat，by = rule.amount|model.plan|...
    """
    return chat_stream.kind_of(question, month, _looks_like_question)


def _chat_answer(question: str) -> str:
    """闲聊回答。AI 不可用一律回落静态提示（第 13 条 chat 分支仍是 200）。"""
    reply_fn = getattr(ai, "chat_reply", None)
    if reply_fn is None:
        return CHAT_FALLBACK
    try:
        answer = reply_fn(question)
    except Exception:
        return CHAT_FALLBACK
    return answer if isinstance(answer, str) and answer.strip() else CHAT_FALLBACK


def _with_provider(resp: dict) -> dict:
    """B2.8 / B4.10-3：AI 真的参与这一轮时，给 /api/chat 带上 provider。

    stub（AI 关闭或没配 key）不算参与，不带这个字段；draft 是纯规则产物，也不带。
    状态取自 chat_stream.ai_mode_state，跟 GET /api/ai/mode 同一份口径，不另算一套。
    """
    try:
        state = chat_stream.ai_mode_state()
    except Exception:
        return resp
    if not isinstance(state, dict) or not state.get("ai_enabled"):
        return resp
    provider = state.get("effective")
    if provider in ("cloud", "local"):
        resp["provider"] = provider
    return resp


@app.post("/api/chat")
def api_chat(payload: dict) -> dict:
    """单轮意图路由：查账 / 记账草稿 / 闲聊。

    判定按 B-1 的三档（第 13 条 a~d 已作废）：
      a. 有金额且不是问句 → 草稿（规则，0ms，不调模型）
      b. 其余交给 ai.plan_chat
      c. 模型不可用 → 含问号/疑问词判查账，否则闲聊。**绝不默认查账。**

    草稿切分与查账实现都转发 chat_stream，和流式那条通道是同一份代码，
    否则同一个问题在首页和查账页会给出不同答案。
    """
    question = payload.get("question") if isinstance(payload, dict) else None
    if not isinstance(question, str) or not question.strip():
        raise HTTPException(status_code=400, detail="question 不能为空")
    question = question.strip()

    month = payload.get("month") if isinstance(payload, dict) else None
    if month is not None:
        _require_month(month)

    kind, _by = _chat_kind(question, month)
    if kind == "query":
        # query / chat 两条分支可能由模型参与，按 B2.8 带上 provider；draft 是纯规则，不带
        return _with_provider({"kind": "query", **_query_result(question, month)})
    if kind == "draft":
        draft = chat_stream.draft_response(question)
        if draft.get("kind") == "draft":
            return {"kind": "draft", "answer": draft["answer"], "drafts": draft["drafts"]}
        # 整句认不出金额：回落闲聊，别给前端一张空草稿（与流式 done.kind=chat 一致）
        return _with_provider({"kind": "chat",
                               "answer": draft.get("answer") or CHAT_FALLBACK})
    return _with_provider({"kind": "chat", "answer": _chat_answer(question)})


@app.get("/api/budget")
def api_budget_get(month: str | None = None) -> dict:
    """预算页。

    'all' 那条一定返回，没设过就 budget: null。分类条目只返回用户设过的。
    budget 为 None（或 0）时 ratio 也是 None，别让前端除出 Infinity。
    """
    month = month or _this_month()
    _require_month(month)
    first, last = _month_range(month)

    rows = db.list_budgets(month)
    budgets = {r["category"]: r["amount"] for r in rows}

    all_budget = budgets.get("all")
    all_used, _ = db.query_sum(first, last, None, "expense")
    items = [{"category": "all", "budget": all_budget, "used": all_used,
              "ratio": (all_used / all_budget) if all_budget else None}]

    order = {k: i for i, k in enumerate(_categories())}
    for cat in sorted((c for c in budgets if c != "all"), key=lambda c: order.get(c, 99)):
        budget = budgets[cat]
        used, _ = db.query_sum(first, last, cat, "expense")
        items.append({"category": cat, "budget": budget, "used": used,
                      "ratio": (used / budget) if budget else None})

    return {"month": month, "items": items}


@app.put("/api/budget")
def api_budget_put(payload: dict) -> dict:
    """设置预算。category 必须是 'all' 或 8 类之一。

    用 PUT 不用 POST：同一个位置重复设成同一个值，结果必须一样。
    db.set_budget 用 ON CONFLICT DO UPDATE 保证幂等。
    """
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")

    month = payload.get("month") or _this_month()
    category = payload.get("category")
    amount = payload.get("amount")

    _require_month(month)
    if category != "all" and category not in _categories():
        raise HTTPException(status_code=400, detail="category 必须是 'all' 或 8 个类别之一")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        raise HTTPException(status_code=400, detail="amount 必须是非负整数（单位：分）")

    db.set_budget(month, category, amount)
    return {"month": month, "category": category, "amount": amount}


@app.get("/api/meta")
def api_meta() -> dict:
    """前端启动时读一次：类别清单、收入常量、今天的日期。

    有了它，前端不用再硬编码一份类别表，否则后端加了类别前端不知道。
    """
    return {
        "categories": [{"key": k, "label": k} for k in _categories()],
        "income": parser.INCOME,
        "today": date.today().isoformat(),
    }


# ---------------------------------------------------------------- v5 九 流式对话 + 会话历史

_STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",   # 反代不许攒包，否则前端要等到最后才见到第一个字
}


def _session_or_new(session_id: object) -> str:
    """校验 session_id 并拿到可用的会话 id。

    格式非法一律 400（验收第 8 条：「../../etc/passwd」和 33 个字符都不许落库）。
    会话库不可用时给一个临时 id，保证事件流仍然发得出去、HTTP 不是 500（B4.9）：
    chat_store 未交付时会抛「未实现」异常，C 的实现也可能抛 sqlite 错误。
    """
    if session_id is not None:
        if not isinstance(session_id, str) or not re.fullmatch(chat_store.SESSION_ID_RE, session_id):
            raise HTTPException(status_code=400,
                                detail="session_id 只允许 [A-Za-z0-9_-]{1,32}")
        try:
            return chat_store.ensure_session(session_id)
        except ValueError:
            # chat_store 自己对格式兜底时抛的错，同样翻成 400，别变成 500
            raise HTTPException(status_code=400,
                                detail="session_id 只允许 [A-Za-z0-9_-]{1,32}")
        except Exception:
            return session_id      # 会话库不可用：先按原 id 走，历史写不进去而已
    try:
        return chat_store.new_session()
    except Exception:
        return uuid.uuid4().hex[:12]


@app.post("/api/chat/stream")
def api_chat_stream(payload: dict) -> StreamingResponse:
    """第 15 条：流式意图路由 + 会话（SSE）。

    只有三种情况返回 400：question 为空 / month 不是 YYYY-MM / session_id 格式非法。
    其余任何失败都在事件流内降级成 notice + done，**禁止 500**。
    """
    question = payload.get("question") if isinstance(payload, dict) else None
    if not isinstance(question, str) or not question.strip():
        raise HTTPException(status_code=400, detail="question 不能为空")
    question = question.strip()

    month = payload.get("month") if isinstance(payload, dict) else None
    if month is not None:
        _require_month(month)

    session_id = _session_or_new(payload.get("session_id") if isinstance(payload, dict) else None)

    events = chat_stream.chat_events(
        question,
        session_id,
        month or _this_month(),
        looks_like_question=_looks_like_question,
    )
    return StreamingResponse(events, media_type="text/event-stream", headers=_STREAM_HEADERS)


@app.get("/api/sessions")
def api_sessions(limit: int = 50) -> dict:
    """第 16 条：会话列表，按 updated_at 倒序；limit 夹在 1~200。"""
    return {"items": chat_store.list_sessions(max(1, min(200, int(limit))))}


@app.post("/api/sessions")
def api_session_create() -> dict:
    """第 17 条：新建空会话。不写任何消息，等用户第一句话到达再填。"""
    return {"id": chat_store.new_session(), "title": "新对话"}


@app.get("/api/sessions/{session_id}")
def api_session_detail(session_id: str) -> dict:
    """第 18 条：回放。payload 已存好，直接复原卡片，不重跑模型、不重查库。"""
    if not re.fullmatch(chat_store.SESSION_ID_RE, session_id):
        raise HTTPException(status_code=400, detail="session_id 只允许 [A-Za-z0-9_-]{1,32}")
    detail = chat_store.session_detail(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"没有 id={session_id} 的会话")
    return detail


@app.delete("/api/sessions/{session_id}")
def api_session_delete(session_id: str) -> dict:
    """第 19 条：只删 sessions.db 里的行，**绝不触碰 ledger.db**。"""
    if not re.fullmatch(chat_store.SESSION_ID_RE, session_id):
        raise HTTPException(status_code=400, detail="session_id 只允许 [A-Za-z0-9_-]{1,32}")
    if not chat_store.delete_session(session_id):
        raise HTTPException(status_code=404, detail=f"没有 id={session_id} 的会话")
    return {"deleted": True, "id": session_id}


# ---------------------------------------------------------------- v5 九 自检 + 双模型

@app.get("/api/health")
def api_health() -> dict:
    """第 20 条：自检。只回模型名，绝不回 key / base_url。"""
    return chat_stream.health()


@app.get("/api/ai/mode")
def api_ai_mode_get() -> dict:
    """B2.5：当前模式。AI 关闭时返回 stub，前端据此隐藏/禁用切换按钮。"""
    return chat_stream.ai_mode_state()


# B2.7 安全边界：出现这些字段直接拒 —— 否则等于给浏览器一个 SSRF 代理，
# 还把 key 的填写权交了出去。
_AI_MODE_FORBIDDEN = ("base_url", "api_key", "model", "url")


@app.put("/api/ai/mode")
def api_ai_mode_put(payload: dict) -> dict:
    """B2.6：切模式。只改进程内内存，不写 .env、不写任何数据库（B2.7 / B2.10）。

    错误形状用全仓统一的 {"detail": ...}，没有采用 B2.6 写的 {"ok","reason"}：
    v5 第 27~28 行要求全仓错误一律 detail，这条偏差在 PR 里说明。
    """
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    for key in _AI_MODE_FORBIDDEN:
        if key in payload:
            raise HTTPException(status_code=400,
                                detail=f"不接受字段 {key}：这个接口只收 mode 枚举")
    mode = payload.get("mode")
    if mode not in ("auto", "cloud", "local"):
        raise HTTPException(status_code=400, detail="mode 只能是 auto / cloud / local")
    try:
        return chat_stream.set_ai_mode(mode)
    except chat_stream.ModeNotAvailable as exc:
        # ai.set_mode 还没交付（PR-2）：明确告诉调用方，而不是假装切换成功
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------- 静态页面

@app.get("/")
def index() -> FileResponse:
    return FileResponse(FRONTEND / "index.html")


# finora 的 index.html 里用的是 ./assets/... 相对路径，
# 页面在 /，所以资源就落在 /assets/... 上
app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")
