# 导入模块 API

> 模块：M1 文档导入 + M3 文档管理（文档上传、状态、列表、删除）
> 版本：v1.0
> 权限：`admin`
> 关联文档：[00_接口总览.md](./00_接口总览.md)、`../1_知识组/旅游管理spec.md`

---

## 1. 模块概述

管理员上传旅游资料（PDF / 图片），系统异步完成：落 MinIO → 建任务 → MinerU 解析 → 图片抽取入 MinIO → 文本切块 → BGE-M3 向量化 → 写 Milvus + MongoDB 元数据 → 任务终态。

```
POST /documents/upload
        │ 202 { id, task_id }
        ▼
pending → processing（parsing → chunking → embedding → indexing）→ success
                                                              └→ failed（可重试）
```

要点：

- 上传接口只做校验、落原始文件、建任务，立即返回；解析与向量化在后台执行。
- 前端通过 `GET /documents/{id}/status` 轮询进度。
- 删除采用“先逻辑删、再清向量与对象”，清理任务可查、失败可补偿。
- 文档切块与引用强绑定：每个 chunk 携带 `doc_id / page_no / source_path`，供对话引用落位。

---

## 2. 枚举与对象

### 2.1 文档状态 `DocumentStatus`

| 值 | 说明 |
|---|---|
| `pending` | 已上传，等待处理 |
| `processing` | 解析/切块/向量化/入库中 |
| `success` | 导入成功，可被检索 |
| `failed` | 导入失败，可重试 |

### 2.2 导入阶段 `ImportStage`

| 值 | 说明 | 进度参考 |
|---|---|---|
| `uploaded` | 原始文件已落 MinIO、任务已建 | 0 |
| `parsing` | MinerU 解析 PDF / 图片入库与 VLM 描述 | 0~40 |
| `chunking` | 文本切块、补充元数据 | 40~55 |
| `embedding` | BGE-M3 向量化 | 55~85 |
| `indexing` | 写 Milvus 与 MongoDB 元数据 | 85~100 |
| `done` | 完成 | 100 |

> `progress` 为 0~100 的近似值，按阶段加权估算，仅用于展示，不作为精确百分比承诺。

### 2.3 文档摘要 `DocumentSummary`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 文档 ID |
| `doc_name` | string | 文档名称（默认取原始文件名） |
| `doc_type` | string | `pdf` / `image` |
| `file_ext` | string | `pdf` / `jpg` / `jpeg` / `png` / `webp` |
| `file_size` | integer | 字节数 |
| `file_hash` | string | SHA-256，用于去重 |
| `knowledge_group_id` | string | 所属知识组 ID |
| `knowledge_group_name` | string | 所属知识组名称（冗余展示） |
| `status` | string | 见 2.1 |
| `stage` | string | 见 2.2 |
| `progress` | integer | 0~100 |
| `chunk_count` | integer | 已入库 chunk 数（成功前为 0） |
| `image_count` | integer | 抽取图片数 |
| `page_count` | integer | PDF 页数；图片为 1 |
| `error_message` | string \| null | 失败原因 |
| `created_at` | datetime | 上传时间 |
| `updated_at` | datetime | 最近更新时间 |
| `finished_at` | datetime \| null | 终态时间 |

### 2.4 文档详情 `DocumentDetail`

在 `DocumentSummary` 基础上增加：

| 字段 | 类型 | 说明 |
|---|---|---|
| `source_url` | string | 原始文件临时访问地址（预签名，默认 30 分钟有效） |
| `source_url_expires_at` | datetime | 上述地址过期时间 |
| `import_task` | object \| null | 最近一次导入任务摘要，结构见 2.5 |

### 2.5 导入任务 `ImportTask`

| 字段 | 类型 | 说明 |
|---|---|---|
| `task_id` | string | 任务 ID |
| `type` | string | `ingest`（导入）/ `cleanup`（删除清理） |
| `doc_id` | string | 关联文档 ID |
| `doc_name` | string | 文档名称 |
| `status` | string | `pending` / `processing` / `success` / `failed` |
| `stage` | string | 导入阶段见 2.2；清理阶段为 `vector_purge` / `object_purge` / `done` |
| `progress` | integer | 0~100 |
| `retry_count` | integer | 已重试次数 |
| `error_message` | string \| null | 失败原因 |
| `created_at` | datetime | 创建时间 |
| `started_at` | datetime \| null | 开始执行时间 |
| `finished_at` | datetime \| null | 终态时间 |

---

## 3. 接口

### 3.1 上传文档

`POST /api/v1/documents/upload`

`Content-Type: multipart/form-data`

| 字段 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `file` | file | 是 | — | PDF 或图片；PDF ≤ 100MB，图片 ≤ 20MB |
| `knowledge_group_id` | string | 否 | 默认知识组 | 归属知识组；不传或传空归入默认组 |
| `doc_name` | string | 否 | 原始文件名 | 展示名称，1~200 字符 |
| `chunk_size` | integer | 否 | 服务配置 | 切块大小，200~2000（字符） |
| `chunk_overlap` | integer | 否 | 服务配置 | 切块重叠，0~`chunk_size/2` |
| `enable_vlm` | boolean | 否 | 服务配置 | 是否为图片生成描述（VLM） |

文件类型：`pdf`、`jpg`、`jpeg`、`png`、`webp`；其他类型拒绝。

成功响应 `202 Accepted`：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "8f14e45fceea167a5a36dedd4bea2543",
    "task_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "status": "pending",
    "duplicated": false
  }
}
```

重复文件（同一知识组内 `file_hash` 相同）返回 `409`：

```json
{
  "code": 40911,
  "message": "该文件已存在于当前知识组",
  "data": {
    "id": "8f14e45fceea167a5a36dedd4bea2543",
    "doc_name": "云南旅游攻略.pdf",
    "status": "success"
  }
}
```

错误：

| code | HTTP | 场景 |
|---|---|---|
| `40911` | 409 | 同组内文件重复 |
| `41311` | 413 | 文件超限 |
| `41511` | 415 | 文件类型不支持 |
| `40401` | 404 | `knowledge_group_id` 不存在（知识组模块错误码） |
| `42200` | 422 | `chunk_overlap ≥ chunk_size`、命名超长等参数错误 |
| `50311` | 503 | MinIO / MongoDB 写入失败，未创建任务 |

处理流程（服务端）：

1. 校验类型、大小、知识组；计算 SHA-256 去重。
2. 原始文件写入 MinIO：`raw-docs/{doc_id}/{filename}`。
3. MongoDB 写 `documents`（`status=pending`）与 `import_tasks`（`status=pending`）。
4. 提交后台任务，立即返回。

### 3.2 文档列表

`GET /api/v1/documents`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `keyword` | string | 否 | — | 文档名称模糊匹配（转义特殊字符） |
| `knowledge_group_id` | string | 否 | — | 按知识组过滤 |
| `status` | string | 否 | — | `pending` / `processing` / `success` / `failed` |
| `doc_type` | string | 否 | — | `pdf` / `image` |
| `created_from` | datetime | 否 | — | 上传时间闭区间起点 |
| `created_to` | datetime | 否 | — | 上传时间闭区间终点 |
| `page` | integer | 否 | `1` | ≥1 |
| `page_size` | integer | 否 | `10` | 1~100 |
| `sort` | string | 否 | `created_at:desc` | 支持 `created_at` / `doc_name` / `file_size` |

响应 `data` 为分页结构，`items` 为 `DocumentSummary`（不含临时地址）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "total": 1,
    "page": 1,
    "page_size": 10,
    "items": [
      {
        "id": "8f14e45fceea167a5a36dedd4bea2543",
        "doc_name": "云南旅游攻略.pdf",
        "doc_type": "pdf",
        "file_ext": "pdf",
        "file_size": 10485760,
        "file_hash": "9f2c...e81a",
        "knowledge_group_id": "3e6a...c902",
        "knowledge_group_name": "云南旅游",
        "status": "success",
        "stage": "done",
        "progress": 100,
        "chunk_count": 342,
        "image_count": 18,
        "page_count": 56,
        "error_message": null,
        "created_at": "2026-11-30T10:00:00Z",
        "updated_at": "2026-11-30T10:03:20Z",
        "finished_at": "2026-11-30T10:03:20Z"
      }
    ]
  }
}
```

### 3.3 文档详情

`GET /api/v1/documents/{id}`

- 返回 `DocumentDetail`（含 `source_url` 与 `import_task`）。
- 不存在或已逻辑删除 → `404 DOCUMENT_NOT_FOUND`。

### 3.4 导入状态（轮询）

`GET /api/v1/documents/{id}/status`

轻量接口，供前端轮询。

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "8f14e45fceea167a5a36dedd4bea2543",
    "status": "processing",
    "stage": "embedding",
    "progress": 72,
    "task_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "error_message": null,
    "updated_at": "2026-11-30T10:01:45Z"
  }
}
```

状态为 `success` / `failed` 时前端停止轮询；`failed` 时展示 `error_message` 并提供重试入口。

### 3.5 失败重试

`POST /api/v1/documents/{id}/retry`

无请求体。仅 `status=failed` 可重试；重试沿用原始文件与上传时的切块/VLM 参数，新建一条 `type=ingest` 任务并将文档重置为 `pending`。

成功响应 `202 Accepted`：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "8f14e45fceea167a5a36dedd4bea2543",
    "task_id": "b7c8d9e0f1a2b3c4d5e6f708192a3b4c",
    "status": "pending"
  }
}
```

错误：

| code | HTTP | 场景 |
|---|---|---|
| `40411` | 404 | 文档不存在 |
| `40912` | 409 | 文档正在处理中 |
| `40913` | 409 | 文档当前状态不可重试（非 `failed`） |

### 3.6 删除文档

`DELETE /api/v1/documents/{id}`

语义：先逻辑删除 MongoDB 记录（列表/详情立即不可见），再异步按 `doc_id` 清理 Milvus 向量与 MinIO 对象（原文件、抽取图片）。清理失败进入补偿重试，可通过任务接口查看。

成功响应 `202 Accepted`：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "8f14e45fceea167a5a36dedd4bea2543",
    "task_id": "c9d0e1f2a3b4c5d6e7f8091a2b3c4d5e",
    "status": "pending"
  }
}
```

错误：

| code | HTTP | 场景 |
|---|---|---|
| `40411` | 404 | 文档不存在或已删除 |

> 删除不影响知识组计数以外的其它分组数据；文档关联的 chunk 以 `doc_id` 全量删除。

### 3.7 切块预览

`GET /api/v1/documents/{id}/chunks`

用于管理员核对导入结果（切块内容、页码、图片）。

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `type` | string | 否 | — | `text` / `image` |
| `page` | integer | 否 | `1` | ≥1 |
| `page_size` | integer | 否 | `10` | 1~100 |
| `sort` | string | 否 | `chunk_index:asc` | 仅支持 `chunk_index` |

响应项 `ChunkPreview`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `chunk_id` | string | chunk 唯一标识（与 Milvus 标量字段一致） |
| `chunk_index` | integer | 文档内序号，从 0 开始 |
| `type` | string | `text` / `image` |
| `page_no` | integer | 来源页码；图片为所在页 |
| `text_preview` | string | 文本前 200 字符（图片为 VLM 描述摘要） |
| `text_length` | integer | 原始文本长度 |
| `image_url` | string \| null | 图片 chunk 的临时访问地址，文本为 `null` |

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "total": 342,
    "page": 1,
    "page_size": 10,
    "items": [
      {
        "chunk_id": "8f14e45fceea167a5a36dedd4bea2543:0",
        "chunk_index": 0,
        "type": "text",
        "page_no": 1,
        "text_preview": "云南位于中国西南边陲，拥有丰富的自然与人文旅游资源……",
        "text_length": 486,
        "image_url": null
      }
    ]
  }
}
```

错误：`40411` 文档不存在；文档尚未导入成功时返回空列表。

### 3.8 获取原文访问地址

`GET /api/v1/documents/{id}/file`

返回 MinIO 预签名地址，前端新窗口打开或下载：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "url": "http://minio.local/raw-docs/8f14.../云南旅游攻略.pdf?X-Amz-Signature=...",
    "expires_at": "2026-11-30T10:30:00Z",
    "file_name": "云南旅游攻略.pdf",
    "content_type": "application/pdf"
  }
}
```

- 默认有效期 30 分钟；前端不应缓存过期 URL。
- `40411` 文档不存在；对象已清理时返回 `50311`。

### 3.9 任务列表

`GET /api/v1/import-tasks`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `doc_id` | string | 否 | — | 按文档过滤 |
| `type` | string | 否 | — | `ingest` / `cleanup` |
| `status` | string | 否 | — | 任务状态 |
| `page` | integer | 否 | `1` | ≥1 |
| `page_size` | integer | 否 | `10` | 1~100 |
| `sort` | string | 否 | `created_at:desc` | `created_at` |

响应 `items` 为 `ImportTask`。

### 3.10 任务详情

`GET /api/v1/import-tasks/{task_id}`

返回单个 `ImportTask`；不存在 → `404 IMPORT_TASK_NOT_FOUND`。

---

## 4. 前端对接建议

### 4.1 上传与进度

- 使用 `el-upload` 或原生 `input[type=file]`，通过 `axios` 上传，`onUploadProgress` 展示**网络上传进度**；上传成功（202）后改用状态轮询展示**服务端处理进度**，两段进度不要混用。
- 文件类型与大小在前端先校验，避免无效上传；后端仍须校验。
- 上传时可让用户选择知识组（下拉数据来自 `GET /api/v1/knowledge-groups`，见知识组 spec）；默认选中默认组。
- 重复文件（40911）时提示并定位到已存在文档，不重复创建。

### 4.2 状态轮询

- 文档处于 `pending` / `processing` 时轮询 `GET /documents/{id}/status`，间隔 2s，可退避至 5s。
- 状态映射：`pending` → “排队中”；`processing` → 阶段名 + 百分比；`success` → “已完成”；`failed` → “失败” + 原因 + 重试按钮。
- 页面卸载或切换路由时清理定时器；列表页仅对处于中间态的文档逐个轮询，进入详情或离开列表时停止。

### 4.3 删除与清理

- 删除前二次确认；确认后调用删除接口，文档从列表移除。
- 清理任务失败不影响用户操作，可在任务列表查看或由后台补偿；管理端“系统设置/任务”页可展示失败任务。

### 4.4 切块预览与引用

- 导入成功后可展示切块预览，核对页码与图片，作为“引用可落位”的验收手段。
- 图片 chunk 的 `image_url` 为预签名地址，前端若缓存需注意过期。

---

## 5. 错误码

| code | HTTP | 常量 | 场景 |
|---|---|---|---|
| `40411` | 404 | `DOCUMENT_NOT_FOUND` | 文档不存在/已删除 |
| `40412` | 404 | `IMPORT_TASK_NOT_FOUND` | 任务不存在 |
| `40911` | 409 | `DOCUMENT_ALREADY_EXISTS` | 同组内文件重复 |
| `40912` | 409 | `IMPORT_IN_PROGRESS` | 文档处理中，不能重试 |
| `40913` | 409 | `IMPORT_NOT_RETRYABLE` | 文档非失败态，不能重试 |
| `41311` | 413 | `FILE_TOO_LARGE` | 超过大小限制 |
| `41511` | 415 | `UNSUPPORTED_FILE_TYPE` | 扩展名/MIME 不支持 |
| `42200` | 422 | `VALIDATION_ERROR` | 参数校验失败（含切块参数、名称长度） |
| `50311` | 503 | `STORAGE_UNAVAILABLE` | MinIO/MongoDB/Milvus 不可用 |

---

## 6. 与知识组模块的集成

| 集成点 | 约定 |
|---|---|
| 上传归属 | `knowledge_group_id` 可选；未传归入默认组，默认组由知识组模块维护 |
| 下拉数据 | 前端调用 `GET /api/v1/knowledge-groups`（见 `../1_知识组/旅游管理spec.md` 4.2） |
| 组统计 | 文档导入不直接维护 `knowledge_group.faq_num / ku_num`；文档 chunk 与 KU 的计数由对应模块负责。如后续将 chunk 视为 KU，须在导入成功/删除清理时通过知识组服务 `$inc` 维护 `ku_num` |
| 错误码 | 知识组不存在返回知识组模块的 `40401 KNOWLEDGE_GROUP_NOT_FOUND`，前端统一按 `message` 提示 |
