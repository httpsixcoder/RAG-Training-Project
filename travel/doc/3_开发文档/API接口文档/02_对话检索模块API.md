# 对话检索模块 API

> 模块：M2 检索对话 + M3 会话管理
> 版本：v1.0
> 权限：`user` / `admin`（仅访问本人会话）
> 关联文档：[00_接口总览.md](./00_接口总览.md)、[01_导入模块API.md](./01_导入模块API.md)

---

## 1. 模块概述

用户以自然语言提问，系统完成检索与生成并给出引用：

```
提问 + 会话历史
   → 景点识别 / 问题改写
   → 三路检索：① Milvus 向量召回 Top-K  ② HyDE 假设答案检索  ③ MCP 联网搜索
   → 前两路 RRF 融合
   → 融合结果 + MCP 结果统一 BGE-M3 重排 Top-N
   → 组装上下文 + 引用
   → Qwen-Flash 生成
   → 同步返回 / SSE 流式返回
   → 用户消息与助手消息落 MongoDB
```

要点：

- 支持单轮与多轮；多轮时服务端按 `session_id` 读取最近历史参与改写与生成。
- 三路检索可独立开关；任何一路失败降级，不阻断主链路。
- 无命中或低置信时返回兜底话术，不臆造答案。
- 回答引用统一结构 `{doc_id, doc_name, page_no, chunk_id, score, url}`。
- 评估模块复用本模块的检索与生成能力，但**不写会话**。

---

## 2. 枚举与对象

### 2.1 会话 `Session`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 会话 ID |
| `title` | string | 标题，默认“新会话”，可重命名 |
| `knowledge_group_id` | string \| null | 绑定的知识组；`null` 表示不限定 |
| `knowledge_group_name` | string \| null | 知识组名称（冗余展示） |
| `message_count` | integer | 消息总数（含用户与助手） |
| `last_message_preview` | string \| null | 最近一条消息摘要，≤50 字符 |
| `last_message_at` | datetime \| null | 最近消息时间 |
| `created_at` | datetime | 创建时间 |
| `updated_at` | datetime | 更新时间（新消息、重命名均刷新） |

### 2.2 消息 `Message`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 消息 ID |
| `session_id` | string | 所属会话 |
| `role` | string | `user` / `assistant` |
| `content` | string | 消息正文；Markdown |
| `citations` | `Citation[]` | 助手消息的引用；用户消息为 `[]` |
| `status` | string | `completed` / `fallback` / `error` / `aborted` |
| `latency_ms` | integer \| null | 助手消息生成耗时；用户消息为 `null` |
| `created_at` | datetime | 创建时间 |

消息状态：

| 值 | 说明 |
|---|---|
| `completed` | 正常生成完成 |
| `fallback` | 未命中/低置信，返回兜底话术 |
| `error` | 生成过程中失败，可能保留部分内容 |
| `aborted` | 客户端中断，保留已生成部分 |

### 2.3 引用 `Citation`

| 字段 | 类型 | 说明 |
|---|---|---|
| `chunk_id` | string \| null | 本地 chunk ID；联网结果可为 `null` |
| `doc_id` | string \| null | 文档 ID；联网结果可为 `null` |
| `doc_name` | string | 文档名；联网结果为 `联网搜索` |
| `page_no` | integer \| null | 页码；联网结果为 `null` |
| `type` | string | `text` / `image` / `web` |
| `score` | number | 最终排序分值（0~1，跨路线不可直接比较） |
| `rank` | integer | 最终引用序号，从 1 开始 |
| `snippet` | string | 引用摘要，≤200 字符 |
| `url` | string | 原文/图片/网页访问地址（预签名，默认 1 小时有效） |
| `image_url` | string \| null | 图片类型引用为图片地址；否则 `null` |

### 2.4 检索参数 `RetrievalOptions`

| 字段 | 类型 | 默认 | 约束 | 说明 |
|---|---|---|---|---|
| `top_k` | integer | 服务配置（建议 20） | 1~100 | 每路向量召回条数 |
| `top_n` | integer | 服务配置（建议 5） | 1~20，且 ≤ `top_k` | 重排后进入上下文条数 |
| `rrf_k` | integer | 服务配置（建议 60） | 1~1000 | RRF 融合参数 |
| `enable_hyde` | boolean | `true` | — | 是否启用 HyDE 检索 |
| `enable_mcp` | boolean | `true` | — | 是否启用 MCP 联网搜索 |

> 前端常规使用不传 `options`，由服务端配置决定；传了则仅对本次请求生效，并受服务端上下限约束。评估模块通过 run 的 `config` 独立控制。

---

## 3. 接口

### 3.1 提问（非流式）

`POST /api/v1/chat`

请求：

```json
{
  "question": "云南大理古城有什么必去的景点？",
  "session_id": "d2f1c0b9a8e74635b1c2d3e4f5a6b7c8",
  "knowledge_group_id": null,
  "options": {
    "top_k": 20,
    "top_n": 5,
    "rrf_k": 60,
    "enable_hyde": true,
    "enable_mcp": true
  }
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `question` | string | 是 | 去首尾空格后 1~1000 字符 |
| `session_id` | string | 否 | 不传则自动新建会话，标题取问题前 30 字符 |
| `knowledge_group_id` | string | 否 | 仅对本次检索生效；不传则用会话绑定组；会话未绑定则按服务配置（默认全量） |
| `options` | object | 否 | 见 2.4 |

成功响应 `200`：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "session_id": "d2f1c0b9a8e74635b1c2d3e4f5a6b7c8",
    "user_message_id": "5e6f708192a3b4c5d6e7f8091a2b3c4d",
    "assistant_message_id": "6f708192a3b4c5d6e7f8091a2b3c4d5e",
    "question": "云南大理古城有什么必去的景点？",
    "answer": "大理古城内值得优先安排的景点有：1）五华楼……",
    "citations": [
      {
        "chunk_id": "8f14e45fceea167a5a36dedd4bea2543:12",
        "doc_id": "8f14e45fceea167a5a36dedd4bea2543",
        "doc_name": "云南旅游攻略.pdf",
        "page_no": 18,
        "type": "text",
        "score": 0.8731,
        "rank": 1,
        "snippet": "五华楼位于大理古城中心，是古城的标志性建筑之一……",
        "url": "http://minio.local/raw-docs/8f14.../云南旅游攻略.pdf?...#page=18",
        "image_url": null
      }
    ],
    "fallback": false,
    "fallback_reason": null,
    "retrieval": {
      "routes": ["vector", "hyde", "mcp"],
      "degraded_routes": [],
      "candidate_count": 38,
      "reranked_count": 5
    },
    "usage": {
      "prompt_tokens": 1520,
      "completion_tokens": 186,
      "total_tokens": 1706
    },
    "latency_ms": 2431,
    "created_at": "2026-11-30T11:00:00Z"
  }
}
```

`fallback_reason` 取值：`no_hit`（召回为空）、`low_confidence`（低于阈值）、`retrieval_error`（检索全部失败）、`null`（非兜底）。

多轮说明：

- 服务端读取该会话最近 `history_limit`（配置）条 `status ∈ {completed, fallback}` 的助手消息及对应用户消息，用于问题改写与生成。
- `error` / `aborted` 消息不参与历史上下文。
- 用户消息在请求开始即落库；助手消息在生成完成后落库，生成失败时以 `status=error` 落库（内容可能为空）。

错误：

| code | HTTP | 场景 |
|---|---|---|
| `40421` | 404 | `session_id` 不存在或不属于当前用户 |
| `40401` | 404 | `knowledge_group_id` 不存在 |
| `42200` | 422 | 参数校验失败（问题为空/超长、`top_n > top_k` 等） |
| `42921` | 429 | 提问频率超限 |
| `50321` | 503 | LLM 不可用/生成失败（不返回编造答案） |

### 3.2 提问（SSE 流式）

`POST /api/v1/chat/stream`

请求体与 3.1 完全一致。响应：

```http
HTTP/1.1 200 OK
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache
Connection: keep-alive
X-Accel-Buffering: no
```

> 若请求在流开始前即失败（鉴权、参数、会话不存在），仍返回普通 JSON 错误（对应 HTTP 状态码）；一旦返回 `200` 并建立事件流，后续错误通过 `event: error` 下发。

#### 3.2.1 事件序列

```
event: meta
data: {...}

event: delta
data: {...}
（可多次）

event: citations
data: {...}

event: done
data: {...}
```

| 事件 | 时机 | data 字段 |
|---|---|---|
| `meta` | 首个事件，流建立后立即发送 | `session_id`、`user_message_id`、`assistant_message_id`、`retrieval`（结构同 3.1） |
| `delta` | 生成过程中增量文本 | `content`（本次增量，拼接即完整答案） |
| `citations` | 生成结束、`done` 之前 | `citations`（`Citation[]`） |
| `done` | 成功结束，最后发送 | `assistant_message_id`、`fallback`、`fallback_reason`、`usage`、`latency_ms` |
| `error` | 生成中途失败 | `code`、`message`；发送后关闭连接，不再发 `done` |

心跳：每 15 秒发送注释行 `: ping`，前端解析时忽略以 `:` 开头的行。

#### 3.2.2 原始报文示例

```
event: meta
data: {"session_id":"d2f1...","user_message_id":"5e6f...","assistant_message_id":"6f70...","retrieval":{"routes":["vector","hyde","mcp"],"degraded_routes":[],"candidate_count":38,"reranked_count":5}}

event: delta
data: {"content":"大理古城内值得优先安排的景点有："}

event: delta
data: {"content":"1）五华楼……"}

event: citations
data: {"citations":[{"chunk_id":"8f14...:12","doc_id":"8f14...","doc_name":"云南旅游攻略.pdf","page_no":18,"type":"text","score":0.8731,"rank":1,"snippet":"五华楼位于……","url":"http://minio.local/...","image_url":null}]}

event: done
data: {"assistant_message_id":"6f70...","fallback":false,"fallback_reason":null,"usage":{"prompt_tokens":1520,"completion_tokens":186,"total_tokens":1706},"latency_ms":2431}
```

#### 3.2.3 中断与持久化

- 客户端通过 `AbortController.abort()` 关闭连接；服务端停止生成，将已生成部分以 `status=aborted` 落库。
- `error` 事件后，助手消息以 `status=error` 落库（保留已生成部分），用户可重新提问。
- 不支持断线重连续传；前端重连后通过 `GET /sessions/{id}/messages` 拉取已落库内容。

### 3.3 检索调试

`POST /api/v1/retrieval/search`

只执行检索与重排，不生成回答、不写会话，用于管理端排查召回质量与评估联调。

请求：

```json
{
  "question": "大理古城门票多少钱？",
  "knowledge_group_id": null,
  "options": {
    "top_k": 20,
    "top_n": 10,
    "rrf_k": 60,
    "enable_hyde": true,
    "enable_mcp": true
  }
}
```

响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "question": "大理古城门票多少钱？",
    "rewritten_question": "大理古城 门票 价格 2026",
    "spots": ["大理古城"],
    "options_used": {
      "top_k": 20,
      "top_n": 10,
      "rrf_k": 60,
      "enable_hyde": true,
      "enable_mcp": true
    },
    "routes": {
      "vector": { "enabled": true, "candidate_count": 20, "latency_ms": 86, "error": null },
      "hyde":   { "enabled": true, "candidate_count": 20, "latency_ms": 1310, "error": null },
      "mcp":    { "enabled": true, "candidate_count": 5,  "latency_ms": 920, "error": null }
    },
    "candidates": [
      {
        "chunk_id": "8f14...:31",
        "doc_id": "8f14...",
        "doc_name": "云南旅游攻略.pdf",
        "page_no": 22,
        "type": "text",
        "route": "vector",
        "text": "大理古城维护费……",
        "url": "http://minio.local/...#page=22",
        "vector_score": 0.7621,
        "rerank_score": 0.9032,
        "score": 0.9032,
        "rank": 1
      }
    ],
    "latency_ms": 2380
  }
}
```

`candidates` 说明：

- 按 `rank` 升序，最多 `top_n` 条（上限 20，调试可取大值）。
- `route` 为该结果来源：`vector` / `hyde` / `mcp`；MCP 结果 `doc_id`、`chunk_id`、`page_no` 可为 `null`，`doc_name` 为 `联网搜索`，`url` 为外部网页地址。
- `vector_score` 仅向量/HyDE 路线有；`rerank_score` 为重排分值；`score` 为最终排序分值。
- `routes.*.error` 记录该路降级原因（超时、服务不可用等），便于排查；单路失败不导致接口失败。

错误：`40401` 知识组不存在；`50322` Embedding 服务不可用导致本地检索完全无法进行；`50421` 检索整体超时。MCP 失败只体现在 `routes.mcp.error`。

### 3.4 新建会话

`POST /api/v1/sessions`

请求：

```json
{
  "title": "云南行程咨询",
  "knowledge_group_id": "3e6a...c902"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `title` | string | 否 | 默认“新会话”，1~100 字符 |
| `knowledge_group_id` | string | 否 | 绑定知识组；`null` 表示不限定 |

响应 `201`，`data` 为 `Session`。错误：`40401` 知识组不存在；`42200` 标题非法。

### 3.5 会话列表

`GET /api/v1/sessions`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `keyword` | string | 否 | — | 标题模糊匹配 |
| `knowledge_group_id` | string | 否 | — | 按绑定知识组过滤 |
| `page` | integer | 否 | `1` | ≥1 |
| `page_size` | integer | 否 | `20` | 1~100 |
| `sort` | string | 否 | `updated_at:desc` | `updated_at` / `created_at` |

响应为分页结构，`items` 为 `Session`。仅返回当前用户自己的会话。

### 3.6 会话详情

`GET /api/v1/sessions/{id}`

返回 `Session`；不存在或非本人 → `404 SESSION_NOT_FOUND`。

### 3.7 重命名会话

`PATCH /api/v1/sessions/{id}`

请求：

```json
{ "title": "大理 + 丽江 5 日游" }
```

- `title` 必填，去空格后 1~100 字符。
- 成功返回更新后的 `Session`。
- 错误：`40421` 不存在；`42200` 标题非法。

### 3.8 删除会话

`DELETE /api/v1/sessions/{id}`

- 级联删除该会话全部消息；成功返回 `204 No Content`（无响应体）。
- 不存在或非本人 → `40421`。
- 删除不可恢复；前端需二次确认。

### 3.9 会话消息

`GET /api/v1/sessions/{id}/messages`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `page` | integer | 否 | `1` | ≥1 |
| `page_size` | integer | 否 | `20` | 1~100 |
| `order` | string | 否 | `asc` | `asc` 按时间正序；`desc` 按时间倒序 |

响应为分页结构，`items` 为 `Message`：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "total": 12,
    "page": 1,
    "page_size": 20,
    "items": [
      {
        "id": "5e6f...",
        "session_id": "d2f1...",
        "role": "user",
        "content": "云南大理古城有什么必去的景点？",
        "citations": [],
        "status": "completed",
        "latency_ms": null,
        "created_at": "2026-11-30T11:00:00Z"
      },
      {
        "id": "6f70...",
        "session_id": "d2f1...",
        "role": "assistant",
        "content": "大理古城内值得优先安排的景点有：……",
        "citations": [
          {
            "chunk_id": "8f14...:12",
            "doc_id": "8f14...",
            "doc_name": "云南旅游攻略.pdf",
            "page_no": 18,
            "type": "text",
            "score": 0.8731,
            "rank": 1,
            "snippet": "五华楼位于……",
            "url": "http://minio.local/...",
            "image_url": null
          }
        ],
        "status": "completed",
        "latency_ms": 2431,
        "created_at": "2026-11-30T11:00:02Z"
      }
    ]
  }
}
```

- 消息按 `created_at` 与写入顺序稳定排序。
- 历史消息中的引用 `url` 为查询时重新生成的预签名地址，每次拉取可能不同。

---

## 4. 检索与兜底策略

| 场景 | 行为 |
|---|---|
| HyDE 调用失败/超时 | 跳过 HyDE，仅用向量 + MCP；`degraded_routes` 记录 `hyde` |
| MCP 失败/超时 | 跳过联网搜索；`degraded_routes` 记录 `mcp` |
| 向量检索失败 | 若 HyDE 有结果则继续；否则尝试仅 MCP；全部失败则兜底 |
| 召回为空 / 重排后低于阈值 | 返回兜底话术，`fallback=true`，`fallback_reason` 标明原因 |
| 生成失败 | HTTP `50321`（非流式）/ `error` 事件（流式），不伪造答案 |
| 引用去重 | 按 `chunk_id`（MCP 按 `url`）去重，最多 `top_n` 条 |
| 引用顺序 | 与重排分值一致，`rank` 从 1 开始 |

兜底话术由服务端 Prompt/话术配置统一维护，前端不拼接；前端只根据 `fallback` 标记做弱化样式。

---

## 5. 前端对接建议

### 5.1 SSE 解析

`EventSource` 不支持 POST，使用 `fetch` + `ReadableStream`：

```ts
// src/api/chat.ts（示意）
export async function chatStream(
  body: ChatRequest,
  onEvent: (evt: string, data: any) => void,
  signal: AbortSignal,
) {
  const resp = await fetch(`${BASE}/chat/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(body),
    signal,
  })
  if (!resp.ok) {
    // 流开始前的普通 JSON 错误
    throw await resp.json()
  }

  const reader = resp.body!.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    // SSE 事件以空行分隔
    let idx: number
    while ((idx = buffer.indexOf('\n\n')) >= 0) {
      const frame = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      if (frame.startsWith(':')) continue // 心跳

      let event = 'message'
      const dataLines: string[] = []
      for (const line of frame.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
      }
      if (dataLines.length) onEvent(event, JSON.parse(dataLines.join('\n')))
    }
  }
}
```

### 5.2 页面交互

- 发送后立即在消息流插入用户消息与“思考中”占位；收到 `meta` 后创建助手消息气泡并记录 `session_id`（若为新会话，刷新会话列表）。
- 收到 `delta` 追加文本并节流渲染（建议 50ms 合并）；收到 `citations` 渲染引用卡片；收到 `done` 结束 loading、展示耗时，刷新会话列表以更新标题与 `last_message_preview`。
- 收到 `error` 时结束 loading，保留已生成内容并展示重试提示（重新提问）。
- 生成期间禁用发送按钮，提供“停止生成”（调用 `AbortController.abort()`）。
- 引用点击：`url` 新窗口打开；`type=image` 优先展示 `image_url` 大图；`web` 外链标注“联网搜索”。

### 5.3 会话侧栏

- 进入页面加载会话列表；点击会话加载消息（`order=asc`，首屏取最近一页时可用 `order=desc&page=1` 后反转展示）。
- 新建会话可直接在输入框提问，由后端自动建会话；也可先建空会话。
- 重命名使用行内编辑或弹窗；删除二次确认。

---

## 6. 错误码

| code | HTTP | 常量 | 场景 |
|---|---|---|---|
| `40421` | 404 | `SESSION_NOT_FOUND` | 会话不存在或非本人 |
| `42221` | 422 | `QUESTION_INVALID` | 问题为空/超长 |
| `42921` | 429 | `CHAT_RATE_LIMITED` | 提问频率超限 |
| `50321` | 503 | `LLM_UNAVAILABLE` | 大模型不可用/生成失败 |
| `50322` | 503 | `EMBEDDING_UNAVAILABLE` | 向量化服务不可用（调试接口） |
| `50421` | 504 | `RETRIEVAL_TIMEOUT` | 检索整体超时（调试接口） |
| `40401` | 404 | `KNOWLEDGE_GROUP_NOT_FOUND` | 知识组不存在（知识组模块） |

> 正式问答链路优先降级与兜底，不轻易向用户抛出 `50322/50421`；这两类错误主要出现在检索调试接口。
