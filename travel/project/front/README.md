# 旅游 RAG 知识库 · 前端页面

三个可互相跳转的静态页面（侧边导航），对应 M1 导入、M2 对话检索、M7 评估看板。

```
front/
├── index.html        # 跳转到 import.html
├── import.html       # 文档导入
├── chat.html         # 检索对话
├── evaluate.html     # 评估看板
├── assets/1.jpg      # 背景图（占位，可直接替换同名文件）
├── css/app.css       # 全部样式
├── js/
│   ├── api.js        # REST 封装、SSE 解析、上传进度、工具函数
│   ├── demo.js       # 离线演示数据与模拟引擎
│   ├── layout.js     # 侧边导航、连接状态、设置弹窗
│   ├── charts.js     # 轻量 SVG 雷达图 / 柱状图（零依赖）
│   ├── import.js
│   ├── chat.js
│   └── evaluate.js
└── README.md
```

## 运行

直接双击 `index.html` 即可预览。若需连接真实后端，建议以静态服务器方式打开，避免 `file://` 的跨域限制：

```bash
cd travel/project/front
python -m http.server 5500
# 浏览器打开 http://localhost:5500
```

后端默认地址 `http://localhost:8000`，接口前缀 `/api/v1`。点击左下角「连接状态」可配置：

- 后端地址（不含 `/api/v1`）
- 管理员 Bearer Token
- 强制离线演示开关

配置保存在浏览器 `localStorage`，保存后自动刷新。

## 页面能力

### 文档导入 `import.html`
- 拖拽 / 多选上传 PDF、图片（JPG/PNG/WEBP）、Markdown，前端先校验类型与大小。
- 网络上传进度与服务端处理进度分段显示；服务端按 `GET /documents/{id}/status` 轮询（2s，可退避至 5s，页面隐藏时暂停）。
- 每个文件展示 6 个节点（上传 → 解析 → 切块 → 向量化 → 入库 → 完成）、当前节点、各节点耗时、总耗时与百分比；失败可重试、可取消。
- 最近导入列表展示 `GET /documents` 的前 6 条。

### 检索对话 `chat.html`
- 进入页面加载最近一次会话的最新 3 条消息（`GET /sessions` + `GET /sessions/{id}/messages`），支持清空历史（删除会话）与新建会话。
- `POST /chat/stream`（`fetch` + `ReadableStream` 解析 SSE），展示 `meta → delta → citations → done` 全流程。
- 右侧链路面板展示每个可观测节点（建立连接 / 检索与融合 / 答案生成 / 引用整理 / 完成）的耗时、当前运行节点，以及候选数、重排数、TTFT、Token 用量。节点耗时按前端收到流式事件的时间估算。
- 支持停止生成（`AbortController`）、引用展开、兜底回答标记。

### 评估看板 `evaluate.html`
- 测试集：内置默认测试集（20 题）或上传 CSV（校验表头 `question` / `reference_answer`、编码、行数与长度）。
- 启动 `POST /eval/runs`，轮询 `GET /eval/runs/{id}/status`，实时展示百分比、已完成题数、失败数与逐题日志。
- 结果展示五要素卡片 + 雷达图（Context Recall / Context Precision / Faithfulness / Answer Relevancy / Answer Correctness）、逐题表格与题目详情（答案、上下文、指标）。
- 延迟面板：端到端 P95 由逐题耗时计算；TTFT 通过「运行压测」的 5 路并发流式请求实测（压测临时会话会尝试自动删除）。逐题明细数据来自 `GET /eval/runs/{id}/cases`。
- 结果导出：真实模式调用 `GET /eval/runs/{id}/export`，演示模式本地生成同结构 CSV。

## 离线演示模式

后端未启动、跨域失败或未授权时自动进入演示模式（也可在设置中强制开启）。演示模式复用同一套 UI 与交互，但数据由 `js/demo.js` 模拟：

- 上传按真实阶段时长推进，含切块数、页数、图片数；
- 对话逐字流式输出，包含三路检索与重排的分项耗时；
- 评估模拟 20 题逐题打分、偶发失败、TTFT 与 P95；
- 页面顶部/左下角始终显示当前连接状态，避免把演示数据误认为真实结果。

## 说明

- **零第三方运行时依赖**：未引入 Chart.js / ECharts 等包，雷达图与柱状图由 `charts.js` 约 200 行 SVG 代码绘制，整站资源仅几十 KB。若后续希望替换为成熟图表库，只需替换 `charts.radar` / `charts.bars` 两个入口。
- 背景图使用 `assets/1.jpg`，直接覆盖同名文件即可更换。
- API 契约以 `doc/3_开发文档/API接口文档/` 为准。注意：后端导入接口当前只声明 PDF / 图片，前端按需求额外接受 Markdown，真实环境下若后端拒绝 `.md` 会显示 415 错误。
- 时间展示按浏览器本地时区；后端返回 UTC ISO8601。
