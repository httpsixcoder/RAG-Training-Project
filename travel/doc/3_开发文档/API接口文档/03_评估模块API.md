# 评估模块 API

> 模块：M7 评估、优化与部署（只暴露评估数据）
> 版本：v1.0
> 权限：`admin`
> 关联文档：[00_接口总览.md](./00_接口总览.md)、[02_对话检索模块API.md](./02_对话检索模块API.md)

---

## 1. 模块概述

评估链路（离线/后台）：

```
测试集 CSV（缺失则自动生成）
  → 加载测试集
  → Runner 逐题调用 M2 检索 + 生成（单轮，不写会话）
  → 得到四要素：问题 / 参考答案 / 检索上下文 / 生成答案
  → 两个工具：EmbeddingClient(BGE-M3) + LLMClient(Qwen-Flash)
  → evaluate() 计算五指标
  → 写 CSV + MongoDB(eval_runs / eval_cases)
  → 前端看板只读展示
```

要点：

- 一次评估 = 一个 `run`，异步执行，前端轮询进度。
- 评估复用 M2 的检索与生成链路，保证“评估所见即线上所答”；评估过程不创建会话、不产生用户消息。
- 结果只追加不覆盖；同一 `run` 的汇总与逐题结果同生共死。
- 参数随 `run` 快照留档，可复现、可对比。

---

## 2. 枚举与对象

### 2.1 五指标

| key | 名称 | 衡量内容 | 计算工具 |
|---|---|---|---|
| `context_recall` | 上下文召回率 Context Recall | 参考答案要点被检索上下文覆盖的比例 | LLM |
| `context_precision` | 上下文精确率 Context Precision | 检索上下文中相关块占比及排序质量 | LLM |
| `faithfulness` | 忠实度 Faithfulness | 生成答案是否可由上下文支撑（抗幻觉） | LLM |
| `answer_relevancy` | 答案相关性 Answer Relevancy | 生成答案与问题的相关程度 | Embedding |
| `answer_correctness` | 答案正确性 Answer Correctness | 生成答案与参考答案的一致程度 | Embedding + LLM |

- 分值范围 `0~1`，保留 4 位小数；单题某项无法计算时为 `null`。
- 聚合值为该 run 内所有非 `null` 单题分的算术平均。
- 指标 key 在接口、MongoDB、CSV 中保持一致。

### 2.2 测试集 `Dataset`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 测试集 ID |
| `name` | string | 名称，1~100 字符 |
| `description` | string | 描述，≤500 字符 |
| `source` | string | `upload`（上传 CSV）/ `generated`（自动生成） |
| `status` | string | `ready` / `generating` / `failed` |
| `progress` | integer | 生成进度 0~100；上传就绪为 100 |
| `case_count` | integer | 题目数 |
| `knowledge_group_id` | string \| null | 关联知识组；`null` 表示全量 |
| `knowledge_group_name` | string \| null | 知识组名称（冗余展示） |
| `error_message` | string \| null | 生成失败原因 |
| `created_at` | datetime | 创建时间 |
| `updated_at` | datetime | 更新时间 |

### 2.3 评估运行 `EvalRun`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 运行 ID（内部亦作 `run_id`） |
| `name` | string | 运行名称，1~100 字符 |
| `dataset_id` | string | 测试集 ID |
| `dataset_name` | string | 测试集名称（冗余展示） |
| `knowledge_group_id` | string \| null | 检索范围；`null` 表示全量 |
| `status` | string | `pending` / `running` / `canceling` / `success` / `failed` / `canceled` |
| `progress` | object | `{ finished_cases, total_cases, percent }` |
| `config` | object | 参数快照，见 2.4 |
| `aggregates` | object \| null | 五指标均值等，终态前为 `null`，见 2.6 |
| `failed_case_count` | integer | 失败题目数 |
| `error_message` | string \| null | 整体失败原因 |
| `created_at` | datetime | 创建时间 |
| `started_at` | datetime \| null | 开始执行时间 |
| `finished_at` | datetime \| null | 终态时间 |

运行状态：

| 值 | 说明 |
|---|---|
| `pending` | 已创建，排队中 |
| `running` | 逐题执行中 |
| `canceling` | 已请求取消，等待当前题结束 |
| `success` | 执行结束，至少一题成功（允许部分失败） |
| `failed` | 无法执行（依赖不可用、全部题目失败等） |
| `canceled` | 用户取消，保留已完成结果 |

### 2.4 参数快照 `EvalConfig`

| 字段 | 类型 | 默认 | 约束 | 说明 |
|---|---|---|---|---|
| `top_k` | integer | `20` | 1~100 | 每路召回条数 |
| `top_n` | integer | `5` | 1~20，且 ≤ `top_k` | 重排后进入上下文条数 |
| `rrf_k` | integer | `60` | 1~1000 | RRF 融合参数 |
| `enable_hyde` | boolean | `true` | — | 是否启用 HyDE |
| `enable_mcp` | boolean | `true` | — | 是否启用 MCP 联网搜索 |
| `llm_model` | string | `qwen-flash` | — | 生成/判定模型 |
| `embedding_model` | string | `bge-m3` | — | 向量化/相关性模型 |
| `chunk_size` | integer \| null | `null` | 200~2000 | 参数快照；本次评估基于现有索引，**不触发重新切块** |
| `chunk_overlap` | integer \| null | `null` | ≥0 | 同上 |

> `enable_mcp=true` 会引入外部实时信息，评估结果的可复现性弱于纯本地检索；报告与对比页应展示该开关状态。

### 2.5 逐题结果 `EvalCase`

| 字段 | 类型 | 说明 |
|---|---|---|
| `case_index` | integer | 题号，从 1 开始 |
| `question` | string | 问题 |
| `reference_answer` | string | 参考答案 |
| `retrieved_contexts` | `ContextItem[]` | 检索到的上下文（重排后 Top-N） |
| `generated_answer` | string | 生成答案（失败时为空串或部分内容） |
| `metrics` | object | 五指标分值，见 2.1；未计算为 `null` |
| `latency_ms` | integer | 该题检索 + 生成耗时 |
| `status` | string | `success` / `failed` |
| `error_message` | string \| null | 失败原因 |

`ContextItem`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `chunk_id` | string | chunk ID |
| `doc_id` | string | 文档 ID |
| `doc_name` | string | 文档名 |
| `page_no` | integer \| null | 页码 |
| `type` | string | `text` / `image` / `web` |
| `score` | number \| null | 重排分值；联网结果可为 `null` |
| `text` | string | 上下文文本（列表接口截断，详情接口返回完整） |

### 2.6 聚合指标 `Aggregates`

| 字段 | 类型 | 说明 |
|---|---|---|
| `context_recall` | number \| null | 五指标均值 |
| `context_precision` | number \| null | 同上 |
| `faithfulness` | number \| null | 同上 |
| `answer_relevancy` | number \| null | 同上 |
| `answer_correctness` | number \| null | 同上 |
| `case_count` | integer | 题目总数 |
| `success_case_count` | integer | 成功题目数 |
| `failed_case_count` | integer | 失败题目数 |
| `avg_latency_ms` | integer | 成功题目平均耗时 |

---

## 3. 测试集接口

### 3.1 测试集列表

`GET /api/v1/eval/datasets`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `keyword` | string | 否 | — | 名称模糊匹配 |
| `source` | string | 否 | — | `upload` / `generated` |
| `status` | string | 否 | — | `ready` / `generating` / `failed` |
| `page` | integer | 否 | `1` | ≥1 |
| `page_size` | integer | 否 | `10` | 1~100 |
| `sort` | string | 否 | `created_at:desc` | `created_at` / `name` |

响应为分页结构，`items` 为 `Dataset`。

### 3.2 上传测试集 CSV

`POST /api/v1/eval/datasets`

`Content-Type: multipart/form-data`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `file` | file | 是 | UTF-8 CSV（可带 BOM），≤10MB，≤5000 行 |
| `name` | string | 是 | 1~100 字符 |
| `description` | string | 否 | ≤500 字符 |
| `knowledge_group_id` | string | 否 | 关联知识组；不影响题目内容，仅用于标识与筛选 |

CSV 要求：

- 表头必须包含 `question`、`reference_answer`（顺序不限，允许额外列，额外列忽略）。
- 行格式遵循 RFC 4180（字段含逗号/引号时用双引号包裹，内部引号转义为 `""`）。
- `question` 非空、≤1000 字符；`reference_answer` 非空、≤5000 字符。
- 空行忽略；重复问题允许，不做阻断。

示例：

```csv
question,reference_answer
"大理古城需要门票吗？","大理古城本身免费开放，古城维护费按当地政策执行。"
"从昆明到大理有哪些交通方式？","可选择高铁、动车、长途汽车或自驾。"
```

成功响应 `201`，`data` 为 `Dataset`（`source=upload`、`status=ready`、`case_count` 为有效行数）。CSV 同时归档到 MinIO `eval-artifacts/{dataset_id}/dataset.csv`。

错误：

| code | HTTP | 场景 |
|---|---|---|
| `42231` | 422 | 表头缺失、编码非 UTF-8、行格式错误、字段超长（`message` 指明行号） |
| `41331` | 413 | 文件超过 10MB |
| `41531` | 415 | 非 CSV 文件 |
| `42200` | 422 | `name` 为空/超长等 |

### 3.3 自动生成测试集

`POST /api/v1/eval/datasets/generate`

从知识库 chunk 抽样，调用 Qwen 生成问题与参考答案，异步执行。

请求：

```json
{
  "name": "自动生成-20261130",
  "description": "覆盖云南、四川线路",
  "knowledge_group_id": null,
  "case_count": 20
}
```

| 字段 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `name` | string | 否 | `自动生成-{yyyyMMddHHmmss}` | 1~100 字符 |
| `description` | string | 否 | `""` | ≤500 字符 |
| `knowledge_group_id` | string | 否 | `null` | 抽样范围；`null` 为全量 |
| `case_count` | integer | 否 | `20` | 1~200 |

响应 `202`：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "f1a2b3c4d5e6f708192a3b4c5d6e7f80",
    "name": "自动生成-20261130",
    "source": "generated",
    "status": "generating",
    "progress": 0,
    "case_count": 0,
    "knowledge_group_id": null,
    "knowledge_group_name": null,
    "error_message": null,
    "created_at": "2026-11-30T12:00:00Z",
    "updated_at": "2026-11-30T12:00:00Z"
  }
}
```

前端轮询 `GET /eval/datasets/{id}`，直到 `status=ready`（`case_count>0`）或 `failed`。

错误：`40401` 知识组不存在；`42200` 参数非法；`50331` LLM/Embedding 依赖不可用（任务创建失败）。

### 3.4 测试集详情

`GET /api/v1/eval/datasets/{id}`

返回 `Dataset`；不存在 → `404 DATASET_NOT_FOUND`。

### 3.5 测试集题目预览

`GET /api/v1/eval/datasets/{id}/cases`

Query：`page`（默认 1）、`page_size`（默认 20，1~100）。

响应 `data` 为分页结构，`items` 元素：

```json
{
  "case_index": 1,
  "question": "大理古城需要门票吗？",
  "reference_answer": "大理古城本身免费开放……"
}
```

> 生成中的测试集可能只有部分题目，`total` 为已生成数；只读，不提供在线编辑。

### 3.6 删除测试集

`DELETE /api/v1/eval/datasets/{id}`

- 成功 `204`，同时删除归档 CSV 与（如存在）生成产物。
- 任何 `run` 引用该测试集时拒绝删除：`409 DATASET_IN_USE`。
- 不存在 → `40432`。

---

## 4. 评估运行接口

### 4.1 启动评估

`POST /api/v1/eval/runs`

请求：

```json
{
  "name": "baseline-20261130",
  "dataset_id": "f1a2b3c4d5e6f708192a3b4c5d6e7f80",
  "knowledge_group_id": null,
  "config": {
    "top_k": 20,
    "top_n": 5,
    "rrf_k": 60,
    "enable_hyde": true,
    "enable_mcp": true,
    "llm_model": "qwen-flash",
    "embedding_model": "bge-m3"
  }
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string | 否 | 默认 `eval-{yyyyMMddHHmmss}`，1~100 字符 |
| `dataset_id` | string | 是 | 测试集必须为 `ready` |
| `knowledge_group_id` | string | 否 | 检索范围；`null` 时优先用测试集绑定组，再退化为全量 |
| `config` | object | 否 | 缺省字段取 2.4 默认值；提交后完整快照 |

服务端将 `dataset_id` 对应的题目复制为 `eval_cases`（`status` 初始为待执行），随后逐题调用 M2，**不写会话、不写消息集合**。

成功响应 `202`，`data` 为 `EvalRun`（`status=pending`、`progress.percent=0`、`aggregates=null`）。

错误：

| code | HTTP | 场景 |
|---|---|---|
| `40432` | 404 | 测试集不存在 |
| `40935` | 409 | 测试集未就绪（`generating/failed`）或题目为空 |
| `42232` | 422 | `config` 越界（如 `top_n > top_k`、模型名非法） |
| `40401` | 404 | 知识组不存在 |
| `50331` | 503 | 评估依赖不可用，任务未创建 |

### 4.2 运行列表

`GET /api/v1/eval/runs`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `status` | string | 否 | — | 按状态过滤 |
| `dataset_id` | string | 否 | — | 按测试集过滤 |
| `keyword` | string | 否 | — | 名称模糊匹配 |
| `page` | integer | 否 | `1` | ≥1 |
| `page_size` | integer | 否 | `10` | 1~100 |
| `sort` | string | 否 | `created_at:desc` | `created_at` / `finished_at` |

响应为分页结构，`items` 为 `EvalRun`（含 `config` 与已完成运行的 `aggregates`）。看板指标卡片可直接取该列表最新一条。

### 4.3 运行详情

`GET /api/v1/eval/runs/{id}`

返回 `EvalRun` 完整对象；不存在 → `404 RUN_NOT_FOUND`。

### 4.4 运行进度（轮询）

`GET /api/v1/eval/runs/{id}/status`

轻量接口，供前端轮询：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "status": "running",
    "progress": {
      "finished_cases": 12,
      "total_cases": 20,
      "percent": 60
    },
    "failed_case_count": 0,
    "aggregates": null,
    "error_message": null,
    "updated_at": "2026-11-30T12:05:30Z"
  }
}
```

- 终态：`success` / `failed` / `canceled`；前端停止轮询并拉取详情与看板数据。
- `canceling` 期间继续轮询，直到 `canceled`。

### 4.5 逐题结果列表

`GET /api/v1/eval/runs/{id}/cases`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `page` | integer | 否 | `1` | ≥1 |
| `page_size` | integer | 否 | `10` | 1~100 |
| `only_failed` | boolean | 否 | `false` | 仅看失败题目 |
| `sort` | string | 否 | `case_index:asc` | 支持 `case_index` 与五指标 key，如 `context_recall:asc` |

响应 `data` 为分页结构，`items` 为逐题摘要（`retrieved_contexts` 中的 `text` 截断至 200 字符），元素结构：

```json
{
  "case_index": 3,
  "question": "从昆明到大理有哪些交通方式？",
  "reference_answer": "可选择高铁、动车、长途汽车或自驾。",
  "generated_answer_preview": "从昆明到大理可以乘坐高铁，约 2 小时……",
  "metrics": {
    "context_recall": 1.0,
    "context_precision": 0.8333,
    "faithfulness": 0.9,
    "answer_relevancy": 0.9121,
    "answer_correctness": 0.875
  },
  "latency_ms": 2210,
  "status": "success",
  "error_message": null
}
```

> 摘要不含 `case_id`；单题详情用 `case_index` 作为路径参数（见 4.6）。

### 4.6 单题详情

`GET /api/v1/eval/runs/{id}/cases/{case_index}`

返回完整 `EvalCase`（`retrieved_contexts` 为完整文本）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "case_index": 3,
    "question": "从昆明到大理有哪些交通方式？",
    "reference_answer": "可选择高铁、动车、长途汽车或自驾。",
    "retrieved_contexts": [
      {
        "chunk_id": "8f14...:45",
        "doc_id": "8f14...",
        "doc_name": "云南交通指南.pdf",
        "page_no": 7,
        "type": "text",
        "score": 0.9123,
        "text": "昆明至大理可乘动车，最快约 2 小时到达……"
      }
    ],
    "generated_answer": "从昆明到大理可以乘坐高铁或动车……",
    "metrics": {
      "context_recall": 1.0,
      "context_precision": 0.8333,
      "faithfulness": 0.9,
      "answer_relevancy": 0.9121,
      "answer_correctness": 0.875
    },
    "latency_ms": 2210,
    "status": "success",
    "error_message": null
  }
}
```

错误：`40431` 运行不存在；`40433` 题号不存在。

### 4.7 导出结果 CSV

`GET /api/v1/eval/runs/{id}/export`

- 仅终态（`success` / `failed` / `canceled`）可导出；`pending/running/canceling` → `409 RUN_NOT_FINISHED`。
- 响应 `Content-Type: text/csv; charset=utf-8`，文件名 `eval_{run_id}.csv`，带 UTF-8 BOM。
- 列：

```
case_index,question,reference_answer,retrieved_contexts,generated_answer,context_recall,context_precision,faithfulness,answer_relevancy,answer_correctness,latency_ms,status
```

- `retrieved_contexts` 列存放 JSON 字符串（`[{doc_name,page_no,type,score,text}]`），避免换行破坏 CSV 结构。
- 空指标输出空字符串。

### 4.8 取消运行

`POST /api/v1/eval/runs/{id}/cancel`

- `pending` / `running` → 返回 `202`，状态置为 `canceling`；当前题完成后停止，未执行题目标记跳过，已产生结果保留。
- `canceling` / `canceled` → 幂等返回 `200`，`data` 为当前 `EvalRun` 状态摘要。
- `success` / `failed` → `409 RUN_NOT_RUNNING`。

响应示例（202）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "status": "canceling"
  }
}
```

### 4.9 删除运行

`DELETE /api/v1/eval/runs/{id}`

- 终态可删，`204`；级联删除 `eval_cases`、结果 CSV 与 `eval-artifacts` 产物。
- `pending/running/canceling` → `409 RUN_IN_PROGRESS`，须先取消。
- 不存在 → `40431`。

---

## 5. 看板数据接口

### 5.1 多运行对比

`GET /api/v1/eval/compare?ids=<id1>,<id2>[,<id3>...]`

约束：

- `ids` 2~5 个，去重；全部存在且为终态，且属于同一 `dataset_id`（不同测试集不可比）。
- 任一 id 不存在 → `40431`；存在未结束运行 → `409 RUN_NOT_FINISHED`；测试集不一致或参数非法 → `42200`。
- 用于雷达图叠加、参数对比柱状图。

响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "dataset_id": "f1a2...",
    "dataset_name": "travel_eval",
    "runs": [
      {
        "id": "a1b2...",
        "name": "baseline",
        "created_at": "2026-11-30T12:00:00Z",
        "config": { "top_k": 20, "top_n": 5, "rrf_k": 60, "enable_hyde": true, "enable_mcp": true, "llm_model": "qwen-flash", "embedding_model": "bge-m3", "chunk_size": null, "chunk_overlap": null },
        "aggregates": {
          "context_recall": 0.82,
          "context_precision": 0.79,
          "faithfulness": 0.91,
          "answer_relevancy": 0.88,
          "answer_correctness": 0.80,
          "case_count": 20,
          "success_case_count": 20,
          "failed_case_count": 0,
          "avg_latency_ms": 2350
        }
      },
      {
        "id": "b2c3...",
        "name": "topk-30",
        "created_at": "2026-11-30T13:00:00Z",
        "config": { "top_k": 30, "top_n": 5, "rrf_k": 60, "enable_hyde": true, "enable_mcp": true, "llm_model": "qwen-flash", "embedding_model": "bge-m3", "chunk_size": null, "chunk_overlap": null },
        "aggregates": {
          "context_recall": 0.87,
          "context_precision": 0.76,
          "faithfulness": 0.91,
          "answer_relevancy": 0.89,
          "answer_correctness": 0.83,
          "case_count": 20,
          "success_case_count": 20,
          "failed_case_count": 0,
          "avg_latency_ms": 2610
        }
      }
    ],
    "metrics": {
      "context_recall": [
        { "id": "a1b2...", "value": 0.82 },
        { "id": "b2c3...", "value": 0.87 }
      ],
      "context_precision": [
        { "id": "a1b2...", "value": 0.79 },
        { "id": "b2c3...", "value": 0.76 }
      ],
      "faithfulness": [
        { "id": "a1b2...", "value": 0.91 },
        { "id": "b2c3...", "value": 0.91 }
      ],
      "answer_relevancy": [
        { "id": "a1b2...", "value": 0.88 },
        { "id": "b2c3...", "value": 0.89 }
      ],
      "answer_correctness": [
        { "id": "a1b2...", "value": 0.80 },
        { "id": "b2c3...", "value": 0.83 }
      ]
    },
    "config_diff": {
      "top_k": { "a1b2...": 20, "b2c3...": 30 }
    }
  }
}
```

- `metrics` 按指标给出各 run 的值，直接驱动雷达图/柱状图；某 run 缺少该指标时为 `null`。
- `config_diff` 只列出取值不同的配置项，值以 run id 为键。
- 对比要求所有 run 使用同一测试集；跨测试集的指标不具可比性，接口直接拒绝。

### 5.2 指标趋势

`GET /api/v1/eval/trend`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `metrics` | string | 否 | 全部五项 | 逗号分隔，如 `context_recall,faithfulness` |
| `dataset_id` | string | 否 | — | 限定测试集，保证可比性 |
| `knowledge_group_id` | string | 否 | — | 限定知识组 |
| `limit` | integer | 否 | `20` | 最近 N 次运行，1~100 |

响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "metrics": ["context_recall", "faithfulness"],
    "points": [
      {
        "id": "a1b2...",
        "name": "baseline",
        "created_at": "2026-11-30T12:00:00Z",
        "dataset_id": "f1a2...",
        "metrics": {
          "context_recall": 0.82,
          "faithfulness": 0.91
        }
      },
      {
        "id": "b2c3...",
        "name": "topk-30",
        "created_at": "2026-11-30T13:00:00Z",
        "dataset_id": "f1a2...",
        "metrics": {
          "context_recall": 0.87,
          "faithfulness": 0.91
        }
      }
    ]
  }
}
```

- 仅纳入 `status=success` 且有聚合结果的运行。
- `points` 按 `created_at` 升序，便于直接绘制折线。
- 指标值缺失时为 `null`，前端断点处理。

---

## 6. 前端对接建议

### 6.1 评估看板映射

| 看板组件 | 数据来源 |
|---|---|
| `MetricCards`（五指标卡片） | `GET /eval/runs?page=1&page_size=1` 取最新 `success` run 的 `aggregates` 与 `case_count` |
| `MetricRadar`（雷达图） | `GET /eval/compare?ids=...` 的 `metrics` |
| `RunTrend`（趋势图） | `GET /eval/trend?metrics=...&dataset_id=...` |
| `RunCompare`（对比柱状图） | `GET /eval/compare?ids=...` 的 `metrics` + `config_diff` |
| `CaseTable`（逐题明细） | `GET /eval/runs/{id}/cases`，展开项调 `.../cases/{case_index}` |
| 导出按钮 | `GET /eval/runs/{id}/export`（`responseType: 'blob'`） |

页面只展示评估数据，不展示系统监控指标（CPU、QPS、延迟分布等）。

### 6.2 启动评估交互

1. 选择测试集（`ready` 才可选）与知识组，填写参数（折叠面板，默认值来自 2.4）。
2. 提交后进入运行详情页，轮询 `status`，展示进度条与已完成题数。
3. 终态后刷新详情与逐题列表；对比页允许勾选 2~5 个同测试集运行。
4. 取消按钮仅在 `pending/running` 可用；删除仅在终态可用。

### 6.3 测试集生成交互

- 生成中列表显示“生成中 + 进度”，每 2~3s 轮询详情；完成后可预览题目。
- 生成失败展示 `error_message`，允许重新生成；不提供前端编辑 CSV 的能力（如需修改，重新上传覆盖为新测试集）。

### 6.4 指标展示

- 统一保留 4 位小数，卡片显示为百分比时可乘以 100（如 `0.8231 → 82.31%`），但接口始终返回 0~1 小数。
- `null` 指标显示“—”，不按 0 处理，避免拉低视觉均值。
- 雷达图五轴顺序固定：Context Recall → Context Precision → Faithfulness → Answer Relevancy → Answer Correctness。

---

## 7. 错误码

| code | HTTP | 常量 | 场景 |
|---|---|---|---|
| `40431` | 404 | `RUN_NOT_FOUND` | 评估运行不存在 |
| `40432` | 404 | `DATASET_NOT_FOUND` | 测试集不存在 |
| `40433` | 404 | `CASE_NOT_FOUND` | 题号不存在 |
| `40931` | 409 | `RUN_IN_PROGRESS` | 运行中，无法删除 |
| `40932` | 409 | `DATASET_IN_USE` | 测试集被运行引用，无法删除 |
| `40933` | 409 | `RUN_NOT_RUNNING` | 运行已结束，无法取消 |
| `40934` | 409 | `RUN_NOT_FINISHED` | 运行未结束，无法导出/对比 |
| `40935` | 409 | `DATASET_NOT_READY` | 测试集未就绪，无法启动评估 |
| `41331` | 413 | `FILE_TOO_LARGE` | 测试集 CSV 超过 10MB |
| `41531` | 415 | `UNSUPPORTED_FILE_TYPE` | 非 CSV 文件 |
| `42231` | 422 | `DATASET_FORMAT_INVALID` | CSV 表头/行数据/编码不合法 |
| `42232` | 422 | `EVAL_CONFIG_INVALID` | 评估参数越界或模型名非法 |
| `50331` | 503 | `EVAL_DEPENDENCY_UNAVAILABLE` | LLM/Embedding/存储不可用，任务无法创建 |

> 单题评估失败不是接口错误：run 以 `success` + `failed_case_count` 体现，逐题 `status=failed` 并记录 `error_message`；仅当所有题目失败或依赖不可用时，run 置为 `failed`。
