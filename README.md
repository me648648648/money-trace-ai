# Money Trace AI · 个人记账

一句话记账、对话式查账、预算提醒与消费分析。
后端 FastAPI + SQLite，前端原生 HTML/CSS/JS，没有框架、没有构建步骤。

## 快速开始

```bash
pip install -r requirements.txt
uvicorn backend.main:app --port 8000
```

必须在仓库根目录启动：`backend` 是按包导入的，换到别的目录会报
`ModuleNotFoundError: backend`。

浏览器打开 <http://localhost:8000>，接口文档（可直接点着试）在
<http://localhost:8000/docs>。

前后端同源：`main.py` 把 `frontend/finora-ai/` 挂在 `/` 和 `/assets`，
所以不需要配 CORS。

AI 默认关闭，所有功能走规则与数据库。需要开启时在仓库根目录建 `.env`
（字段见 `.env.example` 与 `docs/部署.md`）。改完 `.env` 必须完整重启服务，
`--reload` 不会重新读取它。

## 功能

| 能力 | 入口 | 说明 |
| --- | --- | --- |
| 一句话记账 | `POST /api/parse` | 「午饭 25，打车 18」→ 结构化草稿，金额为整数分 |
| 记账对话 | `POST /api/chat` | 单轮路由：查账 / 草稿 / 闲聊三种 kind，不默认查账 |
| 流式查账 | `POST /api/chat/stream` | SSE，事件顺序 session→stage→plan→tool_call→tool_result→delta*→done |
| 会话历史 | `/api/sessions` | 新建、列表、回放、删除；只写 `data/sessions.db`，与账本库隔离 |
| 流水与预算 | `/api/transactions`、`/api/budget` | 增删查、分类与月度限额，预算超支由后端算 |
| 统计 | `/api/summary`、`/api/categories`、`/api/trend` | 收支合计、分类构成、近六个月趋势 |
| 小票识别 | `POST /api/receipt` | multipart 上传，≤5MB，PNG/JPEG/WebP；400 可修、503 服务不可用 |
| 导出 | `GET /api/export` | 流水 CSV（UTF-8 BOM），可按月过滤 |
| 自检 | `/api/health`、`/api/ai/mode` | 只返回模型名与状态，不回传 key / base_url |

AI 是可选增强：规则解析认不出的字段才交给模型；模型失败时自动回落，
聊天答案里的金额与笔数有护栏，数字只来自后端查询结果。

## 目录

| 路径 | 归属 | 说明 |
| --- | --- | --- |
| `contract.py` | 组长 | HTTP 接口 + Python 函数契约，签名不准改 |
| `backend/main.py` | 组长 | 路由层：参数校验、错误码、静态页面挂载 |
| `backend/chat_stream.py` | 组长 | SSE 编排：事件顺序与降级路径 |
| `backend/parser.py` | B | 解析层：一句话 → 结构化数据（纯函数） |
| `backend/db.py` | C | 数据层：唯一写 `ledger.db` 的地方 |
| `backend/chat_store.py` | C | 会话库：唯一写 `sessions.db` 的地方 |
| `backend/ai.py` | AI 负责人 | 模型调用、双模型回落、护栏正则 |
| `frontend/finora-ai/**` | A | 页面、交互与流式渲染，全部通过 `/api/*` 取数 |
| `tests/` | 全组 | 单元与路由测试，`python -m unittest discover` 运行 |
| `tools/` | 全组 | 自测辅助脚本，不进运行时 |

## 数据与备份

运行时数据在 `data/`：`ledger.db`（流水与预算）、`sessions.db`（对话记录）、
`backup/`（启动时的账本备份）。备份只覆盖账本，不包含会话库。
删掉 `sessions.db` 只会丢对话记录，不影响流水。

## 运行测试

```bash
AI_ENABLED=0 python -m unittest discover -s tests -t .
```

`AI_ENABLED=0` 让模型调用走降级分支，测试结果不依赖网络与密钥。
2026-12-03 在 main 上实测 65 条全绿（44 条原有 + 21 条真实会话库用例）。

## 设计要点

**数字由后端算。** 前端不做金额换算，合计、排序、百分比、趋势全部来自
后端；前端只把整数分除以 100 显示。聊天答案若说出与查询结果不符的金额或笔数，
会被护栏拦下并替换。

**金额是整数分。** 从 v2 起全链路用「分」，避免浮点误差。

**日期格式是契约。** 一律 `YYYY-MM-DD`，月份一律 `YYYY-MM`，字典序即时间序，
SQL 的 `BETWEEN` 可以直接比字符串。

**两个库不混。** `ledger.db` 只由 `db.py` 写，`sessions.db` 只由 `chat_store.py` 写；
会话库不 join 账本表，也不进导出和备份。

**XSS 防护。** 渲染备注、商户等用户输入一律用 `textContent`，不用 `innerHTML`。

## 协作与流程

分工、分支名与交付标准见 `docs/分工清单_2026-12-02.md`；接口细节见
`docs/v6-前端对接说明.md`；部署与 `.env` 字段见 `docs/部署.md`。

所有改动走「开分支 → commit → PR → 1 人 Approve」，`contract.py` 与
`backend/main.py` 只有组长能改。规则说明见 `contract.py` 顶部与各节末尾。
