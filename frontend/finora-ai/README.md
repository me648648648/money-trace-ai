# Finora AI 前端

Money Trace AI 的网页前端。原生 HTML/CSS/JS，没有框架、没有构建步骤，
由后端 FastAPI 同源托管。

## 快速开始

在仓库根目录启动后端：

```bash
uvicorn backend.main:app --port 8000
```

然后打开 <http://localhost:8000>。`backend/main.py` 把本目录的
`index.html` 挂在 `/`，把 `assets/` 挂在 `/assets`，所以页面里的
`./assets/...` 相对路径可以直接用，也不需要配 CORS。

改完前端文件刷新页面即可；CSP 是 `script-src 'self'`，内联脚本会被浏览器拦掉，
新脚本必须放 `assets/js/` 并用 `<script src>` 引入。

## 数据从哪来

所有读写都走同源 `/api/*`，后端 SQLite 是唯一真相。页面不使用
`localStorage` / `sessionStorage`，刷新不会丢账本；对话记录在后端
`data/sessions.db`，刷新后用 `GET /api/sessions` 恢复最近一条会话，
再用 `GET /api/sessions/{id}` 回放。

金额一律以整数分传输，页面只做除以 100 的显示换算，不重新计算合计或百分比。

## 页面

| 页面 | 可以做什么 |
| --- | --- |
| 总览 | 本月收支与预算进度，输入一句话生成记账草稿，查看支出趋势 |
| 流水 | 按日期浏览、搜索筛选、删除单笔流水，导出 CSV |
| 分析 | 消费构成、分类排行、预算对比，柱形图与折线图切换 |
| 查账 | 流式对话式查账，会话历史最多显示 8 条，删除需二次确认 |
| 预算 | 为月度总支出和各分类设置限额，查看使用进度 |
| 设置 | 切换 AI 模式（auto / cloud / local / stub / off），查看健康状态 |

小票录入会调用 `POST /api/receipt`，前端限制 5 MB，接受 PNG / JPEG / WebP。
识别结果只是草稿，商户、金额、日期都需要人工核对后再保存。

## 文件结构

```text
frontend/finora-ai/
├── index.html                  # 应用入口与页面骨架
├── assets/
│   ├── css/app.css             # 布局、主题与动画
│   ├── js/app.js               # 账本、预算、图表与通用交互
│   ├── js/chat_stream.js       # SSE 查账与消息渲染
│   ├── js/ai-mode.js           # AI 模式徽标与设置
│   ├── js/sessions.js          # 会话历史抽屉与回放
│   └── images/                 # 背景、贴纸与吉祥物
├── Finora-AI-Preview.html      # 早期离线单文件演示（见下）
├── ASSETS.md                   # 图片来源与分发说明
├── SECURITY.md                 # 数据边界与问题报告
└── LICENSE                     # MIT
```

`Finora-AI-Preview.html` 是早期没有后端时的离线演示，内置示例账本、
使用 `localStorage`，与当前实现无关。不要用它录真实数据，也不要拿它判断
线上行为；当前前端以 `index.html` + `assets/` 为准。

## 检查与发布

改完 JS 先做语法检查：

```bash
node --check assets/js/app.js
node --check assets/js/chat_stream.js
node --check assets/js/ai-mode.js
node --check assets/js/sessions.js
```

然后在浏览器里实际走一遍受影响的页面，打开开发者工具确认 Network 里
`/api/*` 都是预期状态码、Console 没有报错。

提交 PR 时写清改动动机、手动验证步骤和受影响的页面；界面改动附截图，
PR 描述首行写「已 merge main，当前 HEAD = xxxx」。

## 授权

前端代码和项目文档按仓库中的 [MIT 许可证](LICENSE) 分发。
第三方标识和图片的再使用或分发条件见 [素材说明](ASSETS.md)。
