# =============================================================================
# 【现行契约指针 · 2026-12-06】
# 本文件按时间累积，不是「末尾一节覆盖全文」：v7 新增 metric 值 month_ranking、
# 给 parse_question 加可选月参、补路由词表与「年份/时长不算金额」，其余条款不变。
# 实现优先级：v7 明确写到的以 v7 为准；v7 未覆盖的，取 v6 → v5 → v4 → v3 → v2 → v1
# 中最近且未被作废的条款。v6 已作废 v3 第 12 条与 v5 九 B-4。
# 特别提醒：v1 写「金额一律 float」，v2 起改为整数「分」，v5、v6、v7 继续沿用整数分。
# =============================================================================

"""contract.py —— 接口契约（组长维护，谁都不准私自改）

两套契约：一套是 HTTP 接口，一套是 Python 函数。
两边都定死了，A 写前端、B/C 写后端，才能同时开工。

============ 一、HTTP 接口 ============
日期一律 'YYYY-MM-DD'，月份一律 'YYYY-MM'，金额一律 float。

POST   /api/parse            请求 {text}
                             返回 {day, amount, category, note, source}
POST   /api/transactions     请求 {day, amount, category, note}
                             返回 {id, day, amount, category, note}
GET    /api/transactions     查询 ?limit=20
                             返回 {items: [{id, day, amount, category, note}], count}
DELETE /api/transactions/{id}
                             返回 {deleted: true, id}
GET    /api/summary          查询 ?month=2026-11
                             返回 {month, total, count}
GET    /api/categories       返回 {items: [{category, amount}]}
POST   /api/query            请求 {question}
                             返回 {answer, understood: {from, to, category, metric}}
GET    /api/budget           查询 ?month=2026-11
                             返回 {month, budget, used}
PUT    /api/budget           请求 {month, amount}
                             返回 {month, amount}

错误一律返回 {"detail": "人话说明"}，状态码 400/404/500。
前端只认 detail，不认别的字段名。

============ 二、Python 函数 ============

parser.py（B 负责）
-------------------
parse_text(text, today=None) -> dict
    {day, amount, category, note, source}
    day      'YYYY-MM-DD'
    amount   float 或 None（认不出来用 None，不要用 0 冒充）
    category CATEGORIES 的键，或 "其他"

parse_question(text, today=None) -> dict
    {from, to, category, metric, source}
    category 类别名或 None
    metric   "sum" | "count" | "ranking"

db.py（C 负责，全项目唯一写 SQL 的地方）
----------------------------------------
init_db() -> None
add_row(day, amount, category, note) -> int          返回新建的 id
list_rows(limit=20) -> list[dict]                    每项五个键
delete_row(tx_id) -> int                             返回删除行数
category_totals() -> dict                            {类别: 金额}
month_summary(month) -> tuple                        (总额, 笔数)
query_sum(day_from, day_to, category=None) -> tuple  (总额, 笔数)
query_ranking(day_from, day_to, limit=5) -> list     [(类别, 金额)]
get_budget(month) -> float | None
set_budget(month, amount) -> None
"""

# =============================================================================
# 契约 v2 · 2026-11-18
#
# 下面这一份取代上面的 v1。v1 原文保留在上面只作对照，实际开发一律以 v2 为准。
# 相对 v1 的六处变化：
#   1. 金额一律整数「分」，不再用 float 元
#   2. 流水新增 type（收支）和 merchant（商家）两个字段
#   3. 类别扩到 8 个（7 个有词表的 + 「其他」兜底），收入固定用「收入」
#   4. 预算按 (月份, 类别) 存，支持按类别设限额
#   5. 接口 9 条 → 11 条（新增 /api/trend、/api/meta）
#   6. parse 的返回值用 understood 取代 v1 的 source
# =============================================================================

"""
============ v2 一、口径（写死，谁都不能自己改）============

日期    'YYYY-MM-DD' 字符串，必须补零。'2026-11-5' 会让那笔账静默漏掉
月份    'YYYY-MM' 字符串
金额    整数「分」，永远正数。12.5 元存成 1250，显示时前端 /100
类别    支出：CATEGORIES 的键，或 "其他"；收入：固定 "收入"
收支    type 只有 'expense' / 'income' 两个值，小写，不缩写
空值    认不出来的必填值用 null（只出现在响应里），不要用 0 或 "" 冒充
错误    一律返回 {"detail": "人话说明"}，状态码 400 / 404 / 500
       前端只认 detail，不认别的字段名

为什么金额用整数分：REAL 是浮点数，0.1 + 0.2 = 0.30000000000000004。
攒几百笔账之后 sum(amount) 会出现 832.9999999 这种数，前端显示成
「本月支出 832.9999999 元」。用整数分从根本上没有这个问题。

为什么收入不分小类：如果收入也分「生活费 / 兼职 / 红包」，就要维护
第二套类别表，category_totals 要按 type 分开算，图表颜色也要两套。
收入本来就是每月一两笔，收益不大。以后真要分，加常量就行。


============ v2 二、HTTP 接口（11 条）============

1. POST /api/parse —— 解析一句话
   请求 {"text": "昨天打车 23 块"}
   返回 {"day": "2026-11-16", "amount": 2300, "type": "expense",
         "category": "交通", "merchant": "", "note": "昨天打车 23 块",
         "understood": {"day": true, "amount": true, "type": true,
                        "category": true, "merchant": false}}
   understood 固定五个布尔键：day / amount / type / category / merchant。
   true = 这句话里确实认到了该字段；false = 用了默认值（默认今天、默认
   expense、没认出类别或商家），前端把 false 的字段标黄让用户补。
   五个键一个都不能少返回。
   amount 认不出来时返回 null 配 "amount": false，前端据此标红让用户补，
   而不是显示「花费 0 元」。

2. POST /api/transactions —— 记一笔
   请求 {"day": "2026-11-16", "amount": 2300, "type": "expense",
         "category": "交通", "merchant": "", "note": "打车"}
   返回 {"id": 17, "day": ..., "amount": ..., "type": ..., "category": ...,
         "merchant": ..., "note": ...}
   必填 day / amount / type / category，缺任何一个 → 400。
   merchant、note 缺省为 ""。

3. GET /api/transactions —— 流水页（查询参数全部可选）
   limit=20   必须夹在 1~100，limit=0 和 limit=-1 都要被纠正
   offset=0   分页起点
   month='2026-11'   只取这个月
   category='all' 或类别名
   type='expense' / 'income'，不传表示都返回
   q   在 merchant 和 note 里模糊搜
   返回 {"items": [{...}], "count": 本次返回几条, "total": 符合条件的总数}
   count 和 total 不是一回事，分页要靠 total 算页数。

4. DELETE /api/transactions/{id}
   返回 {"deleted": true, "id": 17}；id 不存在 → 404 + detail

5. GET /api/summary?month=2026-11 —— 总览页顶部
   返回 {"month": "2026-11", "expense": 83200, "income": 300000,
         "balance": 216800, "count": 24}
   balance = income - expense，可以为负。count 是笔数（支出+收入）。
   没有数据时返回 0，不返回 404。

6. GET /api/categories?month=2026-11&type=expense —— 分析页柱状图
   返回 {"month": ..., "type": ...,
         "items": [{"category": "餐饮", "amount": 12000, "count": 8}, ...]}
   必须返回全部 8 个类别，没有记录的返回 0，不许少返回。
   GROUP BY 只对存在的行分堆，没记录就没有那一堆，前端柱子会凭空少几根
   而且不报错。补零由 main.py 做，db.py 只返回库里有的。

7. GET /api/trend?month=2026-11 —— 分析页折线图
   返回 {"month": ..., "items": [{"day": "2026-11-01", "amount": 12000},
                                 {"day": "2026-11-02", "amount": 0}]}
   按天返回，缺的天也要有、值为 0，一天不能少。理由同上。

8. POST /api/query —— AI 查账
   请求 {"question": "这个月吃饭花了多少"}
   返回 {"answer": "2026-11 餐饮共花了 120.00 元，8 笔。",
         "understood": {"from": "2026-11-01", "to": "2026-11-30",
                        "category": "餐饮", "type": "expense",
                        "metric": "sum"},
         "data": {"amount": 12000, "count": 8}}
   understood 是「我怎么理解你这句话的」，data 是原始数字。拆开是因为
   前端要能显示理解结果——用户问「上个月打车」，解析成「本月」时他能看出来。
   只有一段 answer 字符串的话，错了也看不出错在哪。
   metric 只有 'sum' / 'count' / 'ranking' 三个值。
   注意：这里的 understood 是「解析出来的实际值」，给前端显示系统理解用；
   parser.parse_question 返回的 understood 是布尔置信标记。同名不同用。

9. GET /api/budget?month=2026-11 —— 预算页
   返回 {"month": ..., "items": [
         {"category": "all",  "budget": 170000, "used": 83200, "ratio": 0.489},
         {"category": "餐饮", "budget": 12000,  "used": 12000, "ratio": 1.0}]}
   budget 为 null 表示这个类别没设预算，这时 ratio 也是 null，前端显示
   「未设预算」而不是算出 Infinity。ratio 由后端算好，别让前端再除一次。
   'all' 那条一定返回，即使用户没设总预算，返回 budget: null。
   分类条目只返回用户设过的那几个。

10. PUT /api/budget —— 设置预算
    请求 {"month": "2026-11", "category": "餐饮", "amount": 12000}
    返回同请求。category 必须是 'all' 或 ALL_CATEGORIES 里的一个，否则 400。
    用 PUT 不用 POST，因为「把这个位置设成这个值」，重复调结果一样。

11. GET /api/meta —— 前端启动时读一次
    返回 {"categories": [{"key": "餐饮", "label": "餐饮"}, ...],
          "income": "收入", "today": "2026-11-18"}
    类别的中文名、收入常量、今天是几号，这三样前端都要用。不给这条接口，
    前端就得硬编码一份，于是有了两份真相：后端加了「学习教育」，
    前端不知道，柱子少一根。


============ v2 三、Python 函数 ============

parser.py（B 负责）
-------------------
CATEGORIES   dict   7 个支出类别，键是中文，值是关键词列表
OTHER        str    "其他"，兜底类别，没有关键词，所以不放进 CATEGORIES
INCOME       str    "收入"，收入类别，单值不分类
ALL_CATEGORIES list CATEGORIES 的 8 个键（含「其他」），前端画图用

cn_to_int(text) -> int | None
    中文数字转整数。「三十」→ 30，「二十三」→ 23，不是数字返回 None。

_find_date(text, today) -> str
    从一句话里认日期，返回 'YYYY-MM-DD'。要认：显式日期（2026-11-13、
    11月13日）、今天、昨天、前天、明天。都不认就是 today。
    注意：认出来的日期片段必须从文本里抠掉，否则会被当成金额。

_find_range(text, today) -> (str, str)
    从问题里认时间区间。要认：本月/这个月、上个月（自然月，不是近 30 天）、
    最近 30 天、上周、本周、今天。都认不出来默认本月。
    「上个月」必须是 10-01 ~ 10-31，不是 today-30 天。

parse_text(text, today=None) -> dict
    {day, amount, type, category, merchant, note, understood}
    amount 是整数分；认不出来用 None，不要用 0 冒充
    category 是 CATEGORIES 的键，或 "其他"
    understood 五个布尔键：day / amount / type / category / merchant，
    true = 认到了，false = 用了默认值。与 HTTP 第 1 条完全一致。

parse_question(text, today=None) -> dict
    {from, to, category, type, metric, understood}
    category 为 None 表示不限类别；metric 是 'sum' / 'count' / 'ranking'
    understood 五个布尔键：from / to / category / type / metric，
    true = 这句话里显式认到了，false = 用了默认值（默认本月、默认 expense、
    默认 sum）。注意它和 HTTP 第 8 条响应里的 understood 同名不同用：
    那个是解析出来的实际值，这个是置信标记。

db.py（C 负责，全项目唯一写 SQL 的地方）
----------------------------------------
表结构：

    CREATE TABLE IF NOT EXISTS transactions (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        day      TEXT    NOT NULL,              -- 'YYYY-MM-DD'，必须补零
        amount   INTEGER NOT NULL,              -- 单位：分，永远正数
        type     TEXT    NOT NULL,              -- 'expense' / 'income'
        category TEXT    NOT NULL,
        merchant TEXT    NOT NULL DEFAULT '',   -- 没认出来存空串，不存 NULL
        note     TEXT    NOT NULL DEFAULT ''
    )

    CREATE TABLE IF NOT EXISTS budgets (
        month    TEXT    NOT NULL,              -- 'YYYY-MM'
        category TEXT    NOT NULL,              -- 类别键，或 'all' 表示总预算
        amount   INTEGER NOT NULL,              -- 单位：分
        PRIMARY KEY (month, category)
    )

为什么 amount 永远存正数：用负数表示支出的活，sum(amount) 得到的是
「结余」不是「支出」，每个统计函数都要记得加 where type='expense'，
忘一次就错一次。存正数之后统计时显式选边，不可能忘。

为什么 merchant 默认空串不用 NULL：NOT NULL 只挡 NULL 不挡空串，
既然空串能进库，就统一用空串，前端判断 if (merchant) 就够了。

13 个函数：

init_db() -> None
    建表，重复调用不报错。

add_row(day, amount, type, category, merchant, note) -> int
    返回新 id。amount 是整数分，函数内不做任何 /100。

list_rows(limit=20, offset=0, month=None, category=None, type=None, q=None)
        -> list[dict]
    按 day 倒序、id 倒序。q 在 merchant 和 note 里模糊搜。

count_rows(month=None, category=None, type=None, q=None) -> int
    和 list_rows 同样筛选条件下的总数，给分页算 total。

delete_row(tx_id) -> int        返回删除行数（0 或 1）

category_totals(month=None, type='expense') -> dict
    {类别: 金额}。只返回库里有的，不补零——补零是路由层的事。

month_summary(month) -> tuple   返回 (expense, income, count)

daily_totals(month, type='expense') -> list
    [(day, 金额)]，只返回有记录的天，不补天。

query_sum(day_from, day_to, category=None, type=None) -> tuple
    (总额, 笔数)

query_ranking(day_from, day_to, limit=5, type='expense') -> list
    [(类别, 金额)]

get_budget(month, category) -> int | None
    单位分；没设过返回 None。

set_budget(month, category, amount) -> None
    用 ON CONFLICT(month, category) DO UPDATE，禁用 INSERT OR REPLACE。

list_budgets(month) -> list[dict]
    一次取出这个月所有预算行。

写 db.py 的三条纪律（审代码时逐条查）：
    一、amount 进出都是整数分，函数内不做任何 /100，换算只在前端
    二、所有 sum(amount) 前面必须有 where type = ?，漏一次收支就混了
    三、category_totals 和 daily_totals 都不补零、不补天，那是路由层的活


============ v2 四、改动规则 ============

1. 这个文件只有组长能改。别人有意见在 issue 里提，不要直接改。
2. 任何人改完后端，本地先跑一遍，确认 11 条接口的行为和这里写的一致。
3. 契约改了就是 v3，要重新广播，不许在 v2 上偷偷改细节。
4. 每人只能改自己负责的那个文件：
       contract.py         组长
       backend/main.py     组长
       backend/db.py       C
       backend/parser.py   B
       frontend/           A
   谁都不许改别人的文件。这既是避免冲突，也是 review 的前提。
"""

# =============================================================================
# 契约 v3 · 2026-11-26
#
# 本段取代 v2。v1 / v2 原文保留在上面只作历史对照，实际开发一律以 v3 为准。
# v3 只加了两件 AI 相关的事，v2 的 11 条接口、字段形状、表结构、金额单位一个都没改：
#   1. 新增第 12 条 POST /api/receipt（小票图片 → 一笔流水草稿）
#   2. 第 8 条 /api/query 的 answer 允许由模型改写（数字仍来自规则层）
# =============================================================================

"""
============ v3 一、口径补充 ============

（v2 第一节全部继续有效，下面三条是新增总则）

AI 是可选能力，默认关闭
    AI_ENABLED=0 时三条 AI 入口的行为与 v2 完全一致：
    /api/parse 原样返回 parser 的结果、/api/query 返回规则答案原文、
    /api/receipt 返回 500（AI 未开启）。不用 AI 时不需要配任何变量。

模型不参与算术
    金额、笔数、日期区间只能来自 parser 或 db。模型只做两件事：
    从一句话里补字段、把已经算好的结果写成一两句中文。
    「模型自己算出来的数字」一律算 bug，不是特性。

AI 不写库
    AI 只产出草稿（parse 形状），写库仍然只走 POST /api/transactions。
    小票识别同理：返回草稿，用户确认后前端再提交。


============ v3 二、HTTP 接口 ============

v2 的 11 条接口全部不变。第 8 条补充 answer 规则，并新增第 12 条。

8. POST /api/query —— AI 查账（补充）
   请求与响应形状和 v2 第 8 条完全一致，变的只是 answer 怎么来：

   - answer 由 backend.ai.compose_answer(question, parsed, data, fallback) 生成；
   - 数字护栏：改写后的回答里出现的数字，必须已经在规则答案 fallback 里出现过，
     否则判为编造，整句退回 fallback；
   - 超过 120 字、空字符串、模型超时、401、返回不是 JSON 等任何异常，
     一律逐字返回 fallback，/api/query 仍然 200；
   - AI_ENABLED=0 时与 v2 逐字一致。
   understood 和 data 仍然由 parser / db 产出，模型不碰。

12. POST /api/receipt —— 小票图片识别（新增）
   请求：multipart/form-data，文件字段名固定为 file
   校验顺序（前三条在路由层，返回 400）：
     1. Content-Type 必须 image/*；
     2. 文件内容不能为空；
     3. 文件不能超过 5MB（5 * 1024 * 1024 字节）。
   路由层通过后再按文件头（魔数）判真实格式，只认 PNG / JPEG / WebP，
   不信浏览器声明的 Content-Type。
   返回 200：与 POST /api/parse 完全相同的 7 个键，不多不少：
     {"day": "YYYY-MM-DD", "amount": 整数分或 null, "type": "expense|income",
      "category": "类别", "merchant": "", "note": "小票说明",
      "understood": {"day": bool, "amount": bool, "type": bool,
                     "category": bool, "merchant": bool}}
   500 + {"detail": "人话"} 的四种情况：
     - AI 未开启（AI_ENABLED=0）；
     - 视觉模型没配置（缺 AI_VISION_* 且主配置没填）；
     - 模型超时 / 报错 / 返回非 JSON；
     - 图片里没有小票内容（合计金额和商户都认不出）。
   一期只返回一笔（合计金额那一笔），多商品拆分不在本轮；返回的是草稿，
   不写库，前端确认后走 POST /api/transactions。
   响应里不允许出现 items 这类额外字段；要在 200 里多返回字段，必须先升 v4。


============ v3 三、Python 函数 ============

parser.py / db.py 的函数与表结构全部沿用 v2，不重复。新增一个模块：

ai.py（AI 负责人，单文件，只有这个文件归 AI 负责人改）
--------------------------------------------------------
maybe_fill(text, parsed) -> dict
    解析兜底。输入输出都是 parser.parse_text 的同形状 dict。
    AI 关闭、未触发、模型失败时原样返回 parsed（fail-open），/api/parse 永远 200。

ocr_receipt(image_bytes, mime) -> dict
    小票图片 → 与 parse 同形状的一笔流水（7 键）。
    失败统一 raise AIError，由 main.py 翻译成 500 + detail。
    amount 必须是整数分，禁止 float 元。

compose_answer(question, parsed, data, fallback) -> str
    把规则答案改写成一两句中文。任何异常 return fallback。
    返回纯字符串，不超过 120 字。

内部约定（改 ai.py 的人自己守）：
    - 不 import backend.db、不写库；数字只用传进来的 data / fallback；
    - understood 为 true 的字段不覆盖；safe 策略下 AI 补了值也保持 false；
    - key 只放环境变量或仓库根 .env，不进代码、不进日志、不进 PR。


============ v3 四、改动规则 ============

v2 第四节继续有效；其中第 3 条「契约改了就是 v3」由本节第 7 条取代，
其余照旧。文件归属表更新为：

       contract.py         组长
       backend/main.py     组长
       backend/ai.py       AI 负责人
       backend/db.py       C
       backend/parser.py   B
       frontend/           A

新增三条：
5. main.py 的三处 AI 接线由组长维护，AI 负责人不改 main.py；
6. ai.py 可以加可选调试参数（如 today / config / client），但必填参数和返回
   形状不能变；要改必填参数，先升契约；
7. 契约改了就是 v4，要重新广播，不许在 v3 上偷偷改细节。
"""

# =============================================================================
# 契约 v4 · 2026-11-29
#
# 本段取代 v3。v1 / v2 / v3 原文保留在上面只作历史对照，实际开发一律以 v4 为准。
# v4 只加了一件新事，v3 的 12 条接口、字段形状、表结构、金额单位一个都没改：
#   1. 新增第 13 条 POST /api/chat：单轮意图路由（查账 / 记账草稿 / 闲聊）
#   2. 第 8 条的数字护栏细化：日期段不再算数字来源（「必须出现过」的口径不变）
# =============================================================================

"""
============ v4 一、口径补充 ============

（v2 第一节、v3 第一节继续有效，下面四条是新增）

路由先规则、后模型
    能由规则判定的，不调模型：
      - 含问句词（多少 / 几笔 / 哪类 / 最高 / 排行 / 预算 / 超支 / 趋势 /
        占比 / 对比 / 结余 / 余额 / 明细 / 统计 / 分析）或问号 → 查账；
      - 否则 parse_text 的 amount 不为 null → 记账草稿。
    两者都不成立才调模型判 action。词表由 main.py 维护，可增不可减；
    增删词条必须同步改本段验收用例，并重新广播。

模型只做路由，不做字段
    plan_chat 只返回 action（query / record / chat）三选一。
    区间、类别、金额、笔数一律由 parser / db 产出，模型不碰。
    v3 的「模型不参与算术」继续有效。

模型不可用一律降级为闲聊，禁止默认查账
    AI 关闭、超时、401/403、坏 JSON、action 不在枚举内，一律返回
    kind=chat 的提示语，HTTP 200。绝对不允许「猜不准就查本月全部支出」，
    那正是 v4 要修正的行为。

上下文最小化
    传给模型的 context 只允许：月份、类别名列表、是否设置预算。
    金额、流水明细、商户名一律不进 context（隐私 + 防止诱导算数）。

============ v4 二、HTTP 接口 ============

v2 的 11 条、v3 的第 12 条全部保留，形状不变。新增第 13 条。

13. POST /api/chat —— 单轮意图路由（新增）
    请求 JSON：
      {"question": 非空字符串, "month": "YYYY-MM" 可选}
    month 只在「查账分支的 parse_question 没认出区间」时用作默认月份；
    不传则用服务器当天所在月。格式不是 YYYY-MM 返回 400。

    400 只有两种：question 缺省、不是字符串、或 strip 后为空；
    month 传了但不是 YYYY-MM。
    其余任何失败一律 200 + 兜底，不返回 500。

    响应必有 "kind"，三选一：

    1) {"kind": "query",
        "answer": 字符串,
        "understood": 与 POST /api/query 同形,
        "data": 与 POST /api/query 同形}
       与 POST /api/query 的响应字段逐一相同，前端可直接复用渲染。
       answer 的生成与护栏规则同 v3 第 8 条 + 本段第四节。

    2) {"kind": "draft",
        "answer": "生成 N 笔草稿，请核对金额和分类。",
        "drafts": [每项与 POST /api/parse 的 7 键完全同形]}
       拆分在 main.py：按 [，,、；;\n] 切分，每段 parse_text，
       再逐段 maybe_fill；不交给模型切分。drafts 至少 1 项。
       只产出草稿，不写库；确认后前端仍走 POST /api/transactions。

    3) {"kind": "chat", "answer": 字符串}
       闲聊、听不懂、模型不可用都用这一种。

    路由判定顺序（main.py 实现，固定，不允许前端重排）：
      a. 含问句词或问号 → query（不调模型）；
      b. parse_text.amount 不为 null → draft（不调模型）；
      c. 其余调 ai.plan_chat：query → 走 a 的查账流程；
         record → 走 b 的草稿流程（金额可能仍为 null，属 parser 边界）；
         chat → 直接返回；
      d. plan_chat 失败 → kind=chat 提示。

============ v4 三、Python 函数 ============

parser.py / db.py 不变。ai.py 新增一个入口，其余三个函数签名不变：

plan_chat(question, context) -> dict
    单轮意图路由。context 固定为
      {"month": "YYYY-MM", "categories": [类别名...], "has_budget": bool}
    成功返回 {"action": "query" | "record" | "chat"}，不得包含其它字段。
    AI 关闭 / 缺配置 / 超时 / 返回非 JSON / action 非法 → raise AIError，
    由 main.py 转成 kind=chat 兜底（HTTP 200）。
    context 里禁止出现金额、流水明细、商户名。

============ v4 四、数字护栏细化 ============

（v3 第 8 条「改写后的数字必须已在 fallback 出现过」继续有效，本节把
「算不算出现过」说死，防止日期数字被当成金额）

    允许集合只从 fallback 的「金额 / 笔数」里抽：
      - 先把 fallback 里的日期段 \\d{4}-\\d{2}-\\d{2} 剔除；
      - 金额必须带「元」或写成两位小数；笔数必须带「笔 / 条」；
      - 模型答案里出现集合之外的数字，整句退回 fallback。
        包括 30.00 与日期里的 30 数值相等的巧合，也必须退回。

    回归用例：data={"amount": 2731, "count": 1}，
    fallback="2026-11-01 到 2026-11-30，支出共 27.31 元，1 笔。"，
    模型回"支出共 30.00 元，1 笔" → 必须退回 fallback。

============ v4 五、改动规则 ============

v2 第四节、v3 第四节继续有效，文件归属不变。新增三条：

8. /api/chat 的路由与问句词表由组长维护；词表改动视同契约改动，要重新广播；
9. plan_chat 的提示词、JSON 解析、重试都在 ai.py 内，AI 负责人不改 main.py；
10. 前端接 /api/chat 后，不得再在浏览器里猜意图（classifyChatInput 一类必须删除）；
    旧接口 /api/parse、/api/query 保留，供调试与回滚。
"""

# =============================================================================
# 契约 v5 · 2026-11-29
#
# 本段取代 v4。v1–v4 原文保留在上面只作历史对照，实际开发一律以 v5 为准。
# v5 只加一件新事，v4 的 13 条接口、字段形状、表结构、金额单位一个都没改：
#   1. 新增第 14 条 GET /api/export：把流水导出成 CSV（整库或按月）
# =============================================================================

"""
============ v5 一、口径补充 ============

（v2–v4 第一节继续有效，下面六条是新增）

导出是出站，备份是兜底
    备份 = 整库 .db 副本，目的是坏了能原样恢复，用 Connection.backup()；
    导出 = CSV，目的是人看 / 交给 Excel / 发给别人。CSV 不含表结构，
    不能当备份用；.db 也不作为导出格式。两者互不替代。

只导出流水，不导出预算
    V5 导出的是 transactions 表；budgets 表不在导出范围。

不鉴权是明确决定，不是遗漏
    本项目是个人使用，V5 的 /api/export 不加登录、不加 token。
    代价：服务一旦通过公网隧道暴露，任何拿到地址的人都能下载整库。
    使用口径：平时仅本机；联调期可临时开 Cloudflare Tunnel 给组员用，
    联调结束必须停掉隧道或禁用 Public Hostname。若将来要长期多人/公网
    使用，必须升 v6 加鉴权，禁止在 v5 上偷偷加半套。

只做 CSV，不做 xlsx
    xlsx 需要新依赖和表格样式决策，V5 不做。CSV 用标准库 csv 模块生成。

编码固定 UTF-8 带 BOM（utf-8-sig）
    否则 Excel 打开中文是乱码。响应头 charset 写 utf-8。

金额在导出时转成元
    库里 amount 是整数分；CSV 输出元、固定两位小数。
    这个转换只在导出这一处做，页面显示逻辑不变。

============ v5 二、HTTP 接口 ============

v2–v4 的 13 条全部保留，形状不变。新增第 14 条。

14. GET /api/export —— 导出流水 CSV（新增）
    查询参数：
      month: "YYYY-MM" 可选。不传 = 整库；传了 = 该月。
      其余筛选参数（category/type/q）V5 不支持，传了忽略。
    成功：200
      Content-Type: text/csv; charset=utf-8
      Content-Disposition: attachment; filename="ledger-all.csv"
        按月时 filename="ledger-YYYY-MM.csv"
    行顺序：day 升序，同一天按 id 升序（人读时从早到晚）。
    列（固定 6 列，中文表头）：
      日期,类型,类别,金额(元),商家,备注
      类型值翻译成「支出 / 收入」；金额 = 分 / 100，两位小数。
    空结果：200，只有表头一行，不返回 404。
    400 只有一种：month 传了但不是 YYYY-MM。
    不依赖 AI：AI_ENABLED=0 时行为不变。

============ v5 三、Python 函数 ============

parser.py / ai.py 不变。main.py 新增路由。db.py 只新增一个函数：

export_rows(month=None) -> list[dict]
    返回全部符合条件的流水，不分页。
    每项固定 7 键：id, day, amount, type, category, merchant, note。
    month 为空 = 全部；排序 day ASC, id ASC。
    SQL 仍只写在 db.py；main.py 不拼 SQL。

============ v5 四、前端约定 ============

- 导出按钮放在流水/设置页，点击后请求 /api/export（带当前月份或不带）。
- 用 fetch 取响应，转 Blob 后触发下载；不要新开窗口直接拼 URL，
  否则失败时用户看不到提示。
- 下载失败（非 200）给一行提示，不弹草稿、不写库。
- AI 关闭时按钮仍可用。

============ v5 五、验收用例 ============

1. 不传 month：下载文件包含全部流水，行数 = count_rows()。
2. month=2026-11：只含该月，行数 = count_rows(month="2026-11")。
3. 空月份：200，文件只有表头。
4. month=2026-13 或 2026-1：400。
5. Excel 打开中文表头与商家名不乱码。
6. 金额与页面显示一致（如库里 1400 → 14.00）。
7. AI_ENABLED=0 时仍可导出。

============ v5 六、改动规则 ============

v2 第四节、v3 第四节、v4 第五节继续有效。新增四条：

11. /api/export 的路由、响应头、CSV 拼装由组长写在 main.py；
12. db.export_rows 由 C 实现，只改 db.py，不碰 main.py / contract.py；
13. 导出按钮由 A 实现，只改前端；接口形状不一致时找组长改契约，不自行适配；
14. 禁止把导出做成“前端循环调 /api/transactions 拼 CSV”，数据出口只有一个。


============ v5 七、数据库迁移失败口径（2026-11-29 拍板） ============

db.init_db() 内部执行版本化迁移（PRAGMA user_version）。迁移失败时抛 RuntimeError，
main.py 启动阶段只捕获 NotImplementedError，因此：

- 迁移失败 = 服务启动失败，不会带着半迁移的库对外提供服务。这是有意设计（fail-fast）。
- 恢复顺序：停服务 → 用 data/backup/ 下最近一份备份覆盖 data/ledger.db
  → 回退到出问题那次提交之前的代码。
- 迁移只允许加法（新增表 / 新增列），禁止改列类型、删列、删库；
  以后加列 = 新版本号 + 一条迁移。
- 若将来认为“启动失败”代价过高，要改成“记日志 + 继续用旧版本”，
  必须升契约版本，并在 PR 里写明。

============ v5 八、/api/chat 草稿切分口径（2026-11-30，覆盖 v4 第 13 条第 2 项） ============

v4 第 13 条写的是「按 [，,、；;\n] 切分，每段 parse_text」。实测会产出无金额草稿：
「曾博燊去吃了黄金猪脚饭，花了10000块」被切成两笔，第一笔 amount 为空，
前端金额必填校验会把整单卡住。补充规则，与 v4 冲突时以本节为准：

1. 切分后，不含金额的片段不单独成笔，合并到下一个含金额的片段再整体解析；
2. 末尾仍不含金额的片段，合并到前一笔；
3. 合并后再逐段 parse_text + maybe_fill，drafts 里每一笔的 amount 必须非 null；
4. 整句都认不出金额时，返回 kind=chat，answer 提示「没在句子里找到金额」，
   不返回空金额的 drafts。

============ v5 九、口径补充 ============

（v2–v5 第一节继续有效，下面七条是新增）

流式是第 13 条的「看得见过程」版本，不是新语义
    同一句话走 /api/chat 和 /api/chat/stream，kind 必须一致（除第六条修订）。
    两条通道共用一套判定顺序、一套问句词表、一套草稿切分规则（v5 第八节）。
    区别只有三个：过程事件、逐字输出、多轮历史。
    禁止为了流式另写一套意图判断 —— 那是 v4 第 10 条禁止前端猜意图的同类错误。

先算数，后说话
    任何数字在进入模型之前必须已经由 db 算出，并通过 tool_result 事件发给前端。
    模型在 delta 里说的数字，必须能在本轮的 tool_result 里找到；
    找不到 → 发 replace 事件把整段换成规则答案，并附带 notice(code=guard)。
    这条是 v3「模型不参与算术」在流式场景下的具体化。

会话历史是可选能力，且与账本物理隔离
    不给 session_id 就新开一条会话，id 由服务端生成并在第一个 session 事件里下发。
    会话历史存 data/sessions.db，账本存 data/ledger.db，两个文件互不引用：
    删掉 sessions.db 只丢聊天记录；ledger.db 的备份/迁移/导出完全不受影响。
    /api/sessions 系列不参与 /api/export，不进 CSV，也不进 data/backup。

事件只增不改
    事件类型一旦广播出去，字段不许删、不许改语义；要加字段必须升版本。
    前端遇到不认识的事件必须忽略，不许抛错、不许整条流中断。

AI 关闭时流式仍然可用
    AI_ENABLED=0：不发 delta，跳过 stage 的模型环节，规则答案一次发完 + done。
    HTTP 仍然 200，事件序列仍然完整（缺 delta 不算违约）。
    详见本段第七节降级矩阵。

闲聊不再劝人记账
    kind=chat 的答案由模型正常生成，不限 1~3 句，篇幅按问题需要。
    禁止在闲聊答案里主动推销「你可以记一笔」「你可以问我花了多少」这类引导，
    也不许附记账示例；只有用户主动问起才答。
    唯一的硬约束：闲聊答案里不得出现金额 / 笔数（正则见第三节 _MONEY_CLAIM_RE），
    出现即判违约，回落静态提示 —— 因为闲聊没有 tool_result 可以核对。

护栏只标记，不替换（query 分支）
    tool_result 与最终答案不一致时：先发 notice 把差异说清楚，再决定是否 replace。
    绝不允许「悄悄把用户的数字改掉」而不留痕。

============ v5 九、HTTP 接口（15~20 条，新增） ============

v2–v5 的 14 条全部保留，形状不变。以下 6 条全部新增。

15. POST /api/chat/stream —— 流式意图路由 + 会话（新增）
    请求 JSON：
      {"question": 非空字符串,
       "month": "YYYY-MM"          可选，同第 13 条,
       "session_id": "..."         可选，不给 = 新会话}
    session_id 只允许 [A-Za-z0-9_-]{1,32}，由服务端生成，前端不得自造。
    400（仅三种）：question 空 / month 不是 YYYY-MM / session_id 格式非法。
    其余任何失败一律 200 + 事件流内降级，禁止 500。
    AI_ENABLED=0 仍 200（见第七节）。

    响应头：
      Content-Type: text/event-stream
      Cache-Control: no-cache
      X-Accel-Buffering: no        （反代不许攒包）
      Connection: keep-alive

    帧格式固定为三行，data 必须是单行合法 JSON：
      event: <名字>
      data: <JSON>
      （空行结尾）

    事件表（顺序固定，done 必发且只发一次，error 事件不允许存在）：

      session      {"session_id": str, "round": 1..n}          第一个事件，必有
      stage        {"text": str}                               进度文案，0~n 个
      plan         {"kind": "query|draft|chat",
                    "by": "rule.question|rule.amount|model.plan|fallback",
                    "tool": str|null}                          判定结果，必有 1 个
      tool_call    {"tool": str, "args": {..}}                 query 分支，0~n
      tool_result  {"tool": str, "label": str,
                    "summary": str, "data": {..}}              query 分支，与 tool_call 配对
      draft        {"items": [parse 7 键...],
                    "total_amount": 整数分}                    draft 分支，必有 1 个
      delta        {"text": str}                               增量文本，0~n（AI 关闭时 0 个）
      notice       {"code": "guard|fallback|degraded|interrupted",
                    "text": str}                               提示，0~n
      replace      {"answer": str}                             整段替换此前所有 delta，0~1
      done         {"kind": "query|draft|chat", "round": int,
                    "ms": int, "result": {..} 或 "drafts": [..]}

    done.result 的形状与第 13 条对应分支逐字段相同（query 时含 answer/understood/data，
    chat 时含 answer）。前端拿 done 就能覆盖流式过程中的临时状态，不必依赖 delta。

16. GET /api/sessions —— 会话列表（新增）
    查询参数：limit，默认 50，夹在 1~200。
    返回 200：{"items": [{"id": str, "title": str, "created_at": "YYYY-MM-DD HH:MM:SS",
                          "updated_at": 同上, "turns": int}]}
    按 updated_at 倒序。title 取第一条用户消息前 20 字，空会话为「新对话」。

17. POST /api/sessions —— 新建空会话（新增）
    请求体可省略。返回 200：{"id": str, "title": "新对话"}。
    不写任何消息；用户第一句话到达前，它就是一个空壳。

18. GET /api/sessions/{id} —— 回放（新增）
    返回 200：{"id", "title", "created_at", "updated_at",
              "messages": [{"role": "user|assistant", "text": str,
                            "kind": "chat|query|draft", "payload": {...}|null,
                            "at": "YYYY-MM-DD HH:MM:SS"}]}
    payload 存的是当时那一轮的结构（query 的 {understood, data} / draft 的 items），
    回放时直接复原卡片，不重跑模型、不重查库。
    id 格式非法 → 400；不存在 → 404 + {"detail": "没有 id=xxx 的会话"}。

19. DELETE /api/sessions/{id} —— 删会话（新增）
    返回 200：{"deleted": true, "id": str}；不存在 → 404。
    只删 sessions.db 里的行，绝不触碰 ledger.db。

20. GET /api/health —— 自检（新增）
    返回 200：{"ai": {"enabled": bool, "mode": "cloud|stub|off",
                     "configured": bool, "model": str},
              "sessions": int, "ledger": {"transactions": int}}
    model 只返回模型名，任何情况下都不返回 key / base_url 里的凭据。

============ v5 九、Python 函数 ============

parser.py：不变（B 不改任何代码）。
db.py：不变（C 无需新增 SQL —— month_summary / category_totals / daily_totals /
       query_sum / query_ranking / list_budgets / count_rows / list_rows 已够用）。
       若将来加「按关键词搜流水」的专用函数，走 v5 七节的加法迁移。

ai.py（AI 负责人）新增两个入口，原有 4 个签名不变：
    chat_reply(question: str, history: list[dict] | None = None) -> str
        闲聊回答。history 每项 {"role": "user|assistant", "text": str}，
        最多 12 条、单条 500 字（超出截断，不报错）。
        AI 关闭 / 未配置 / 超时 / 401 / 非 JSON / 空答案 / 含金额笔数（_MONEY_CLAIM_RE）
        一律 raise AIError，由 main.py 回落静态提示（第 13 条 chat 分支仍 200）。
        返回纯字符串，不返回 JSON，不带 markdown 代码块围栏。

    chat_reply_stream(question: str, history: list[dict] | None = None) -> Iterator[str]
        逐段 yield 增量文本（不含 SSE 帧格式，只出纯文本片段）。
        首包前失败 raise AIError；首包之后中途失败 yield 一个空串表示中断，
        由 chat_stream.py 发 notice + replace，不向上抛。
        AI 关闭时 raise AIError（调用方按第七节降级）。
        内部不许自己加「元/笔」之类的话术，也不许改写调用方给的数字。

    护栏正则 _MONEY_CLAIM_RE（ai.py 内部常量，契约只约定语义）：
        命中「数字 + 元/块/角/分」「数字 + 笔/条」即判为声明了金额或笔数。
        纯数字（「2026 年」「3 个方法」）放行，避免误伤。

新增文件 backend/chat_stream.py（归属：组长；编排层，不做 HTTP 服务）
    chat_events(question, session_id, month, *, looks_like_question) -> Iterator[str]
        SSE 帧生成器。只 import ai / db / parser / chat_store，不自己拼账本 SQL。
        looks_like_question 由 main.py 传入，词表只有 main.py 一份（v4 第 8 条）。
    health() -> dict
        第 20 条的实现。
    内部约定：事件顺序由它保证；任何异常都要转成 notice + done，不许冒出生成器。

新增文件 backend/chat_store.py（归属：C；SQL 例外条款）
    **这是全项目第二个允许写 SQL 的文件**，只准读写 data/sessions.db，
    禁读 ledger.db、禁 join 账本表、禁出现在 /api/export 与 data/backup 里。
    init_sessions() -> None
    new_session() -> str                        id 为 12 位十六进制
    ensure_session(session_id) -> str           不存在则建（用于前端传来的旧 id）
    append(session_id, role, text, kind, payload=None) -> None
    context(session_id, turns=6) -> list[dict]  取最近 6 轮，供模型做多轮
    list_sessions(limit=50) -> list[dict]       第 16 条
    session_detail(session_id) -> dict | None   第 18 条
    delete_session(session_id) -> bool          第 19 条
    表结构：
      sessions(id TEXT PRIMARY KEY, title TEXT, created_at TEXT, updated_at TEXT)
      messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
               text TEXT, kind TEXT, payload TEXT, at TEXT)
    payload 用 JSON 字符串存，读出时 json.loads 失败按 null 处理（不许 500）。

============ v5 九、前端约定 ============

- 只认本节事件表；不认识的事件忽略。收到 done 之前不许把消息标成「已完成」。
- 流式请求用 fetch + ReadableStream 读，不用 EventSource：
  EventSource 只能 GET，而我们要 POST 带 body。CSP 的 connect-src 'self' 已允许。
- 允许在浏览器里拼接已收到的文本，但不许做数字换算：金额一律用 tool_result /
  draft / done 里的整数分，前端只除 100。
- 会话 id 只从 session 事件取；刷新页面后用 GET /api/sessions 恢复最近一条。
- 断流（用户切页、网络断）：保留已收到的文本，追加一行「连接中断，可重发」，
  不收 done，不留半截草稿。
- 新脚本必须放 assets/js/ 下并用 <script src> 引入：index.html 的 CSP 是
  script-src 'self'，内联脚本会被浏览器直接拦掉。
- 查账页会话条最多显示 8 条，超出只显示「查看全部」；删除要二次确认。

============ v5 九、验收用例 ============

1. curl -N POST /api/chat/stream {"question":"这个月花得最多的是哪类？"}
   → 事件序列 session→stage→plan(kind=query)→tool_call→tool_result→delta*→done
   → done.result.data 与 POST /api/query 同形，金额等于库里实际值。
2. {"question":"午饭25，打车18，书45"} → plan(kind=draft) → draft 事件 3 笔，
   total_amount=8800，与逐笔相加一致。
3. {"question":"通货膨胀是怎么形成的"} → plan(kind=chat) → delta 正常段落，
   不含「记一笔 / 记账 / 你可以问我」等引导语，不含「元 / 笔」的数字。
4. 同一 session_id 连发两轮，第二轮答案能接上第一轮话题（多轮上下文生效）。
5. GET /api/sessions → 刚聊的会话在列，updated_at 倒序。
6. GET /api/sessions/{id} → messages 条数 = 2×轮数，payload 能复原卡片。
7. DELETE /api/sessions/{id} → {"deleted": true}；再 GET → 404。
8. session_id="../../etc/passwd" 或 33 个字符 → 400，不落库。
9. month="2026-13" → 400；question="" → 400。
10. AI_ENABLED=0 重启：用例 1 仍出 tool_result + done（无 delta）；用例 3 只发
    notice(code=degraded) + done，前端显示静态提示，HTTP 全 200。
11. 模型乱说数字（把 tool_result 的 163 说成 193）：必须出现 notice(code=guard)，
    replace 后的答案与 tool_result 一致。
12. 删掉 data/sessions.db 再启动：服务正常，GET /api/sessions 返回空列表，
    ledger.db 的流水条数不变。

============ v5 九、改动规则 ============

v2 第四节、v3 第四节、v4 第五节、v5 第六节继续有效。新增六条：

15. 第 13 条 a 项修订：判问句词前先把问号去掉再判。
    「你觉得我该学点什么？」「那你说我先改哪件比较实在？」这类句子不再判查账，
    交给 plan_chat 判；真账本问题（「我是不是花超了？」）由模型判成 query。
    只改 a 项的触发条件，b/c/d 顺序不变。此修订**同时适用于 /api/chat**，
    两条通道口径必须一致（否则同一个问题在首页和查账页答案不同）。
16. chat_stream.py 的事件顺序、降级路径由组长负责；AI 负责人只交
    chat_reply / chat_reply_stream 两个函数，不碰事件层。
17. chat_store.py 归 C，但只许碰 data/sessions.db；往 ledger.db 写一个字节都算违约。
18. 前端只许改 frontend/finora-ai/**；新增 js 文件必须在 index.html 里用
    <script src> 引入，禁止内联脚本（CSP）。
19. 会话历史不做跨设备同步、不做云端备份；它就是本机 SQLite 文件。
20. 本节写死的事件名 / 字段名，前端不许自行改名适配（延续 v5 第 13 条精神）。

============ v5 九、降级矩阵 ============

| 场景 | /api/chat（第 13 条） | /api/chat/stream（第 15 条） |
| --- | --- | --- |
| AI_ENABLED=0 · 查账 | query 规则答案 | plan + tools + notice(degraded) + done，无 delta |
| AI_ENABLED=0 · 记账 | draft | plan + draft + done，无 delta |
| AI_ENABLED=0 · 闲聊 | 静态 CHAT_FALLBACK | plan(chat) + notice(degraded) + done |
| 模型超时 / 401 / 403 | kind=chat + 静态提示 | notice(degraded) + done，HTTP 200 |
| 流式中途断（首包后） | 不适用 | notice(interrupted)，已收文本保留，不发 done |
| 模型答案含编造数字 | answer 退回规则答案 | notice(guard) + replace |
| session_id 格式非法 | 不适用 | 400，不落库 |
| sessions.db 打不开 | 不适用 | 200，事件照发，notice(degraded)，不写历史 |

============ v5 九、增补 B-1：意图判定（决策 3，替换第 13 条 a~d）============

B1.1 判定顺序改为三档，**第 13 条 a~d 全部作废**，两条通道共用同一个 _chat_kind()：

    a. 记硬账（规则，0ms，不调模型）
       条件：parser.parse_text(question).amount 不为 None，**且** 句子不是问句形态
             （无问号，且不含账本疑问词）
       → 返回 draft（kinds=draft，by=rule.amount）

       反例（必须走 b，不许判记账）：「预算 500 够吗」
       —— parse_text 会把 500 认成金额，这是现行规则的真实 bug。

    b. 其余全部交给模型（ai.plan_chat）
       action=query → 查账（by=model.plan）
       action=record → 草稿（by=model.plan）
       action=chat  → 闲聊（by=model.plan）

    c. 模型不可用（AI_ENABLED=0 / 超时 / 401 / 403 / 坏 JSON / action 非法）
       → 规则兜底：含问号或账本疑问词 → query（by=rule.question）；
                    否则 chat（by=fallback）
       **绝不默认查账**（延续 v4 第 13 条 d 项精神）。

B1.2 为什么不是「规则优先」（实测数据，2026-11-30）

    24 句常规语料（8 查账 / 7 记账 / 9 闲聊）：模型 24/24 全对，平均 2.87s/句。
    13 句专挑规则死穴的难例：模型 8/13，但错的那几条规则**也一样错**：

      「今天几号了？」            规则必判查账（有问号），模型判 chat ✅
      「你觉得 7 和 13 哪个数字吉利？」 规则必判查账，模型判 chat ✅
      「我是不是该省点钱了」        规则判不了（无问号无问句词），模型判 query ✅
      「支付宝账单能不能导入」      同上，模型判 query ✅
      「预算 500 够吗」            规则判成记账草稿 ❌，模型判 query ✅（现行 bug）
      「100」                    模型犹豫判成 chat ❌，规则 100% 判对 ✅

    结论：**金额是确定性信号，留规则；问句形态是启发式，必须退位。**

B1.3 plan.by 口径（常量在 chat_stream.BY_*，前端按它显示徽标）

    rule.amount      a 档命中
    model.plan       b 档，模型判出
    fallback         c 档，模型不可用（无问句特征）
    rule.question    **只允许在 c 档出现**，正常路径出现即违约

B1.4 提示词要求（AI 负责人，CHAT_PLAN_TEMPLATE 补两条反例）

    5. 问日期、天数、政策、常识、天气这类与账本无关的问题，一律 chat。
       例：「今天几号了？」「2026 年 11 月有多少天」「助学金一般多少啊」→ chat
    6. 只给出金额、没有别的词的短句，按 record 处理。
       例：「100」「50块」→ record

B1.5 代价（必须认下来，别在联调时才发现）

    查账问题延迟从 0ms 变成 1~3s（本地 7B 实测 2.87s）。缓解：
    /api/chat/stream 立刻发 stage「正在判断这句话是记账还是查账…」；
    /api/chat（非流式）的额外延迟是这条决策唯一的真实成本。

============ v5 九、增补 B-2：双模型与运行时切换（新增第 21 条）============

B2.1 模式（AI_MODE 从 2 值扩到 4 值；向下兼容：不填仍是 cloud，老 .env 不用改）

    auto   云端优先，失败自动切本地（**演示默认**）
    cloud  只走云端，失败直接 fail-open（现有行为）
    local  只走本地
    stub   不联网，规则伪装（现有，保留做完全离线演练）

B2.2 回落链

    结构化（plan_chat / maybe_fill）：cloud → local → stub → 规则结果
    闲聊（chat_reply）：              cloud → local → 静态提示
    视觉（ocr_receipt）：              cloud → 本地**仅当 AI_VISION_FALLBACK=1**，默认不回落

    stub 只对「要 JSON 的结构化任务」有意义（返回的是 suggestion JSON，不是聊天文本），
    所以聊天链里不接 stub —— 别照着结构化链子接错。

B2.3 兜底实现位置（硬性）

    **只许包在 ai.make_client() 一层**，返回 FallbackClient。
    理由：plan_chat / maybe_fill / compose_answer / ocr_receipt 四处全是
    `client or make_client(...)`，包一层即全局生效。
    **不许**在任何业务函数里各写一遍 if-else 回落。

B2.4 判据与冷却（禁止 ping 外网）

    云端抛任何 AIError → 记 last_failure（时间 + 原因），切本地；
    冷却期（AI_FALLBACK_COOLDOWN，默认 60s）内不再试云端，直接用本地；
    冷却后下一句自动重试云端，成功即清空记录，用户无感。
    冷却必须 > 0：否则断网时每句话都要先等云端超时（8~20s），演示会卡死。

B2.5 GET /api/ai/mode

    200 {"mode": "auto", "effective": "cloud|local|stub",
         "model": str, "reason": str, "ai_enabled": bool}
    **不许返回 api_key / base_url。**
    AI 关闭时 → {"ai_enabled": false, "mode": "stub", "effective": "stub", "model": ""}

B2.6 PUT /api/ai/mode

    请求 {"mode": "auto|cloud|local"}，返回同 GET。
    400 {"ok": false, "reason": "..."}，触发条件：
      - mode 不在三个枚举内
      - 请求体出现 base_url / api_key / model / url 任一字段

B2.7 安全边界（硬性，违反即打回）

    该接口只接受三个枚举字符串，**绝不允许前端指定模型地址或密钥**，
    否则等于白送一个 SSRF 代理，并把 key 的填写权交给浏览器。
    该接口只改内存：不写 .env、不写任何数据库、不碰 ledger.db。

B2.8 状态可见性（纯加法，不破坏现有响应形状）

    /api/chat：AI 参与时额外带 "provider": "cloud|local|stub"（可选字段）
    /api/chat/stream 的 session 事件：额外带 "provider"（可选字段）
    GET /api/health：加 "ai": {"enabled","mode","effective","model","configured"}

B2.9 新增环境变量（5 个，全部可选，缺省不改变现有任何行为）

    AI_LOCAL_BASE_URL     本地 Ollama 的 /v1，如 http://127.0.0.1:11434/v1
    AI_LOCAL_MODEL        如 qwen2.5:7b
    AI_LOCAL_API_KEY      Ollama 一般留空
    AI_FALLBACK_COOLDOWN  默认 60
    AI_VISION_FALLBACK    默认 0

    建议同时入库 .env.example（当前仓库**没有**这个文件，新人不知道要配什么）。

B2.10 并发与持久化

    切模式是**进程级全局状态**：多标签页互相覆盖，最后写入者生效（契约层面接受）。
    **不持久化**，重启回到 .env 的 AI_MODE —— 否则会出现「上次点了本地忘了切回来」。
    若要持久化只能单独 data/ai_mode.json，且绝不进 /api/export 与 data/backup。

============ v5 九、增补 B-3：归属、骨架与验收 ============

B3.1 文件级归属（与任务拆解一致）

    backend/ai.py           AI 负责人：chat_reply / chat_reply_stream / FallbackClient /
                            set_mode / effective_state / AIConfig 新字段 / 提示词两条反例
    backend/main.py         组长：_is_question_form / _chat_kind / 8 个新路由 /
                            api_chat 判定改造 / health
    backend/chat_stream.py  组长：chat_events / health / _frame + 事件名与 by 常量
    backend/chat_store.py   C：8 个函数（SQL 例外，只碰 data/sessions.db）
    frontend/**             A：chat_stream.js / ai-mode.js / 按钮 / 消息渲染
    contract.py             组长：本节全部条款

    骨架已落在最终位置，**只有签名和契约引用，一行实现都没有**：
        backend/chat_store.py · backend/chat_stream.py
        frontend/finora-ai/assets/js/chat_stream.js · ai-mode.js
    原地填实现，不许复制出第二份；不许互相抄实现（尤其 FallbackClient 只有一份）。

B3.2 前端两条硬约束

    1. index.html 里是普通 <script defer>，**不是 type="module"**：
       新增 js 一律 IIFE + 挂 window.FinoraXxx；出现 export / import 即整文件失效。
    2. 引入顺序必须是：app.js → chat_stream.js → ai-mode.js（全部 defer）。

B3.3 新增验收用例（续接原 12 条）

    - 「预算 500 够吗」→ kind=query，**不许**返回 draft（现行规则的真实 bug）
    - 「100」→ kind=draft（金额硬信号，不依赖模型是否可用）
    - 「今天几号了？」→ kind=chat
    - 「那你说我先从哪件事改比较实在？」→ kind=chat，且能接住上文
    - AI_ENABLED=0 时「这个月餐饮花了多少」→ 仍 kind=query（c 档兜底生效）
    - PUT /api/ai/mode {"mode":"gpt-4"} → 400
    - PUT /api/ai/mode {"mode":"auto","base_url":"http://x"} → 400（安全边界）
    - auto 模式下把云端地址改成错的：第一句回落 local；第二句起不再等云端超时（冷却生效）
    - GET /api/ai/mode 的响应里 grep 不到 api_key，也 grep 不到任何 http(s)://

B3.4 第 21 条的降级矩阵（补一张）

    | 场景 | auto 模式表现 |
    | 云端 401 / 403 / 404（key 或模型名错） | 记失败 → 走本地；本地正常则用户无感 |
    | 云端 429（限流） | 同上（AI_RETRIES 不重试 429，正好立刻切本地） |
    | 云端超时 | 同上，但这一句要等满 AI_TIMEOUT 才切过去 |
    | 本地也没起 | FallbackClient 抛 AIError → 上层 fail-open，HTTP 仍 200 |
    | 视觉且 AI_VISION_FALLBACK=0 | 不回落，直接 ok:false，前端手填 |

B3.5 改动规则续编号（21~25）

    21. 任何人不许在业务函数里再写一遍 provider 回落，只认 ai.make_client 那一层。
    22. 切模式的入口只许在 main.py 的 PUT /api/ai/mode；chat_stream.py 不许再开一个。
    23. 新增 js 不许用 export / import（index.html 不是 module）。
    24. 提交前必须清零骨架残留，并跑过下面三条（缺一条打回）：
            python -m py_compile backend/*.py
            node --check frontend/finora-ai/assets/js/chat_stream.js
            node --check frontend/finora-ai/assets/js/ai-mode.js
        Select-String -Path backend/*.py -Pattern 'NotImplementedError' 必须无输出。
    25. 改 ai.py 的 make_client / OpenAICompatClient 必须报组长：它们被 4 处共用。

B3.6 合并顺序（有硬依赖，不能乱序）

    PR-0 → PR-1 → PR-2 → PR-3 → PR-4 → PR-5 → PR-6

    PR-0  组长        contract.py + .gitignore + .env.example + 4 个骨架文件（只有签名）
    PR-1  AI 负责人   ai.py：AIConfig 新字段 + set_mode / effective_state / FallbackClient
                      + chat_reply / chat_reply_stream（PR-3 的 chat_stream.py 依赖它们）
                      + 提示词两条反例（见 B-1）
    PR-2  C           chat_store.py 填 8 个函数
    PR-3  组长        chat_stream.py + main.py 的 8 个路由 + startup 钩子
    PR-4  A           两个 js 填实现 + index.html / app.js / app.css
    PR-5  A + 组长    会话历史联调
    PR-6  AI 负责人   AI_MODE 双模型切换

    PR-1、PR-2 必须先于 PR-3：PR-3 一旦写 from backend import chat_store, chat_stream，
    而 chat_store.py 里还是 NotImplementedError，/api/chat/stream 一调就 500。
    PR-0 落地时这两个模块无人 import，对现有 15 个路由零影响 —— 这是骨架能直接
    放进 backend/ 的前提，任何人不许提前 import。

B3.7 实现注意事项（都是实测出来的坑，写错必挂）

    1. init_sessions() 没有调用点：main.py 目前没有任何 lifespan / on_event。
       PR-3 必须在 app = FastAPI(...) 之后补：

           @app.on_event("startup")
           def _startup() -> None:
               chat_store.init_sessions()

       漏了就是第一次 POST /api/chat/stream 报 no such table: sessions。

    2. Docker 里本地兜底必挂：AI_LOCAL_BASE_URL=http://127.0.0.1:11434 在容器里
       指向容器自己，不是宿主机上的 Ollama。用 Docker 演示要写
       host.docker.internal:11434（Linux 还要 --add-host=host.docker.internal:host-gateway）。

    3. 模式切换是进程内全局态（_MODE_OVERRIDE）：uvicorn 必须 --workers 1。
       多 worker 时点「本地」只切到 1/N 个进程，现象是「有时本地有时云端」。
       Dockerfile 现在是默认单 worker，谁要加 --workers 必须先改本条。

    4. index.html 插入位置：现有 <script defer> 之后、</body> 之前，
       依次追加 chat_stream.js、ai-mode.js（两个都要 defer）。
       页面已有 id="toast" 就直接复用，不许再造第二个提示组件。

    5. chat_store.py 只能用 sqlite3 标准库，不许引入 ORM、不许新增 requirements。

============ v5 九、增补 B-4：口径对齐（2026-12-01，PR-1 落地后逐条核对）============

本节只做一件事：把 B-1 / B-2 / B-3 之间、以及它们与 v5 正文之间**自相矛盾**的地方
统一成一个口径，不新增任何功能、不放宽任何验收。与本节冲突的旧条文以本节为准。

B4.1 错误形状统一为 {"detail": ...}

    B2.6 写的 400 {"ok": false, "reason": "..."} 作废，一律用全仓统一形状
    {"detail": "人话说明"}（契约第 35~36 行，v2 第 89~90 行重申，v5 未推翻），
    与现有 13 条接口一致。状态码仍是 400/404/500，前端只认 detail。
    理由：全仓只留一种错误形状，前端只写一个错误分支；B2.6 原文是笔误。

B4.2 GET /api/health 的 ai.mode 用 B2.1 的四值

    第 20 条原文写的 "cloud|stub|off" 作废，改为 "auto|cloud|local|stub"（B2.1 口径），
    永远不再出现 "off"；AI 关闭时按 B2.5 回 "stub"。
    同一响应里保留 B2.8 要求的 ai.effective。

    两个接口的 model 字段口径不同，都不许改：

      GET /api/health.ai.model    已配置的模型名，AI 关闭时**仍返回**（自检 / 排障要看）
      GET /api/ai/mode.model      B2.5 的「当前生效模型」，AI 关闭时返回 ""

B4.3 唯一实现落在 chat_stream.py，main.py 只做转发

    B1.1 说的「两条通道共用同一个 _chat_kind()」按下面这层落地，不许多出第二份：

      chat_stream.kind_of(question, month, looks_like_question) -> (kind, by)
                                   三档判定的唯一实现
      main._chat_kind(question, month)
                                   薄转发，只负责把 main.py 的问句词表注入进去

    B3.1 写的「chat_stream.py：chat_events / health / _frame」是**下限**，不是白名单。
    kind_of / query_result / draft_response / split_drafts / ai_mode_state / set_ai_mode
    也都在 chat_stream.py，理由是「同一句话在首页和查账页必须给出同一个答案」。
    main.py 保留同名适配函数（_query_result / _chat_answer / _chat_kind），
    函数体只许是转发，不许再塞业务逻辑。

B4.4 改动规则第 15 条（先去掉问号再判）作废

    第 15 条随第 13 条 a~d 一并作废。a 档的闸门按 B1.1 原文：
    「无问号，**且**不含账本疑问词」，不先去掉问号。
    即「预算 500 够吗」「今天几号了？」都必须走到 b 档，不许被规则提前截住。

B4.5 by = rule.question 的唯一合法出口（重申 B1.3）

    rule.question 只允许出现在 c 档。b 档能判出来时不许再退回规则，
    否则会出现「模型判 chat、前端按 query 渲染」这类扯皮。

B4.6 B3.5-24 的自检范围

    「NotImplementedError 必须无输出」只对**全部 PR 合入后**成立。
    单个 PR 分支上允许队友骨架残留，但组长自己的交付文件必须零残留：
    PR-1（backend/chat_stream.py、backend/main.py）提交时，这两份文件里不许有
    任何 NotImplementedError —— 注释里也不许出现这个词，否则 grep 照样命中，
    等于自检没跑。

    PowerShell 写法注意：`python -m py_compile backend/*.py` 里的 * 不会被
    PowerShell 展开（会报 Invalid argument），等价命令用
        python -m compileall -q backend
    或 Get-ChildItem backend/*.py | ForEach-Object { python -m py_compile $_.FullName }
    两条已实测等价，别再照抄 bash 写法然后以为自检跑过了。

    因此 PR-1 顺手清掉两处骨架期遗留（两处的被调方都已交付）：
      - main.py 顶层 db.init_db() 的 try/except：db.py 早已交付，ledger.db
        迁移失败本就该 fail-fast（v5 七节），吞异常只会把问题推到每次读写；
      - main.py /api/receipt 的「未实现 → 501」分支：ai.ocr_receipt 早已交付，
        失败统一 AIError → 500（第 12 条原文：AI 未开启也是 500，不是 501）。

    唯一例外（不算骨架占位）：chat_stream.set_ai_mode 里「ai.set_mode 尚未交付」
    那句条件性抛错，且它抛的是自定义异常 chat_stream.ModeNotAvailable，
    不是 NotImplementedError。这样 PR-1 提交时 backend/*.py 里命中该词的
    只剩 chat_store.py（PR-3 未交付的队友骨架），一眼就能认出是谁的。

    main.py 侧对应写法：except chat_stream.ModeNotAvailable 翻 400；
    PR-2 合入后 ai.set_mode 存在，这个分支自然走不到。

B4.7 B3.6 的 PR 编号以本节为准（旧编号作废）

    PR-0  组长        contract.py + .gitignore + .env.example + 4 个骨架文件
    PR-1  组长        backend/chat_stream.py + backend/main.py
                      （chat_events / kind_of / query_result / draft_response
                        + 8 条新路由 + startup 钩子）
    PR-2  AI 负责人   backend/ai.py：AIConfig 新字段 + set_mode / effective_state
                      / FallbackClient + chat_reply / chat_reply_stream
                      + 提示词两条反例（B1.4）
    PR-3  C           backend/chat_store.py：8 个函数
    PR-4  A           frontend/finora-ai：chat_stream.js / ai-mode.js
                      / index.html / app.js / app.css
    PR-5  A + 组长    会话历史联调（依赖 PR-3）
    PR-6  AI 负责人   双模型切换联调（依赖 PR-2）
    PR-7  B          测试与联调基建：tools/fake_openai.py（假云端 + 失败注入）
                      + tests/（三档判定黄金集 / 解析层回归 / SSE 直调）
                      + docs/v6-前端对接说明.md + 部署收口（Dockerfile 的
                      --workers 1 与 healthcheck、start.bat、docs/部署.md）

    依赖顺序不变：PR-0 < PR-1，且 PR-2 / PR-3 必须早于各自的联调 PR。
    B3.6 原文把「ai.py」叫 PR-1、把「组长后端」叫 PR-3，与团队实际分支对不上，
    故整体重编号；原文只作历史对照。

    PR-7 的性质与其它 PR 不同，写清楚免得起争议：
      - **不阻塞任何人**：只新增 tools/ tests/ docs/，加 Dockerfile/start.bat 两行，
        不改 backend/*.py、不改前端，因此不需要排进上面的依赖链；
      - 但 PR-6（双模型切换联调）**建议**等它先合入：云端 401/429/超时/冷却
        没有假云端注入就没法复现，真 key 也造不出 429；
      - B 不许改 backend/parser.py 的行为 —— B4.10-1 判「AI 有没有参与」用的是
        「最终答案 == 规则答案逐字相同」，parser 一动这个判据就跟着漂。
        真有 parser bug 另开 `fix(parser):` 单，PR 里注明要重跑降级回归。

B4.8 B2.3「只许包在 make_client 一层」的例外

    chat_stream._local_state() 是**展示用快照**（只服务 GET /api/ai/mode），
    不参与调用链、不做回落决策，因此不算「在业务函数里又写一遍回落」。
    真正的回落仍然只认 ai.make_client 那一层（B2.3 不变）。

B4.9 会话库不可用时的边界（把降级矩阵那两格写死）

    sessions.db 打不开（init_sessions 抛任何异常）、或单次读写失败：

      - 服务**必须照常启动**，uvicorn 不许起不来。startup 钩子只允许记日志，
        不许把异常抛出去（比照 v5 七节：只有 ledger.db 迁移失败才 fail-fast）。
      - POST /api/chat/stream 仍然 200：session 事件照发（round 按 1），
        随后按正常分支回 answer，notice(code=degraded) 说明「历史没存上」。
      - GET /api/sessions 系列在没有 chat_store 实现时返回 500 属于**未交付**，
        不是本条约定的降级行为；PR-3 合入后必须全部 200。

B4.10 四处已拍板的口径（2026-12-01 定稿，PR-1 两文件已按此对齐）

    B4.10-1 AI 没参与这一轮时，query 分支必须补 notice(code=degraded)。
            判定信号：最终答案与规则答案**逐字相同**（= 这一轮没有模型贡献，
            覆盖 AI 关闭 / 未配 key / 401 / 超时 / 模型原样吐回）。文案两种：
              AI 未开启   「AI 没参与这一轮，下面是规则算出的答案。」
              开启但没拿到「模型这次没给出可用答案，下面是规则算出的数字。」
            事件顺序：tool_call → tool_result → notice → done，**不发 delta**。
            降级矩阵里「AI_ENABLED=0 · 查账」那一格从此是实现行为，不是纸面要求。

    B4.10-2 draft 分支认不出金额时，流式不许发 done.kind=draft + drafts=[]。
            固定降级顺序：notice(code=degraded) → done.kind=chat →
            done.result={"answer": DRAFT_NO_AMOUNT}，与非流式
            （POST /api/chat 在 draft 分支回落 kind=chat）完全一致。
            派生总规则：**done.kind 可以覆盖 plan.kind，前端一律按 done 挑渲染器**；
            plan 只表示判定结果，不承诺最终形状。
            例外说明：这条降级答案是「请补金额」的草稿引导语，含「午饭 25」这类
            示例是允许的（属 draft 语义）；B4.10-4 只约束**真正的闲聊兜底**。

    B4.10-3 POST /api/chat 的 provider（B2.8 的可选字段）落地为：
            query 与 chat 两条分支，当 GET /api/ai/mode 的 effective 属于
            cloud / local 时带 "provider": "cloud"|"local"；
            effective=stub（AI 关闭 / 未配 key）与 draft 分支**不带该字段**。
            它只表示「这一轮用的是哪家」，不代表一定拿到了内容 —— 拿没拿到看
            notice(degraded)，前端不许用 provider 判断答案质量。

    B4.10-4 CHAT_FALLBACK 文案定为「这句我暂时接不住，换个说法再问一次吧。」
            不含金额、不含笔数、不引导「记一笔」、不附记账示例（693~698 行）。
            全仓只有 chat_stream.CHAT_FALLBACK 一处定义，main.py 只留别名，
            以后改文案只改这一处。

    B4.11 两处口径补齐（2026-12-01 定稿，答 PR-2 / PR-6 提问）

    B4.11-1 视觉回落本地用哪个模型名：**新增 AI_VISION_LOCAL_MODEL（默认空）**，
            不复用 AI_VISION_MODEL，也不复用 AI_LOCAL_MODEL。
            回落三元组固定为：
              base_url = AI_LOCAL_BASE_URL
              api_key  = AI_LOCAL_API_KEY
              model    = AI_VISION_LOCAL_MODEL
            三项中任一为空 → 视为「没配本地视觉模型」→ **不回落**，直接按
            1070 行「视觉且 AI_VISION_FALLBACK=0」那一格处理（ok:false，前端手填），
            AI_DEBUG=1 时打一行 warn 说明原因；不许静默变成 200+空草稿。
            两条禁止（都是「看起来能跑、实际悄悄更烂」的坑）：
              1) 不许拿 AI_VISION_MODEL 去连本地 —— 那是云端模型名（gpt-4o 之类），
                 本地必 404，回落等于必失败；
              2) 不许拿 AI_LOCAL_MODEL 兜底 —— 那是文本模型（qwen2.5:7b），看不见图，
                 只会吐幻觉或「无法识别」，比明确不回落更难排查。
            本地视觉和本地文本共用同一个 Ollama 端点，所以**不新增**
            AI_VISION_LOCAL_BASE_URL / AI_VISION_LOCAL_API_KEY —— 变量能少一个就少一个，
            少一个就少一个配错的机会。
            落地口径（PR-2 负责实现，契约钉名字）：
              AIConfig 补字段：local_base_url / local_model / local_api_key /
                vision_local_model / vision_fallback(bool)；
              ai.vision_settings() 仍返回**云端**那套（现状不改，148~155 行）；
              新增 ai.vision_fallback_settings(config) -> dict|None，
                配不全就返回 None（调用方据此走 ok:false，
                不要靠抛异常让上层猜原因）；
              ocr_receipt 的回落顺序：云端失败（AIError）
                → vision_fallback 为真且 vision_fallback_settings 非 None
                → 用本地再试**一次**（不重试、不再回云端）→ 仍失败 ok:false。
            注意 AIConfig 目前没有 local_* 字段，而 chat_stream._local_state 已经在
            getattr(config, "local_model", "") 读它 —— 补齐后 effective=local 时
            /api/ai/mode 才不会再显示 model:""。

    B4.11-2 流式闲聊的金额护栏：**不在 ai.py 里做，也不中断流**。
            分工写死，两边都别越界：
              ai.chat_reply / chat_reply_stream：只负责生成文本。不做护栏、
                不改写、不拒绝、不自己 yield 兜底话术；693~696 行的「不许推销
                记账、不许附示例」靠提示词，命中与否都由编排层判。
              chat_stream._chat_events：拼接完成、发 done 之前统一判一次。
                命中 → notice(code=guard) + replace(CHAT_FALLBACK)，done 照发；
                done.result.answer 与 replace 的 answer 都等于 CHAT_FALLBACK；
                事件顺序固定为 delta* → notice(guard) → replace → done。
            为什么不用「命中就中断（yield 空串）」：
              那是 892 行「首包之后连接断了」的语义（notice(interrupted)、不发 done），
              前端会保留半句话并提示「可重发」；而这里是**答案本身不合格**，
              连接好得很，重发也还是不合格 —— 挪用 interrupted 会把前端的
              重试逻辑骗出来，形成死循环。已 yield 的 delta 收不回，但 replace
              本来就是为这种情况造的（675 行）。
            为什么不逐 delta 判：delta 是碎片，「3」「0 元」可能分两帧到达，
              单帧不足以判定，逐帧判必然误杀正常句子。
            为什么 chat_reply（非流式）也不做：第 667 条要求两条通道 kind 一致、
              口径一致；护栏只允许存在一份，放在编排层，否则两处各判一次必然漂移。
            判据正则只允许一份（802 行 ai._MONEY_CLAIM_RE）。PR-2 未交付期间
            chat_stream 用同语义的本地兜底 `_MONEY_CLAIM_RE`；交付后
            getattr(ai, "_MONEY_CLAIM_RE") 自动接管，兜底那份留着当保险。
            纯数字放行（804 行）：chat 答案允许出现「2026 年」「3 个方法」，
            只有「数字+元/块/角/分」「数字+笔/条」才算违约。


============ 契约 v6 · 2026-12-02（小票错误码分层） ============

本节只改一件事：POST /api/receipt 的错误码。
与 v3 第 12 条、v5 九 B-4 冲突时，以本节为准；其余条款全部不变。

1. 400 —— 请求或内容不合法，前端可修正后重试
   - Content-Type 不是 image/*
   - 文件内容为空
   - 文件超过 5MB
   - 文件头不是 PNG / JPEG / WebP
   - 图片能打开，但认不出小票内容（合计金额和商户都认不出）
   响应仍是 {"detail": "人话"}。

2. 503 —— 识别服务暂时不可用，不是用户能修的
   - AI_ENABLED=0
   - 视觉模型未配置（缺 AI_VISION_* 且主配置没填）
   - 模型超时 / 401 / 403 / 429 / 返回非 JSON / 空答案
   响应仍是 {"detail": "人话"}。
   503 不得用于请求格式错误。

3. 500 —— 只留给未预期异常（程序 bug）。
   禁止再把 AIError 一律翻成 500。

4. 前端约定
   - 400：原样显示 detail，允许换一张图再试。
   - 503：提示「识别服务不可用，可手动填写」，不自动重试。
   - 不得把 503 当作“图片有问题”。

5. 归属与落地
   - main.py 只有组长能改；由组长改 /api/receipt 的异常分支。
   - ai.py 不改：AIError 已能区分，路由层按异常类型映射。
   - 验收 6 条：非图片 400 / 空 400 / >5MB 400 / AI 关闭 503 / 坏 key 或超时 503 / 正常图 200。

6. 旧口径作废
   - v3 第 12 条「500 + detail 的四种情况」整条作废。
   - v5 九 B-4「AI 未开启也是 500，不是 501」作废。


============ 契约 v7 · 2026-12-06（按月排行 month_ranking） ============

本节新增一个查询维度：按月分组，回答「哪个月花得最多」。只动四件事：
metric 枚举、parse_question 的一个可选参数、main.py 的路由词表、解析层
「年份 / 时长不算金额」的附带修复。其余条款一律不变；与旧节冲突时以本节为准。

1. parse_question 签名（向后兼容的扩展）
   由  parse_question(text, today=None) -> dict
   改为 parse_question(text, today=None, month=None) -> dict
   - month：'YYYY-MM'，调用方当前所在的月份；缺省时取 today 所在月。
   - 不传 month 的旧调用，行为与返回形状完全不变。
   - metric 枚举由 "sum" | "count" | "ranking"
     扩为 "sum" | "count" | "ranking" | "month_ranking"。
   - 编排层（chat_stream._resolve_range）必须把 default_month 作为 month 传入。
     现有「default_month 兜底」只对 sum / count / ranking 生效，不得再覆盖
     month_ranking 的窗口（否则会退化成单月）。

2. 意图识别（parser._detect_metric）
   月份维度词：哪个月 / 哪个月份 / 每个月 / 每月 / 逐月 / 按月 / 各月 / 月度
   判定顺序（固定）：COUNT_WORDS → 月份维度词 → RANK_WORDS → sum
   - 「哪个月花的钱最多」→ month_ranking（月份维度优先于 RANK_WORDS 的「最多」）
   - 「哪类花最多」→ ranking（既有行为，不得改变）
   - 「每个月花了几笔」→ count（本版不支持按月笔数，保持既有 count 行为）
   - 错别字「那个月」不在词表内，不得为兼容它加词；这类句子应落到 chat 兜底。

3. 查询区间（只对 month_ranking 生效）
   - 窗口 = 末月及其前 5 个自然月，共 6 个自然月，按月份升序。
   - 末月 = month 参数；没传 month 时用 today 所在月。
   - 问题里的显式时间说法（11月 / 上个月 / 最近30天）不改变该窗口（本版限制）。
   - from = 首月 1 日，to = 末月末日（'YYYY-MM-DD'）。
   - understood.from / understood.to 恒为 false：窗口是推导值，不是用户显式认到的
     区间（与「默认本月」时 from/to 返回本月、understood 为 false 的口径一致）。
   - sum / count / ranking 的区间规则一行不改。

4. HTTP 响应（三处必须同一份，禁止各拼各的）
   涉及：POST /api/query、POST /api/chat 的 kind=query 分支、
   POST /api/chat/stream 的 done.result。三处都由 chat_stream.query_result 产生。

   understood.metric = "month_ranking"
   data = {"items": [{"month": "YYYY-MM", "amount": 整数分}, ...]}
   - items 正好 6 项，按 month 升序；没有记录的月份 amount 填 0（零填充）。
   - 不返回 amount / count 字段；前端不得读 data.amount。
   - type：默认 expense；问题含「收入 / 工资 / 进账」等收入词 → income。
     两种类型的窗口相同，金额各算各的。
   - 取数用既有的 db.month_summary(month)（6 次轻查询），不新增契约函数。

   answer 一律由规则生成，不调用模型改写（month_ranking 不进护栏分支）：
   - 有记录："2026-07-01 到 2026-12-31，逐月支出：7 月 0.00 元、8 月 345.00 元、
     …；最多的是 10 月 2291.00 元。"
     逐月列表包含全部 6 个月；并列最大时取月份最大的那个（离现在最近）。
   - 六个月全为 0："2026-07-01 到 2026-12-31 没有支出记录。"
   - 收入版把「支出」换成「收入」。

   流式事件（/api/chat/stream）：
   - tool_call.tool = "month_ranking"；args 仍用 {from, to, category, type}。
   - tool_result.label = "支出月度" / "收入月度"。
   - tool_result.summary = "7 月 0.00 元、8 月 345.00 元、…"（6 项，不带日期）。
   - done.result 形状同上。

5. 路由词表（main.py，只有组长改）
   _QUESTION_WORDS 增补：哪个月 / 哪个月份 / 每个月 / 每月 / 逐月 / 按月 / 各月 / 月度。
   不要加单独的「最多」：加了会把「那个月…最多」这类错别字句和「哪种花最多」
   一起拖进查账，前者会被答成类别排行，比 chat 兜底更误导。

6. 前端约定（app.js）
   - validateQueryResult：metric 白名单加 "month_ranking"。该 metric 下校验
     data.items 是数组、每项 month 匹配 ^\d{4}-\d{2}$、amount 为非负安全整数；
     不得再要求 data.amount / data.count。
   - guardQueryAnswer 不改：month_ranking 没有 data.amount，现有逻辑直接放行。
   - 展示：metric 的中文名映射里补「month_ranking → 月度排行」，
     不允许把英文 metric 直接显示在界面上（app.js 的 scope 行）。
   - items 可渲染成列表，本版不做图。

7. 附带修复（parser，与本节同批合入）
   抽取金额前，按顺序抠掉四类片段，顺序不许换：
     1) DATE_RE（既有）
     2) _MONTH_ONLY_RE（已合入的绝对月份，如「11月份」）
     3) 年份：\d{4}\s*年(?:中|内|底|初|末|份|全年)?        —— 新
     4) 时长：\d+\s*个月                                    —— 新
   没有这一条，「2026年中 那个月花的钱最多」会把 2026 记成 2026 元并生成假草稿。
   回归：「2026年 工资 8000」→ 800000 分；「报了12个月的健身卡 3000」→ 300000 分；
        「11月份房租 3000」→ 300000 分。

8. 归属与截止
   - contract.py、main.py：组长。
   - parser.py + tests/test_parser_regression.py：B（许温欣）。
   - chat_stream.py + 相关测试：组长。
   - app.js：A（甘文棣）。
   - 截止 2026-12-06 24:00 合入 main。任一层没完成，本条整体视为未完成：
     在项目文档「三、未完成的部分及原因」补一条，演示与答辩避开该功能；
     不得只合一半（前端会因形状校验直接报错）。

9. 验收（最少这些）
   - parser：哪个月 / 每个月 / 逐月 → month_ranking；哪类最多 → ranking；
     每个月几笔 → count；年份与 N个月 不当金额（第 7 节三条回归）。
   - API：三处响应同形；items 6 项、升序、零填充；末月 = 传入 month；
     全 0 文案；并列最大取最近月。
   - 流式：tool / label / summary 正确，且不调用模型。
   - 前端：validateQueryResult 接受 month_ranking、拒绝坏 item；页面不出现英文 metric。


"""
