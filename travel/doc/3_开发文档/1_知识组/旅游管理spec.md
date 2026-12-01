# 知识组管理模块 — 开发规格说明书（Spec）

> 模块编号：M8（知识组管理，隶属 M3 会话与文档管理域的扩展）
> 版本：v1.0
> 依据：
> - 需求：`doc/1_PRD/旅游RAG知识库_PRD.md`
> - 技术架构：`doc/2_概要设计总纲/旅游RAG-概要设计总纲.md`
> - 数据对象：`doc/3_开发文档/1_知识组/旅游RAG数据对象设计.md`
> - 原型：`doc/3_开发文档/1_知识组/旅游管理.pen`
> 技术栈：后端 FastAPI + Pydantic v2 + MongoDB；前端 Vue3 + Vite + TypeScript + Element Plus
> 状态：待开发

---

## 1. 范围与目标

### 1.1 目标

实现**知识组（knowledge_group）**的完整管理能力：列表查询、新增、修改、删除、设为默认、详情查看（含组内 FAQ / KU 分页预览）与导出。知识组是知识库内容的逻辑分组单元，也是检索对话时圈定召回边界的过滤维度。

### 1.2 范围内

| 能力 | 说明 |
|---|---|
| 列表 | 按名称、是否默认、创建时间区间筛选，分页展示，含 FAQ/KU 统计 |
| 新增 / 修改 | 名称全局唯一、描述长度校验 |
| 删除 | 单个/批量；默认组不可删、非空组不可删 |
| 设为默认 | 全库唯一默认组，原子切换 |
| 详情 | 基本信息 + 组内 FAQ 列表 + 组内 KU 列表（只读分页） |
| 导出 | 当前筛选条件下导出 CSV |

### 1.3 范围外

- FAQ / KU 的增删改（由各自模块负责，本模块只读展示，计数由其维护）。
- 多租户、复杂 RBAC（首期仅最小管理端鉴权）。
- 知识组层级/树形结构（扁平结构，后续扩展）。

### 1.4 术语

| 术语 | 含义 |
|---|---|
| 知识组 | `knowledge_group`，知识库内容逻辑分组 |
| 默认组 | `is_default = true` 的唯一知识组 |
| FAQ | 组内问答对条目 |
| KU | Knowledge Unit，知识单元（文档切块后的知识条目） |

---

## 2. 需求与用例（对应原型）

原型文件 `旅游管理.pen` 含两个页面：**知识组管理-列表页**、**知识组管理-详情页**。

### 2.1 列表页要素（原型 `page_list`）

- 左侧菜单：首页 / 文档导入 / 知识组管理 / 检索对话 / 会话历史 / 系统设置。
- 面包屑：首页 / 知识组管理。
- 筛选区：知识组名称（输入框，占位「请输入知识组名称」）、是否默认（下拉：全部/是/否）、创建时间（日期区间，占位「开始日期 - 结束日期」）、查询 / 重置。
- 工具栏：新增、修改（单选行可用）、删除（单/多选）、导出。
- 表格列：知识组名称、知识组描述、是否默认（标签）、FAQ 数量、KU 数量、创建时间、操作。
- 行操作：详情、修改、设为默认、删除。
- 分页：共 N 条，10 条/页，页码切换，前往第 X 页。

### 2.2 详情页要素（原型 `page_detail`）

- 面包屑：首页 / 知识组管理 / 知识组详情。
- 页头操作：编辑、设为默认、返回。
- 基本信息卡片：知识组名称、是否默认、FAQ 数量、知识单元数量、创建时间、更新时间、主键 ID、知识组描述。
- Tab：`FAQ 列表 (128)`、`知识单元列表 (342)`。
  - FAQ 表列：序号、问题、答案摘要、来源文档、更新时间、操作（查看）。
  - KU 表列：序号、标题、知识单元简称、归组时间、操作（查看）。

### 2.3 用例

| 编号 | 用例 | 参与者 | 前置 | 主流程 | 异常流 |
|---|---|---|---|---|---|
| UC-01 | 查询知识组列表 | 管理员 | 已登录 | 输入条件→查询→分页展示 | 参数非法→提示 |
| UC-02 | 新增知识组 | 管理员 | — | 点新增→填名称/描述/是否默认→提交→列表刷新 | 名称重复→提示；名称为空/超长→表单校验 |
| UC-03 | 修改知识组 | 管理员 | 选中一行 | 点修改→改名称/描述→提交→刷新 | 名称重复；记录已删除→刷新提示 |
| UC-04 | 删除知识组 | 管理员 | 选中非默认空组 | 点删除→二次确认→删除→刷新 | 默认组/非空组→拒绝并提示 |
| UC-05 | 设为默认 | 管理员 | 选中非默认组 | 点设为默认→确认→原子切换→刷新 | 并发切换→唯一索引兜底重试 |
| UC-06 | 查看详情 | 管理员 | — | 点详情→基本信息+FAQ/KU 分页 | 记录不存在→提示并返回列表 |
| UC-07 | 导出 | 管理员 | 有数据 | 点导出→按当前筛选下载 CSV | 无数据→提示 |

---

## 3. 数据模型

以 `旅游RAG数据对象设计.md` 为准，补充本模块所需的审计字段与查询字段。

### 3.1 集合 `knowledge_groups`

| 字段 | 类型 | 必填 | 默认 | 约束/说明 |
|---|---|---|---|---|
| `_id` | string | 是 | 生成 | 复用业务 `id`（UUID v4 去连字符） |
| `knowledge_group_name` | string | 是 | — | 1~50 字符，全局唯一（忽略首尾空格，默认大小写不敏感） |
| `knowledge_group_desc` | string | 否 | `""` | ≤500 字符，不存 `null` |
| `is_default` | boolean | 是 | `false` | 全库最多一个 `true` |
| `faq_num` | int | 是 | `0` | ≥0，派生统计，只读 |
| `ku_num` | int | 是 | `0` | ≥0，派生统计，只读 |
| `created_at` | datetime | 是 | 服务端 | UTC，ISO8601 输出 |
| `updated_at` | datetime | 是 | 服务端 | 任意更新刷新 |

### 3.2 索引

```javascript
db.knowledge_groups.createIndex({ knowledge_group_name: 1 }, { unique: true });
db.knowledge_groups.createIndex(
  { is_default: 1 },
  { unique: true, partialFilterExpression: { is_default: true } }
);
db.knowledge_groups.createIndex({ created_at: -1 });
```

> 名称唯一索引需配合应用层 `trim` 后的入库值；若需大小写不敏感，使用 collation `{ locale: "zh", strength: 2 }`（实现时二选一并全局统一）。

### 3.3 领域模型（Python）

```python
# app/models/knowledge_group.py
from datetime import datetime
from pydantic import BaseModel, Field

class KnowledgeGroupDoc(BaseModel):
    id: str
    knowledge_group_name: str
    knowledge_group_desc: str = ""
    is_default: bool = False
    faq_num: int = 0
    ku_num: int = 0
    created_at: datetime
    updated_at: datetime
```

---

## 4. API 规格

统一响应结构 `{ code, message, data }`，成功 `code = 0`。所有接口前缀 `/api/v1`，需管理员鉴权（`Authorization: Bearer <token>`）。时间统一 ISO8601（UTC，`2026-11-30T10:00:00Z`）；前端按 `Asia/Shanghai` 展示。

### 4.1 接口总览

| 方法 | 路径 | 说明 | 鉴权 |
|---|---|---|---|
| GET | `/api/v1/knowledge-groups` | 列表（筛选+分页） | 是 |
| GET | `/api/v1/knowledge-groups/{id}` | 详情 | 是 |
| POST | `/api/v1/knowledge-groups` | 新增 | 是 |
| PUT | `/api/v1/knowledge-groups/{id}` | 修改名称/描述 | 是 |
| PUT | `/api/v1/knowledge-groups/{id}/default` | 设为默认 | 是 |
| DELETE | `/api/v1/knowledge-groups/{id}` | 删除单个 | 是 |
| DELETE | `/api/v1/knowledge-groups` | 批量删除（body 传 ids） | 是 |
| GET | `/api/v1/knowledge-groups/export` | 导出 CSV | 是 |
| GET | `/api/v1/knowledge-groups/{id}/faqs` | 组内 FAQ 分页（只读） | 是 |
| GET | `/api/v1/knowledge-groups/{id}/kus` | 组内 KU 分页（只读） | 是 |

### 4.2 列表

`GET /api/v1/knowledge-groups`

Query：

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `name` | string | 否 | — | 模糊匹配名称（`$regex`, 转义特殊字符） |
| `is_default` | bool | 否 | — | 不传=全部 |
| `created_from` | datetime | 否 | — | 闭区间起点 |
| `created_to` | datetime | 否 | — | 闭区间终点 |
| `page` | int | 否 | 1 | ≥1 |
| `page_size` | int | 否 | 10 | 1~100 |
| `sort` | string | 否 | `created_at:desc` | 支持 `created_at`/`knowledge_group_name` |

响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "total": 8,
    "page": 1,
    "page_size": 10,
    "items": [
      {
        "id": "8f14e45fceea167a5a36dedd4bea2543",
        "knowledge_group_name": "云南旅游",
        "knowledge_group_desc": "云南地区景点、路线、住宿与美食知识",
        "is_default": false,
        "faq_num": 128,
        "ku_num": 342,
        "created_at": "2026-11-30T10:00:00Z",
        "updated_at": "2026-11-30T12:30:00Z"
      }
    ]
  }
}
```

排序默认 `created_at` 倒序，与原型列表顺序一致。

### 4.3 详情

`GET /api/v1/knowledge-groups/{id}`

成功返回单条完整对象（字段同列表项）。不存在 → `KNOWLEDGE_GROUP_NOT_FOUND`。

### 4.4 新增

`POST /api/v1/knowledge-groups`

请求：

```json
{
  "knowledge_group_name": "云南旅游",
  "knowledge_group_desc": "云南地区景点、路线、住宿与美食知识",
  "is_default": false
}
```

校验：
- `knowledge_group_name`：trim 后非空、1~50 字符、无控制字符。
- `knowledge_group_desc`：≤500 字符，缺省 `""`。
- `is_default=true` 时走「设为默认」同款原子切换逻辑（见 5.2）。

响应 `201`，`data` 为新对象；`is_default` 由服务端最终值回填。

### 4.5 修改

`PUT /api/v1/knowledge-groups/{id}`

请求仅允许 `knowledge_group_name`、`knowledge_group_desc`：

```json
{
  "knowledge_group_name": "云南旅游（新）",
  "knowledge_group_desc": "更新后的描述"
}
```

- 字段可部分提交；未提交不变。
- 不允许修改 `id / is_default / faq_num / ku_num / created_at`（传了忽略或 422，按实现取「忽略」）。
- 名称变更需重校验唯一性。

### 4.6 设为默认

`PUT /api/v1/knowledge-groups/{id}/default`

无请求体，响应 `data` 为更新后的对象。语义：目标组 `is_default=true`，其原默认组置 `false`，原子完成。

### 4.7 删除

`DELETE /api/v1/knowledge-groups/{id}`（单个）
`DELETE /api/v1/knowledge-groups`（批量，body：`{"ids": ["...", "..."]}`）

规则（按顺序校验）：
1. 记录存在，否则 `KNOWLEDGE_GROUP_NOT_FOUND`。
2. 目标为默认组 → `KNOWLEDGE_GROUP_DEFAULT_PROTECTED`。
3. `faq_num > 0 || ku_num > 0` → `KNOWLEDGE_GROUP_NOT_EMPTY`，`message` 携带数量提示。
4. 通过后物理删除。

批量删除为**部分成功语义**：逐条执行，返回 `{succeeded: [ids], failed: [{id, code, message}]}`；全部成功 `code=0`，存在失败则 `code=0` 但仍返回明细，由前端汇总提示。

### 4.8 导出

`GET /api/v1/knowledge-groups/export?<同列表筛选参数>`（忽略分页，导出全量筛选结果）

响应 `Content-Type: text/csv; charset=utf-8`，文件名 `knowledge_groups_{yyyyMMddHHmmss}.csv`。列：知识组名称、知识组描述、是否默认、FAQ 数量、KU 数量、创建时间、更新时间。UTF-8 BOM 头以兼容 Excel。

### 4.9 组内 FAQ / KU 分页（只读）

`GET /api/v1/knowledge-groups/{id}/faqs?page=1&page_size=10`
`GET /api/v1/knowledge-groups/{id}/kus?page=1&page_size=10`

- 先校验知识组存在。
- 通过 `faq.<?>=knowledge_group_id` / `ku.knowledge_group_id` 查询对应集合（由 FAQ/KU 模块提供的数据集合），本模块不写。
- FAQ item：`{id, question, answer_summary, source_doc_name, updated_at}`；`answer_summary` 服务端截断（≤100 字符）。
- KU item：`{id, title, summary, grouped_at}`。

> 若 FAQ/KU 集合尚未落地，接口返回空列表 + `total=0`，不阻塞本模块。

### 4.10 错误码

| 错误码 | HTTP | 触发场景 |
|---|---|---|
| `KNOWLEDGE_GROUP_NAME_DUPLICATED` | 409 | 名称已存在 |
| `KNOWLEDGE_GROUP_NAME_INVALID` | 422 | 名称为空/超长/非法字符 |
| `KNOWLEDGE_GROUP_NOT_FOUND` | 404 | id 不存在 |
| `KNOWLEDGE_GROUP_DEFAULT_PROTECTED` | 409 | 删除默认组 |
| `KNOWLEDGE_GROUP_NOT_EMPTY` | 409 | 组内仍有 FAQ 或 KU |
| `VALIDATION_ERROR` | 422 | 参数格式错误（Pydantic） |
| `UNAUTHORIZED` | 401 | 未登录/鉴权失败 |

---

## 5. 业务规则与状态机

### 5.1 名称唯一

- 入库前 `strip()`，空串拒绝。
- 唯一性由 `knowledge_group_name` 唯一索引兜底；应用层先查后插仅为友好提示，最终以捕获 `DuplicateKeyError` 转 `KNOWLEDGE_GROUP_NAME_DUPLICATED` 为准（避免并发穿透）。

### 5.2 默认组唯一（原子切换）

切换逻辑在 MongoDB 事务内完成：

```python
async with client.start_session() as s:
    async with s.start_transaction():
        await col.update_many(
            {"is_default": True, "_id": {"$ne": target_id}},
            {"$set": {"is_default": False, "updated_at": now}}, session=s)
        await col.update_one(
            {"_id": target_id},
            {"$set": {"is_default": True, "updated_at": now}}, session=s)
```

- 若部署为单节点 MongoDB（不支持事务），降级为「先全部置 false，再置目标 true」并配合部分唯一索引重试（最多 3 次）。
- 已是默认组再次设默认：幂等成功。

### 5.3 默认组保护

- 默认组禁止删除、禁止停用（首期无启用/停用字段，仅删除保护）。
- 不提供「取消默认」接口；默认权只能通过「将其他组设为默认」转移。

### 5.4 统计字段

- `faq_num` / `ku_num` 只读，由 FAQ/KU 模块在增删迁移时 `$inc` 维护；本模块不写入。
- 提供离线校准任务（MongoDB 聚合计数回写），本期实现为脚本 `scripts/recalc_group_counters.py`，不暴露 API。

### 5.5 审计

- `created_at`、`updated_at` 服务端生成；更新操作必刷 `updated_at`。
- 首期不做操作日志表；如需审计，复用 M6 日志中间件。

### 5.6 删除一致性

知识组本身无外部存储资源；删除仅删 MongoDB 记录。因非空组被规则拦截，不存在「删组后残留内容」问题。

---

## 6. 后端设计

### 6.1 目录落点（在架构约定目录内新增）

```
backend/app/
├── api/v1/knowledge_groups.py        # 路由，参数校验与转发
├── schemas/knowledge_group.py        # Pydantic 请求/响应模型
├── services/knowledge_group_service.py  # 业务编排、事务、规则
├── repositories/knowledge_group_repo.py # MongoDB 访问、索引初始化
├── models/knowledge_group.py         # 领域实体
└── core/exceptions.py                # 追加错误码与异常类
```

依赖方向：`api → service → repository`，禁止跨层。

### 6.2 分层职责

**Router（`api/v1/knowledge_groups.py`）**
- 定义 10 个端点，注入 `KnowledgeGroupService`。
- 入参用 Query/Path/Body 模型校验；不写业务判断。
- 导出接口返回 `StreamingResponse`。

**Service（`knowledge_group_service.py`）**

```python
class KnowledgeGroupService:
    async def list_groups(self, q: ListQuery) -> Page[KnowledgeGroup]: ...
    async def get(self, group_id: str) -> KnowledgeGroup: ...
    async def create(self, req: CreateReq) -> KnowledgeGroup: ...
    async def update(self, group_id: str, req: UpdateReq) -> KnowledgeGroup: ...
    async def set_default(self, group_id: str) -> KnowledgeGroup: ...
    async def delete(self, group_id: str) -> None: ...
    async def batch_delete(self, ids: list[str]) -> BatchDeleteResult: ...
    async def export(self, q: ListQuery) -> Iterator[str]: ...
    async def list_faqs(self, group_id: str, page: PageQuery) -> Page[FaqItem]: ...
    async def list_kus(self, group_id: str, page: PageQuery) -> Page[KuItem]: ...
```

关键实现点：
- `create/update`：`name.strip()` 后校验长度与控制字符；捕获 `DuplicateKeyError`。
- `set_default`：事务或降级重试（见 5.2）。
- `delete`：先 `get` 再按 5.5 规则校验；默认组/非空组抛业务异常。
- 列表查询：构造 filter，`name` 模糊匹配前用 `re.escape` 转义；时间区间用 `$gte/$lte`。

**Repository（`knowledge_group_repo.py`）**
- 封装 `find/insert/update/delete/count/aggregate`。
- `ensure_indexes()` 在应用启动时调用（幂等）。
- `_id` 与 `id` 映射在仓储层完成：出参把 `_id` 映射为 `id`，入参把 `id` 映射为 `_id`。

**Schema（`schemas/knowledge_group.py`）**
- `KnowledgeGroupItem`、`KnowledgeGroupDetail`、`CreateKnowledgeGroupReq`、`UpdateKnowledgeGroupReq`、`ListQuery`、`Page[T]`、`BatchDeleteReq`、`BatchDeleteResult`。
- 字段与数据对象文档严格对齐；`is_default` 出参布尔，前端展示为「是/否」标签。

### 6.3 鉴权

- 复用 M6 `core/security.py` 的 `require_admin` 依赖；首期单管理员 token，从 `.env` 读取。

### 6.4 启动初始化

`app/main.py` 生命周期中调用 `knowledge_group_repo.ensure_indexes()`；失败仅告警不阻断启动（索引可由运维手动创建）。

---

## 7. 前端设计

### 7.1 目录落点

```
frontend/src/
├── api/knowledgeGroup.ts               # 接口封装（axios）
├── types/knowledgeGroup.ts             # 类型定义
├── stores/knowledgeGroup.ts            # Pinia：列表、筛选、详情缓存
├── views/knowledge-group/
│   ├── KnowledgeGroupList.vue          # 列表页
│   └── KnowledgeGroupDetail.vue        # 详情页
└── components/knowledge-group/
    ├── KnowledgeGroupFormDialog.vue    # 新增/修改共用弹窗
    ├── FaqTable.vue                     # 详情页 FAQ Tab
    └── KuTable.vue                      # 详情页 KU Tab
```

路由：`/knowledge-groups`（列表）、`/knowledge-groups/:id`（详情），挂在 M3 管理端布局下，菜单「知识组管理」。

### 7.2 列表页 `KnowledgeGroupList.vue`

- 筛选区（`el-form inline`）：名称 `el-input`、是否默认 `el-select`（全部/是/否）、创建时间 `el-date-picker type="datetimerange"`。
- 工具栏：新增 / 修改（需单选）/ 删除（多选）/ 导出。
- 表格 `el-table`：列同原型；「是否默认」用 `el-tag`（是=success，否=info）；操作列「详情/修改/设为默认/删除」，默认组行禁用「设为默认」与「删除」。
- 分页 `el-pagination`：默认 10 条/页，支持 10/20/50。
- 交互规则：
  - 查询：重置页码为 1。
  - 修改按钮：未选中或选中多行时禁用；删除支持多选批量。
  - 删除 / 设为默认：`ElMessageBox.confirm` 二次确认。
  - 新增/修改成功：关闭弹窗、刷新列表、保留当前筛选与页码（删除最后一页末条时回退一页）。
  - 错误统一由 axios 拦截器 `ElMessage` 提示后端 `message`。

### 7.3 表单弹窗 `KnowledgeGroupFormDialog.vue`

- 字段：知识组名称（必填，1~50，`maxlength` + `show-word-limit`）、知识组描述（`textarea`，≤500，`show-word-limit`）、是否默认（`el-switch`，仅新增可见；修改不展示，默认权走「设为默认」操作）。
- 前端校验与后端一致：trim 后非空、长度。
- 提交按钮 loading 防重复提交；`KNOWLEDGE_GROUP_NAME_DUPLICATED` 时在名称字段下方展示错误并保留输入。

### 7.4 详情页 `KnowledgeGroupDetail.vue`

- 页头：标题 + 操作（编辑 / 设为默认 / 返回）。默认组时禁用编辑中的默认相关与设为默认按钮。
- 基本信息 `el-descriptions`：名称、是否默认标签、FAQ 数量、KU 数量、创建时间、更新时间、主键 ID、描述。
- `el-tabs`：FAQ 列表（标题带数量）、知识单元列表（标题带数量）；各 Tab 独立 `el-pagination`。
- 编辑复用 `KnowledgeGroupFormDialog`；保存后刷新详情。
- 返回：`router.back()`，无历史时回列表。

### 7.5 Store 与 API

- `useKnowledgeGroupStore`：`query`、`list`、`total`、`loading`、`detail`、`fetchList()`、`create()`、`update()`、`remove()`、`batchRemove()`、`setDefault()`、`fetchDetail()`。
- API 封装逐一对应第 4 节接口；导出用 `responseType: 'blob'` 并触发浏览器下载。
- 类型定义与后端 schema 对齐，集中在 `types/knowledgeGroup.ts`。

---

## 8. 非功能要求

| 类别 | 要求 |
|---|---|
| 性能 | 列表接口 P95 ≤ 200ms（1 万组内）；详情 ≤ 150ms |
| 一致性 | 默认组切换原子；名称唯一以索引兜底 |
| 并发 | 并发设默认：部分唯一索引 + 重试；并发同名创建：唯一索引拒绝 |
| 安全 | 接口鉴权；入参长度/字符校验；正则查询前转义，防 ReDoS/注入 |
| 可维护 | 所有阈值（分页上限、名称/描述长度）进 `Settings`，禁止硬编码 |
| 可用性 | 索引缺失时告警并可运行（名称唯一依赖应用层校验降级） |
| 国际化 | 文案中文；时间统一 UTC 存储、前端本地化展示 |

---

## 9. 测试与验收

### 9.1 后端单元/集成测试（`backend/tests/`）

| 用例 | 断言 |
|---|---|
| 创建正常 | 201，返回 id，`faq_num=ku_num=0`，`is_default=false` |
| 名称重复 | 409 `KNOWLEDGE_GROUP_NAME_DUPLICATED` |
| 名称空白/超长 | 422 `KNOWLEDGE_GROUP_NAME_INVALID` |
| 列表筛选 | 名称模糊、默认筛选、时间区间、分页总数正确 |
| 修改名称冲突 | 409 |
| 设为默认 | 原默认变 false，目标 true，全库唯一 |
| 重复设默认 | 幂等成功 |
| 删除默认组 | 409 `KNOWLEDGE_GROUP_DEFAULT_PROTECTED` |
| 删除非空组 | 409 `KNOWLEDGE_GROUP_NOT_EMPTY` |
| 删除空组 | 204/成功，记录消失 |
| 批量删除部分失败 | 返回成功与失败明细 |
| 导出 | CSV 表头、行数、BOM 正确 |
| 组内 FAQ/KU 分页 | 只返回本组数据，分页正确 |

### 9.2 前端验收（对照原型）

- 列表页字段、筛选、工具栏、操作列、分页与 `旅游管理.pen` 一致。
- 新增/修改弹窗校验与错误提示正确。
- 删除、设默认二次确认；默认组行按钮禁用态正确。
- 详情页基本信息与 FAQ/KU 双 Tab 展示、分页独立。
- 导出下载 CSV，Excel 打开无乱码。

### 9.3 完成定义（DoD）

- 接口与前端对接通过，Postman/接口测试全绿。
- 索引在目标环境创建成功。
- 关键用例覆盖率 ≥ 80%。
- 文档（本 spec + 接口示例）与实现一致。

---

## 10. 与其它模块的集成

| 模块 | 集成点 | 约定 |
|---|---|---|
| 文档导入（M1） | 上传文档时选择 `knowledge_group_id`，未选归入默认组 | 本模块提供默认组查询能力 |
| FAQ / KU 模块 | 增删迁移时 `$inc` 维护 `faq_num/ku_num`；提供按组查询 | 计数只读，本模块不写 |
| 检索对话（M2） | 检索可传 `knowledge_group_id` 圈定召回范围 | 本模块仅维护分组，不参与检索 |
| 会话与文档管理（M3） | 管理端菜单/布局复用 | 路由挂载于 M3 布局 |

---

## 11. 实施任务拆解

| # | 任务 | 产出 | 依赖 |
|---|---|---|---|
| 1 | 建集合与索引、领域模型、schema | `models/`、`schemas/` | — |
| 2 | 仓储层 CRUD 与索引初始化 | `repositories/knowledge_group_repo.py` | 1 |
| 3 | 服务层业务规则（唯一/默认/删除/批量/导出） | `services/knowledge_group_service.py` | 2 |
| 4 | 路由与鉴权接入 | `api/v1/knowledge_groups.py` | 3 |
| 5 | 组内 FAQ/KU 只读分页接口 | service 扩展 | 3 |
| 6 | 前端 api/types/store | `api/`、`types/`、`stores/` | 4 |
| 7 | 列表页 + 表单弹窗 | 视图与组件 | 6 |
| 8 | 详情页 + 双 Tab | 视图与组件 | 6 |
| 9 | 导出与错误提示联调 | — | 4、7 |
| 10 | 单测、联调、验收 | tests | 全部 |

---

## 12. 附录：接口示例

**设为默认响应**

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "8f14e45fceea167a5a36dedd4bea2543",
    "knowledge_group_name": "云南旅游",
    "knowledge_group_desc": "云南地区景点、路线、住宿与美食知识",
    "is_default": true,
    "faq_num": 128,
    "ku_num": 342,
    "created_at": "2026-11-30T10:00:00Z",
    "updated_at": "2026-11-30T12:40:00Z"
  }
}
```

**删除非空组错误响应**

```json
{
  "code": 40901,
  "message": "知识组内仍有 128 条 FAQ 与 342 个知识单元，无法删除",
  "data": null
}
```

> `code` 业务码映射：名称重复 `40901`、名称非法 `42201`、未找到 `40401`、默认组保护 `40902`、组非空 `40903`；`message` 字段同时保留 4.10 节的字符串错误码，便于日志检索。统一维护于 `core/exceptions.py`。
