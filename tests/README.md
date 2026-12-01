# tests · PR-7 测试与联调基建

这些用例只依赖标准库 + `requirements.txt` 里已有的包，**不需要 pytest**。

## 怎么跑

在仓库根目录：

```bash
python -m unittest discover -s tests -t . -v
```

装了 pytest 也可以：

```bash
python -m pytest tests -q
```

`fastapi` 没装时，`test_kind_golden.QuestionTableDrift` 会跳过并给出原因，其余用例照常跑。

## 三组用例

| 文件 | 覆盖 |
| --- | --- |
| `test_parser_regression.py` | `_B_返工单.md` 第 7 节 16 条解析验收（today 固定 2026-11-17） |
| `test_kind_golden.py` | 三档判定黄金集：a=`rule.amount` / b=`model.plan` / c=`rule.question`·`fallback` |
| `test_sse_direct.py` | 直调 `chat_stream.chat_events()`：事件顺序、降级、数字护栏、断流不发 done、轮次累加 |

重点回归：

- 「预算 500 够吗」有金额但整句是问句，必须走 b 档，不许被 a 档吞掉；
- c 档没有问号/疑问词时判闲聊，绝不默认查账；
- draft 认不出金额时 `done.kind` 降级成 `chat`（B4.10-2）；
- 模型答案含编造数字 → `notice(guard)` + `replace`，前端拿不到假数字；
- 首包之后断流 → `notice(interrupted)`，**不发 done**。

## 隔离约定

`IsolatedCase`（见 `_helpers.py`）为每个用例：

- 把 `backend.db.DB_PATH` 指到临时目录并 `init_db()`，不碰 `data/ledger.db`；
- 强制 `AI_ENABLED=0`，不读取真实 key、不发外部网络请求；
- 模型相关分支用 `unittest.mock` 打桩，不依赖 PR-2 / PR-3 是否已合入。

需要真模型或失败注入时，用 `tools/fake_openai.py`（见该文件头部说明），
把 `AI_BASE_URL` 指到 `http://127.0.0.1:11500/v1` 即可。
