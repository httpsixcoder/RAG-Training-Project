# 旅游 RAG 知识库 — 概要设计总纲

> 版本：v0.2　|　对应需求：`travel/PRD.md`
> 定位：技术总纲，确定边界、分层、存储与工程约定，不展开接口细节与算法实现。
> 本版新增：M7 评估、优化与部署，评估数据可视化看板。

---

## 1. 项目背景

旅游知识散落在攻略、游记、手册、指南的 PDF 与图片中，检索成本高、答案不成体系。本项目用 RAG 把旅游资料沉淀为可检索知识库：资料导入 → 解析切块 → 向量化入库；用户自然语言提问 → 召回重排 → 大模型基于证据生成回答并给出引用。此外提供一条独立的"评估 → 调参 → 再评估"优化闭环，用于量化检索与生成质量。

整体是三条链路：

- **写入链路**：PDF/图片 → MinerU 解析 → 图片入 MinIO → 文本切块 → BGE-M3 向量化 → Milvus 入库。
- **读取链路**：问题 + 历史对话 → 景点识别（问题改写/实体抽取）→ 三路检索（① Milvus 向量召回 Top-K；② HyDE 假设答案检索；③ MCP 联网搜索）→ 前两路 RRF 融合 → 融合结果 + MCP 结果交 BGE-M3 重排 Top-N → Qwen-Flash 生成 → 引用返回 + 会话落 MongoDB。
- **评估链路（离线/后台）**：准备评估测试集 CSV（问题 + 参考答案，不存在则自动生成）→ 加载测试集 → 逐题跑 RAG 产出（上下文 + 生成答案）→ 评估准备（四要素、五指标、两个工具：Embedding 与 LLM 客户端）→ 执行 `evaluate()` → 结果写 CSV 并落 MongoDB → 前端**仅展示评估数据**的可视化看板。

项目目标不是做通用平台，而是**把 RAG 全链路跑通、每个环节可替换、可观测、可量化**，作为 RAG 技术训练与后续领域复用的样板。

---

## 2. 当前项目与知识库项目的关系

父仓库 `RAG-Training-Project` 是**统一的 RAG 能力根目录（存放不同领域的 RAG 项目）**；`travel/` 是它的**第一个领域实例（旅游领域 RAG）**。

工程上的落地原则：

1. **单仓多领域**：`travel/` 独立可运行，不反向依赖父仓库代码；通用能力先在本项目内按分层落在 `pipeline/`、`clients/`，成熟后再抽取为共享包。
2. **领域差异集中隔离**：旅游相关的内容（语料、领域 Prompt、评估测试集）只出现在配置、`prompts/`、`eval/data/` 与少数业务服务中，避免散落。
3. **接口与存储契约稳定**：向量集合结构、文档/会话/评估 schema 尽量通用，未来新增领域（如医疗、法律）时只换语料、配置与测试集。
4. **评估能力通用**：四要素、五指标、评估看板不绑定旅游领域，新领域直接复用同一套 `eval/` 组件，仅替换测试集。

---

## 3. 模块划分

按"业务模块 + 支撑模块"两层划分，模块间通过服务接口调用，不跨层直连存储。

| 编号 | 模块 | 子模块 / 职责 | 依赖 |
|---|---|---|---|
| M1 | **文档导入** | 上传校验、MinerU 解析、图片抽取入 MinIO、切块、向量化、Milvus 写入、任务状态、文档删除（联动清理） | 解析/向量化能力、MinIO、Milvus、MongoDB |
| M2 | **检索对话** | 景点识别、三路检索（向量 / HyDE / MCP）、RRF 融合、BGE-M3 重排、上下文组装、Qwen-Flash 生成、流式输出、引用构造、兜底策略 | 向量化/重排/生成能力、Milvus、MongoDB、MCP |
| M3 | **会话与文档管理** | 文档列表/状态/删除；会话新建、列表、消息查询、删除；历史持久化 | MongoDB |
| M4 | **RAG 能力管线** | `Parser / Chunker / Embedder / Indexer / QueryAnalyzer / Retriever / HydeRetriever / McpRetriever / RrfFuser / Reranker / Generator / Vision`，每步为可替换的独立组件 | 模型、解析服务、MCP |
| M5 | **基础设施适配** | MinIO、Milvus、MongoDB、BGE-M3、Qwen、MinerU、MCP 搜索的客户端封装，屏蔽 SDK 差异 | 外部中间件 |
| M6 | **公共支撑** | 配置管理、日志、异常体系、统一响应、鉴权、异步任务调度 | — |
| M7 | **评估、优化与部署** | 测试集准备/自动生成、评估执行、五指标计算、结果落盘、评估看板（只展示评估数据）、参数调优对比、容器化部署编排 | M2/M4/M5、MongoDB、MinIO |

**边界约定**

- M1 只负责"把资料变成可检索的 chunk"，不感知对话。
- M2 只读 Milvus / 写会话，不修改文档与向量；三路检索的开关与参数全部配置化。
- M3 是薄管理面，复用 M1/M2 的仓储，不承载业务逻辑。
- M4 是纯能力层：输入输出均为数据结构，不依赖 Web 框架，便于单测、评估与替换模型。
- M7 的评估执行只**调用** M2 的问答服务，不复制检索/生成逻辑；评估看板只读评估结果，不展示系统运行指标（CPU、QPS、延迟等）。
- 所有外部依赖只能经由 M5 访问，业务层禁止直接 new SDK 客户端。

---

## 4. 分层架构图

```
┌────────────────────────────────────────────────────────────────────┐
│  前端展示层  Vue3 + Vite + ECharts                                  │
│  文档管理页  |  对话页（流式/引用）  |  评估看板（仅评估数据可视化）    │
└──────────────────────────────┬─────────────────────────────────────┘
                               │ HTTP REST / SSE
┌──────────────────────────────▼─────────────────────────────────────┐
│  接口层  FastAPI Routers                                           │
│  路由、参数校验(Pydantic)、鉴权、统一响应与异常处理                   │
├────────────────────────────────────────────────────────────────────┤
│  应用服务层  Service                                                │
│  Ingest · Retrieval · Chat · Document · EvalService                │
│  职责：业务编排、事务边界、状态流转、兜底策略、评估任务调度            │
├────────────────────────────────────────────────────────────────────┤
│  能力管线层  Pipeline（纯组件，不依赖 Web）                          │
│  写入: Parser(MinerU) → Chunker → Embedder(BGE-M3) → Indexer       │
│  读取: QueryAnalyzer → ┌ Vector(Milvus) ┐                          │
│                         ├ HyDE(Qwen)    ┼→ RRF → Reranker →        │
│                         └ MCP Search    ┘        Generator(Qwen)   │
│  评估: DatasetBuilder → Runner(复用读取链) → Evaluator(5 指标)      │
│        → Reporter(CSV/Mongo)                                        │
│  旁路: Vision(VLM) 图片描述                                         │
├────────────────────────────────────────────────────────────────────┤
│  基础设施适配层  Clients / Repositories                             │
│  MinIO  Milvus  MongoDB  BGE-M3  Qwen-Flash  MinerU  VLM  MCP      │
├────────────────────────────────────────────────────────────────────┤
│  部署层  Docker Compose（frontend/nginx、backend、MinIO、Milvus、   │
│          MongoDB、etcd）+ 环境配置 + 数据卷                          │
└────────────────────────────────────────────────────────────────────┘
```

**写入时序（M1）**

`上传 → 落 MinIO → 建任务(MongoDB, pending) → 异步解析 → 图片入 MinIO → 切块 → 向量化 → 写 Milvus + 元数据 → 任务置 success/failed`

**读取时序（M2）**

`提问+历史 → 景点识别 → [向量检索 / HyDE 检索 / MCP 搜索] → 前两路 RRF → 与 MCP 结果一起 Rerank Top-N → 组装上下文+引用 → Qwen 流式生成 → SSE 返回 → 消息落 MongoDB`

**评估时序（M7）**

`测试集 CSV（缺失则自动生成）→ 逐题调 M2 问答 → 四要素 → Embedding/LLM 两工具计算五指标 → 写 CSV + MongoDB → 前端看板展示`

> 异步任务首期用 FastAPI `BackgroundTasks` + MongoDB 任务表实现，状态可查、失败可重试；任务量上来后可平滑替换为 Celery/Redis，接口与状态机不变。评估任务沿用同一套异步任务机制。

---

## 5. 数据存储与中间件

| 组件 | 用途 | 关键数据 / 设计要点 |
|---|---|---|
| **MinIO** | 原始文件、抽取图片、评估产物 | 桶：`raw-docs`、`extracted-images`、`eval-artifacts`；对象路径 `{doc_id}/{filename}`、`{doc_id}/images/{page}_{idx}.png`；评估 CSV 按 `{run_id}/dataset.csv`、`{run_id}/results.csv` 存放 |
| **MongoDB** | 文档元数据、导入任务、会话与消息、评估运行与逐题结果 | 集合：`documents`、`import_tasks`、`sessions`、`messages`、`eval_runs`、`eval_cases`；消息按 `session_id + created_at` 建索引；评估按 `run_id` 建索引；任务状态机 `pending → processing → success/failed` |
| **Milvus** | chunk 向量存储与相似度检索 | 集合 `travel_chunks`，BGE-M3 dense 向量（1024 维），索引 HNSW + COSINE；标量字段：`chunk_id`、`doc_id`、`chunk_index`、`page_no`、`text`、`source_path`、`type(text/image)`；按 `doc_id` 支持过滤删除 |
| **BGE-M3** | 文本向量化 / 召回与重排 / 评估 Embedding | 向量化走 dense 输出；重排对"RRF 融合结果 + MCP 结果"打分取 Top-N；评估侧作为 Answer Relevancy、Answer Correctness 的 embedding 工具 |
| **Qwen-Flash** | 生成回答 / HyDE / 景点识别 / 评估 LLM 工具 | 系统 Prompt 约束"仅依据资料、无依据则兜底"；HyDE 生成假设答案再检索；评估侧承担 Context Recall/Precision、Faithfulness、Answer Correctness 的判定 |
| **MCP 搜索** | 联网搜索补充实时信息（开放时间、门票、天气等） | 作为第三路检索，结果与本地召回统一结构后参与重排；开关与结果数配置化，超时/失败降级为不参与 |
| **VLM（低成本）** | 图片内容理解（按需） | 对抽取图片生成描述文本，作为 chunk 补充入库；开关控制 |
| **MinerU** | PDF 结构化解析 | 输出文本块、表格、图片；解析失败可重试，任务记录错误信息 |

**评估数据模型**

- `eval_runs`：`run_id`、`name`、`dataset_id`、`status`、`config`（top_k/top_n/rrf_k/chunk_size/hyde 开关/mcp 开关/模型名）、`aggregates`（五指标均值）、`case_count`、`created_at`。
- `eval_cases`：`run_id`、`question`、`reference_answer`、`retrieved_contexts`、`generated_answer`、五指标分值、`latency_ms`。
- CSV 为导出/归档格式，字段与 `eval_cases` 对齐；MongoDB 为查询与看板数据源。

**数据一致性约定**

- 文档删除是"**先逻辑删、再清向量与对象**"：MongoDB 标记删除 → 按 `doc_id` 删 Milvus 向量 → 删 MinIO 对象，任一步失败进入补偿重试。
- 向量与元数据以 `doc_id + chunk_index` 对应；`text` 与 `source_path` 在 Milvus 冗余一份，避免逐条回查 MongoDB。
- 会话消息为追加写，删除会话时级联删除 messages。
- 评估结果只追加不覆盖；同一 `run_id` 的 run 与 cases 同生共死。

---

## 6. 后端开发框架与目录结构

**框架**：FastAPI + Pydantic v2 + Uvicorn，全异步 IO；配置用 `pydantic-settings` 读 `.env`；日志用标准 `logging` 结构化输出；接口统一前缀 `/api`。

```
backend/
├── app/
│   ├── main.py                 # 应用入口：路由注册、中间件、异常处理、生命周期
│   ├── api/
│   │   ├── deps.py             # 依赖注入（鉴权、服务实例）
│   │   └── v1/
│   │       ├── documents.py    # 文档上传/列表/状态/删除
│   │       ├── chat.py         # 提问（含 SSE 流式）
│   │       ├── sessions.py     # 会话与消息
│   │       └── eval.py         # 评估：启动/查询/对比/导出
│   ├── core/
│   │   ├── config.py           # Settings（模型地址、Top-K/N、RRF k、chunk 参数、开关、鉴权）
│   │   ├── logging.py
│   │   ├── exceptions.py       # 业务异常 + 全局 handler
│   │   └── security.py         # 鉴权依赖
│   ├── schemas/                # Pydantic 请求/响应模型（按模块拆分）
│   ├── services/               # ingest / retrieval / chat / document / eval
│   ├── pipeline/               # 能力管线（纯组件）
│   │   ├── parser/mineru_parser.py
│   │   ├── chunker.py
│   │   ├── embedder.py
│   │   ├── query_analyzer.py   # 景点识别/问题改写
│   │   ├── retrievers/
│   │   │   ├── vector_retriever.py
│   │   │   ├── hyde_retriever.py
│   │   │   └── mcp_retriever.py
│   │   ├── rrf_fuser.py
│   │   ├── reranker.py
│   │   ├── generator.py
│   │   └── vision.py
│   ├── eval/                   # 评估组件（复用 pipeline，不依赖 Web）
│   │   ├── dataset_builder.py  # 测试集缺失时自动生成
│   │   ├── runner.py           # 调 M2 产出四要素
│   │   ├── metrics.py          # 五指标实现
│   │   ├── evaluator.py        # evaluate() 入口
│   │   └── reporter.py         # 写 CSV / MongoDB
│   ├── clients/                # 外部访问封装
│   │   ├── llm.py              # Qwen-Flash
│   │   ├── embedding.py        # BGE-M3
│   │   ├── mcp_search.py       # MCP 联网搜索
│   │   ├── minio_repo.py
│   │   ├── milvus_repo.py
│   │   └── mongo_*.py
│   ├── repositories/           # 若与 clients 合并，可只保留此层，二选一
│   ├── models/                 # 领域实体与集合 schema（Mongo 文档结构）
│   ├── workers/
│   │   ├── ingest_task.py      # 异步导入任务
│   │   └── eval_task.py        # 异步评估任务
│   ├── prompts/                # 系统 Prompt、HyDE、景点识别、评估 Prompt、兜底话术
│   │   ├── chat_system.md
│   │   ├── hyde.md
│   │   ├── spot_recognition.md
│   │   └── eval_*.md
│   └── utils/
├── eval_data/                  # 评估测试集与结果（本地卷，或同步到 MinIO）
│   ├── datasets/travel_eval.csv
│   └── results/{run_id}.csv
├── tests/                      # 与 app 结构镜像
├── pyproject.toml
├── .env.example
└── README.md
```

**目录与编码约定**

| 约定 | 规则 |
|---|---|
| 依赖方向 | `api → services → pipeline / clients`，**禁止反向依赖**；`pipeline` 与 `eval` 不 import `api` |
| 分层职责 | 路由只做校验与转发；业务编排在 service；原子能力在 pipeline；外部访问只在 client |
| 命名 | 模块 snake_case；服务类 `XxxService`；客户端 `XxxClient`；schema `XxxRequest / XxxResponse` |
| 配置 | 所有可变参数（模型地址、阈值、chunk 大小/重叠、Top-K/N、RRF k、HyDE/MCP 开关）进 `Settings`，禁止硬编码 |
| 响应 | 统一 `{ code, message, data }`；业务异常抛自定义异常由全局 handler 转换 |
| 异步 | 所有 IO 用 `async/await`；同步 SDK 调用放入线程池；导入与评估均为后台任务 |
| 可替换性 | pipeline 每步定义输入输出契约，换模型/换检索路只改实现类与配置 |
| 评估 | `evaluate()` 只认四要素与两个客户端，指标实现与报告分离，便于新增指标 |
| 测试 | pipeline/eval 单测可脱离中间件；service 用 mock client |

**评估相关接口（示例）**

- `POST /api/eval/runs`：指定数据集与参数配置，启动一次评估（异步），返回 `run_id`。
- `GET /api/eval/runs`：评估运行列表及聚合指标。
- `GET /api/eval/runs/{id}`：单次运行汇总 + 逐题结果。
- `GET /api/eval/runs/{id}/export`：下载结果 CSV。
- `GET /api/eval/compare?ids=a,b`：多运行指标对比。
- `POST /api/eval/datasets/generate`：测试集缺失时自动生成。

---

## 7. 前端开发框架与目录结构

**框架**：Vue3 + Vite + TypeScript，路由 Vue Router，状态 Pinia，UI 用 Element Plus，请求 Axios，流式用原生 `EventSource`/`fetch` SSE，图表用 ECharts（`vue-echarts`）。

```
frontend/
├── src/
│   ├── main.ts
│   ├── App.vue
│   ├── router/index.ts          # /documents、/chat、/evaluation
│   ├── api/
│   │   ├── http.ts              # axios 实例、拦截器、统一错误提示
│   │   ├── document.ts
│   │   ├── chat.ts              # 含 SSE 流式封装
│   │   └── eval.ts              # 评估启动/查询/对比/导出
│   ├── stores/                  # document.ts / chat.ts / session.ts / eval.ts
│   ├── views/
│   │   ├── DocumentManage.vue   # 上传、列表、状态轮询、删除
│   │   ├── ChatView.vue         # 会话侧栏、消息流、输入框
│   │   └── EvaluationView.vue   # 评估看板（只展示评估数据）
│   ├── components/
│   │   ├── UploadPanel.vue
│   │   ├── DocumentTable.vue
│   │   ├── ChatMessage.vue
│   │   ├── CitationList.vue     # 引用来源（文档名/页码/图片链接）
│   │   ├── SessionSidebar.vue
│   │   └── eval/
│   │       ├── MetricCards.vue  # 五指标均值卡片
│   │       ├── MetricRadar.vue  # 五指标雷达图
│   │       ├── RunTrend.vue     # 多次运行指标趋势
│   │       ├── RunCompare.vue   # 多运行/参数对比柱状图
│   │       └── CaseTable.vue    # 逐题明细（四要素 + 五指标）
│   ├── types/                   # 接口与实体类型定义
│   └── utils/
├── .env.development             # VITE_API_BASE_URL
├── vite.config.ts               # 开发代理 /api → 后端
└── package.json
```

**目录与编码约定**

| 约定 | 规则 |
|---|---|
| 页面与逻辑分离 | `views` 只编排与展示，业务状态与请求放 `stores`；组件保持无状态优先 |
| 请求集中 | 所有接口经 `api/` 层，组件禁止直接 `axios`；基础地址走环境变量 |
| 流式处理 | SSE 在 `api/chat.ts` 内封装为回调/异步迭代，页面只消费增量文本 |
| 状态管理 | Pinia 按领域分 store；会话切换清理消息状态；评估 store 缓存当前 run 与对比集 |
| 引用展示 | 引用结构统一 `{doc_name, page_no, url, chunk_id}`，由 `CitationList` 渲染 |
| 状态轮询 | 文档导入、评估运行用定时轮询（可退避），完成后停止并刷新 |
| 类型 | 接口出入参在 `types/` 统一定义，与后端 schema 对齐 |

---

## 8. 评估、优化与部署

### 8.1 评估链路

1. **准备测试集**：`eval_data/datasets/travel_eval.csv`，字段 `question, reference_answer`；不存在时由 `DatasetBuilder` 从知识库 chunk 中抽样，调用 Qwen 生成问题与参考答案。
2. **跑 RAG**：`Runner` 逐题调用 M2 问答（同一套检索与生成代码），得到上下文与生成答案。
3. **评估准备**：四要素 + 五指标 + 两个工具。
   - **四要素**：问题、参考答案、检索上下文、生成答案。
   - **两个工具**：`EmbeddingClient`（BGE-M3）、`LLMClient`（Qwen-Flash）。
4. **执行 `evaluate()`**：逐题、逐指标计算并聚合。
5. **落盘**：结果写 `eval_data/results/{run_id}.csv` 与 MongoDB `eval_runs` / `eval_cases`（含本次参数快照）。
6. **展示**：前端 `/evaluation` 只读评估数据并可视化。

### 8.2 五指标定义

| # | 指标 | 衡量内容 | 计算工具 |
|---|---|---|---|
| 1 | Context Recall 上下文召回率 | 参考答案要点被检索上下文覆盖的比例 | LLM |
| 2 | Context Precision 上下文精确率 | 检索上下文中相关块占比及排序质量 | LLM |
| 3 | Faithfulness 忠实度 | 生成答案是否可由上下文支撑（抗幻觉） | LLM |
| 4 | Answer Relevancy 答案相关性 | 生成答案与问题的相关程度 | Embedding |
| 5 | Answer Correctness 答案正确性 | 生成答案与参考答案的一致程度 | Embedding + LLM |

### 8.3 评估看板（只展示评估数据）

页面只包含评估相关内容，**不混入系统监控指标**：

- **指标卡片**：五指标均值 + 样本数 + 本次运行时间。
- **雷达图**：五指标一屏对比，支持多 run 叠加。
- **趋势图**：指标随 run 的变化曲线（按时间或参数版本）。
- **对比柱状图**：不同参数组（Top-K、chunk 大小、HyDE/MCP 开关）的指标差异。
- **逐题明细表**：问题、四要素摘要、五指标分值，可展开查看上下文与引用。
- **导出**：结果 CSV 下载。

### 8.4 优化闭环

评估结果驱动调参，而非凭感觉：

| 可调项 | 观察指标 | 调整方向 |
|---|---|---|
| Top-K / Top-N | Context Recall / Precision | 召回不足加 K，噪声多降 N |
| RRF k | 融合后排序质量 | 按指标对比择优 |
| HyDE 开关与候选数 | Recall、Answer Correctness | 指代/简短问题开启收益大 |
| MCP 开关与结果数 | 时效类问题正确性 | 泛知识查询可关闭以降噪 |
| chunk 大小 / 重叠 | Context Precision、Faithfulness | 过大降精度，过小丢上下文 |
| Prompt 与模型参数 | Faithfulness、Answer Relevancy | 收敛幻觉、统一格式 |

每次调参生成新 run，由看板对比验证，参数组合随 run 快照留档，可复现。

### 8.5 部署

- **编排**：`deploy/docker-compose.yml` 统一拉起 `frontend`（Nginx 托管静态资源并反代 `/api`）、`backend`（Uvicorn）、`minio`、`mongodb`、`milvus-standalone`（含 `etcd` 与内部 MinIO）；BGE-M3/Qwen 走外部 API 或独立服务，MCP 搜索服务作为外部依赖。
- **配置**：全部经 `.env` 注入（模型地址、密钥、各开关与阈值）；镜像内不含密钥；提供 `.env.example`。
- **数据卷**：MongoDB、MinIO、Milvus 数据与 `backend/eval_data` 挂载持久化，评估结果不随容器重建丢失。
- **启动顺序**：依赖服务健康检查通过后再启动 backend；前端只依赖 backend 就绪。
- **评估运行方式**：既可在页面触发（异步任务），也可离线执行 `python -m app.eval.evaluator --dataset ... --config ...`，两者共用同一套代码与配置。
- **环境分离**：开发/生产分环境文件；生产开启鉴权、关闭调试、限制上传大小与类型。

---

## 附：关键设计取舍

1. **切块与引用强绑定**：chunk 必须携带 `doc_id / page_no / source_path`，否则引用无法落位——这是验收硬约束。
2. **三路检索可独立开关**：向量、HyDE、MCP 解耦，RRF 只融合前两路，MCP 结果单独进入重排；任何一路失败可降级，不影响主链路。
3. **评估复用主链路**：`Runner` 直接调用 M2，不另写检索/生成逻辑，保证"评估所见即线上所答"。
4. **评估数据双写**：CSV 用于归档与导出，MongoDB 用于看板查询与对比；以 `run_id` 对齐。
5. **看板只呈现评估结果**：系统监控、日志、吞吐等不进入评估页，避免信息混杂，页面对应"这一次/这几次 RAG 效果如何"。
6. **Milvus 存文本冗余**：检索后直接组装上下文，省一次 MongoDB 批量查询，代价是存储冗余，可控。
7. **模型全部经配置与适配层**：BGE-M3 / Qwen / VLM / MCP 地址可换，满足"可替换"的可扩展性要求。
8. **首期不做**：多租户、复杂权限、离线运维平台；鉴权只做最小接口保护。
