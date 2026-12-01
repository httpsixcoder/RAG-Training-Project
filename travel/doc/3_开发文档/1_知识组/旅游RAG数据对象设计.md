# 数据对象：knowledge_group（知识组）

> 版本：v0.1
> 所属模块：知识组管理
> 存储介质：MongoDB 集合 `knowledge_groups`
> 关联文档：`doc/2_概要设计总纲/PRD.md`、`doc/2_概要设计总纲/旅游RAG-概要设计总纲.md`

---

## 1. 对象概述

`knowledge_group` 表示一个**知识组**，是知识库内容的逻辑分组单元。一个知识组下可包含若干 FAQ 与若干知识单元（KU，Knowledge Unit），用于按主题/业务线组织知识，并在检索问答时按知识组范围圈定召回边界。

| 项目 | 说明 |
|---|---|
| 对象名称 | `knowledge_group` |
| 中文名称 | 知识组 |
| 存储位置 | MongoDB 集合 `knowledge_groups` |
| 主键 | `id`（字符串，全局唯一） |
| 生命周期 | 创建 → 编辑 → 停用/删除；默认知识组不可删除 |
| 主要使用方 | 知识组管理服务、文档导入服务、检索对话服务 |

---

## 2. 核心字段

| 字段名 | 中文名 | 类型 | 必填 | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|---|
| `id` | 主键 ID | string | 是 | 系统生成 | 全局唯一，创建后不可修改 | 知识组唯一标识，建议 UUID v4 或雪花 ID |
| `knowledge_group_name` | 知识组名称 | string | 是 | — | 长度 1~50，全局唯一，去除首尾空格 | 知识组展示名称 |
| `knowledge_group_desc` | 知识组描述 | string | 否 | `""` | 长度 ≤ 500 | 知识组用途、覆盖范围的说明 |
| `is_default` | 是否默认 | boolean | 是 | `false` | 全库最多一条为 `true` | 是否为默认知识组；新建内容未指定分组时归入默认组 |
| `faq_num` | FAQ 数量 | integer | 是 | `0` | ≥ 0 | 该组下 FAQ 条数的冗余统计值 |
| `ku_num` | 知识单元数量 | integer | 是 | `0` | ≥ 0 | 该组下知识单元（KU）的冗余统计值 |

---

## 3. 字段详细说明

### 3.1 id

- 类型：`string`
- 生成规则：服务端生成，UUID v4（去连字符）或雪花 ID，二选一且全局统一。
- 不可变性：创建后不允许修改。
- 用途：作为 FAQ、KU、导入任务等对象上的 `knowledge_group_id` 外键引用。

### 3.2 knowledge_group_name

- 类型：`string`
- 长度：1~50 个字符（按 Unicode 字符计）。
- 唯一性：全局唯一，比较时忽略首尾空格；是否大小写敏感由配置决定，默认不敏感。
- 校验：非空、非纯空白；禁止包含控制字符。
- 冲突处理：重复时返回业务异常 `KNOWLEDGE_GROUP_NAME_DUPLICATED`。

### 3.3 knowledge_group_desc

- 类型：`string`
- 长度：≤ 500 个字符。
- 可为空；为空时保存为 `""`，不保存为 `null`，便于前端统一渲染。
- 仅作展示与检索辅助，不参与向量化。

### 3.4 is_default

- 类型：`boolean`
- 默认值：`false`。
- 约束：全库**有且最多一个**知识组的 `is_default = true`；设置为默认时需在同一事务内将原默认组置为 `false`。
- 用途：
  - 上传文档/创建 FAQ 未指定 `knowledge_group_id` 时，自动归入默认组；
  - 前端知识组下拉默认选中项；
  - 默认组不允许删除、不允许停用。

### 3.5 faq_num

- 类型：`integer`
- 默认值：`0`，最小值 `0`。
- 性质：**派生统计字段（冗余）**，非用户直接输入。
- 维护方式：FAQ 新增/删除/迁移时，由知识组服务在同一业务操作内对目标组、源组分别 `+1 / -1`；建议使用 MongoDB `$inc` 原子更新。
- 一致性：提供离线校准任务，按 `knowledge_group_id` 聚合 FAQ 集合校正计数。

### 3.6 ku_num

- 类型：`integer`
- 默认值：`0`，最小值 `0`。
- 性质：**派生统计字段（冗余）**，非用户直接输入。
- 维护方式：知识单元（KU）新增/删除/迁移时，由知识组服务对目标组、源组分别 `+1 / -1`；使用 `$inc` 原子更新。
- 一致性：提供离线校准任务，按 `knowledge_group_id` 聚合 KU 集合校正计数。

---

## 4. 数据示例（JSON）

```json
{
  "id": "8f14e45fceea167a5a36dedd4bea2543",
  "knowledge_group_name": "云南旅游",
  "knowledge_group_desc": "云南地区景点、路线、住宿与美食知识",
  "is_default": false,
  "faq_num": 128,
  "ku_num": 342
}
```

默认知识组示例：

```json
{
  "id": "00000000000000000000000000000001",
  "knowledge_group_name": "默认知识组",
  "knowledge_group_desc": "未指定分组的内容默认归入此组",
  "is_default": true,
  "faq_num": 56,
  "ku_num": 210
}
```

---

## 5. 存储设计（MongoDB）

### 5.1 集合：knowledge_groups

```javascript
{
  _id: "8f14e45fceea167a5a36dedd4bea2543", // 与 id 一致，_id 直接复用业务主键
  knowledge_group_name: "云南旅游",          // string, required, unique
  knowledge_group_desc: "云南地区景点、路线、住宿与美食知识", // string, default ""
  is_default: false,                        // boolean, required, default false
  faq_num: NumberInt(128),                  // int, required, default 0, min 0
  ku_num: NumberInt(342),                   // int, required, default 0, min 0
  created_at: ISODate("2026-11-30T10:00:00Z"), // 审计字段
  updated_at: ISODate("2026-11-30T10:00:00Z")  // 审计字段
}
```

> `id` 在应用层对外暴露，存储时以 `_id` 承载；查询转换在仓储层完成。

### 5.2 索引

| 索引 | 字段 | 类型 | 说明 |
|---|---|---|---|
| 主键 | `_id` | 唯一 | 默认主键 |
| 名称唯一 | `knowledge_group_name` | 唯一 | 保证知识组名称全局唯一 |
| 默认组 | `is_default` | 普通 / 部分索引 | 对 `is_default = true` 建部分唯一索引，保证最多一个默认组 |
| 排序 | `created_at` | 普通 | 列表按创建时间排序 |

部分唯一索引示例：

```javascript
db.knowledge_groups.createIndex(
  { is_default: 1 },
  { unique: true, partialFilterExpression: { is_default: true } }
)
```

---

## 6. 业务规则与约束

1. **名称唯一**：`knowledge_group_name` 全局唯一，创建、重命名时校验。
2. **默认组唯一**：全库最多一个 `is_default = true`；切换默认组需原子完成"旧组置 false + 新组置 true"。
3. **默认组保护**：默认知识组不允许删除；如需删除，须先将其他组设为默认。
4. **删除前置校验**：删除知识组前，若 `faq_num > 0` 或 `ku_num > 0`，须先迁移或删除组内内容，否则拒绝删除并返回 `KNOWLEDGE_GROUP_NOT_EMPTY`。
5. **统计字段只读**：`faq_num`、`ku_num` 不接受客户端直接写入，仅由服务端计数维护。
6. **删除策略**：采用物理删除；删除前校验通过后删除记录（内容已清空）。
7. **审计**：`created_at`、`updated_at` 由服务端写入，任何更新操作刷新 `updated_at`。

---

## 7. 关联关系

| 关联对象 | 关系 | 外键 | 说明 |
|---|---|---|---|
| `faq` | 1 : N | `faq.knowledge_group_id` → `knowledge_group.id` | 组内 FAQ 条目 |
| `ku`（知识单元） | 1 : N | `ku.knowledge_group_id` → `knowledge_group.id` | 组内知识单元 |
| `import_task`（可选） | 1 : N | `import_task.knowledge_group_id` | 文档导入时指定归入的知识组 |

关系约束：

- 删除知识组前须处理其下所有 FAQ 与 KU（迁移或删除）。
- 检索时可通过 `knowledge_group_id` 过滤检索范围；未指定时使用默认组或全量（由检索配置决定）。

---

## 8. 接口示意（REST）

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/knowledge-groups` | 创建知识组 |
| `GET` | `/api/knowledge-groups` | 知识组列表（含 `faq_num`、`ku_num`） |
| `GET` | `/api/knowledge-groups/{id}` | 知识组详情 |
| `PUT` | `/api/knowledge-groups/{id}` | 更新名称/描述 |
| `PUT` | `/api/knowledge-groups/{id}/default` | 设为默认知识组 |
| `DELETE` | `/api/knowledge-groups/{id}` | 删除知识组（默认组/非空组拒绝） |

创建请求示例：

```json
{
  "knowledge_group_name": "云南旅游",
  "knowledge_group_desc": "云南地区景点、路线、住宿与美食知识",
  "is_default": false
}
```

创建响应示例（统一响应结构 `{ code, message, data }`）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "8f14e45fceea167a5a36dedd4bea2543",
    "knowledge_group_name": "云南旅游",
    "knowledge_group_desc": "云南地区景点、路线、住宿与美食知识",
    "is_default": false,
    "faq_num": 0,
    "ku_num": 0
  }
}
```

---

## 9. 错误码

| 错误码 | 触发场景 |
|---|---|
| `KNOWLEDGE_GROUP_NAME_DUPLICATED` | 知识组名称已存在 |
| `KNOWLEDGE_GROUP_NOT_FOUND` | 按 id 未找到知识组 |
| `KNOWLEDGE_GROUP_NOT_EMPTY` | 组内仍有 FAQ 或 KU，拒绝删除 |
| `KNOWLEDGE_GROUP_DEFAULT_PROTECTED` | 尝试删除默认知识组 |
| `KNOWLEDGE_GROUP_NAME_INVALID` | 名称为空、超长或含非法字符 |
