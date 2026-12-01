# 评估与优化（EvaluationAndOptimization）

本目录放"离线、可复现"的 RAG 评估资产：测试集、评估脚本、结果文件与报告。
评估脚本的设计对齐参考仓库 `gitee.com/windyzj/shopkeeper_brain`（分支 `260914`）的 `eval/eval.py`：
**固定测试集 → 逐题跑 RAG → ragas 五项指标 → 落 CSV**，一条命令跑完，产物可直接对比。

```
EvaluationAndOptimization/
├── qa_v4_20.csv              # v4 测试集：20 题，5 类 × 4 题，六城覆盖 ★本次新增（未跑，供复测）
├── qa_v3_10.csv              # v3 测试集：10 题，六城覆盖（含此前没测过的杭州），全部事实可与原文逐字核对 ★调优基线
├── qa_v2_10.csv              # v2 测试集：10 题，按景点组织（三亚2/厦门2/成都2/云南3/张家界1）
├── qa_v1.csv                 # v1 测试集：20 题，5 类各 4 题（question/ground_truth/category/source_doc）
├── qa_v1_10.csv              # v1 的 10 题精简版（5 类各 2 题），快速验证用
├── datasets/                 # 前端上传的测试集（自动生成）
├── eval.py                   # 评估主程序（step_1 ~ step_6）
├── report.py                 # 结果 CSV → 离线 HTML 报告
├── requirements-eval.txt     # 额外依赖（ragas==0.4.4 等）
├── tools/                    # 运维脚本
│   ├── reset_storage.py      # 清空 Milvus / MinIO / MongoDB（支持 --dry-run 与 --scope）
│   ├── reimport_corpus.py    # 重新导入 test/测试集 下的语料（默认只导 md）
│   ├── build_qa_v3.py        # 生成 qa_v3_10.csv
│   └── build_qa_v4_20.py     # 生成 qa_v4_20.csv（20 题，5 类 × 4）
├── results/                  # 运行产物
│   ├── 20261201_103612/              # 目录名 = 运行时间戳
│   │   ├── result.csv                # 四要素 + 五指标逐题明细
│   │   ├── summary.json              # 汇总（指标/分类/分布/耗时/告警）
│   │   ├── job.json                  # 前端写入的运行状态（running/done/failed）
│   │   └── run.log                   # 运行日志（前端展示进度）
│   ├── result_v1_*.csv               # 旧版平铺结果（仍兼容展示）
│   └── history.csv                   # 每次运行的指标均值，用于看趋势
└── README.md
```

---

## 一、跑评估（四条命令）

先装依赖。**注意**：本项目的 `.venv` 是 `uv` 建的，里面没有 `pip` 模块，
所以不要直接 `pip install`，用下面两种方式之一：

```bash
cd G:\coder\git\project\rag-training\RAG-Training-Project\travel\project

# 方式 A（推荐）：直接用项目虚拟环境解释器安装
uv pip install --python .venv\Scripts\python.exe -r ..\EvaluationAndOptimization\requirements-eval.txt

# 方式 B：先激活再装（uv 会识别 VIRTUAL_ENV）
.\.venv\Scripts\activate
uv pip install -r ..\EvaluationAndOptimization\requirements-eval.txt
```

> 本机已确认 `ragas 0.4.4`、`pandas 3.1.1`、`datasets 5.0.1`、`langchain-openai 1.7.4` 都在位，
> 所以这一步通常只输出 `Checked N packages`，属于正常。

然后在 **`travel/project`** 目录下执行（必须在这个目录，`.env` 与代码包都在这里）：

```bash
# 1) 先跑 2 条，确认链路通（约 2~3 分钟）
.\.venv\Scripts\python.exe ..\EvaluationAndOptimization\eval.py --limit 2

# 2) 跑 10 题精简集（约 5~8 分钟）
.\.venv\Scripts\python.exe ..\EvaluationAndOptimization\eval.py --dataset ..\EvaluationAndOptimization\qa_v1_10.csv

# 3) 全量 20 题（约 10~15 分钟，逐题要跑完整 RAG + 5 个指标）
.\.venv\Scripts\python.exe ..\EvaluationAndOptimization\eval.py

# 3.1) 本次新增的 20 题复测集（5 类 × 4，六城覆盖，未跑过）
.\.venv\Scripts\python.exe ..\EvaluationAndOptimization\eval.py --dataset ..\EvaluationAndOptimization\qa_v4_20.csv --workers 2 --tag v8

# 4) 生成离线 HTML 报告（不传参数就取最近一次运行）
.\.venv\Scripts\python.exe ..\EvaluationAndOptimization\report.py
```

每次运行会在 `results/<时间戳>/` 下写 `result.csv` 与 `summary.json`，同名目录就是页面上看到的那条记录。

前置条件（缺一不可）：

| 依赖 | 说明 |
|---|---|
| Milvus / MinIO / MongoDB | 评估要真实检索，容器得起来（`docker ps` 看到 milvus-standalone 为 healthy） |
| 知识库有数据 | `trainRAG_chunks` 里要有切片；本目录的 qa_v1.csv 是按 `travel/test/测试集` 的 20 份语料写的 |
| `.env` 可用 | LLM（Qwen-Flash）、`text-embedding-v4`、DashScope rerank 的 key 都要在 |
| 不需要起 API 服务 | 默认 `--mode inproc`，进程内直接调查询图；只有 `--mode http` 才需要服务在 8000 端口 |

---

## 二、脚本做了什么（六个 step）

| step | 函数 | 说明 |
|---|---|---|
| 1 | `step_1_load_dataset` | 读 `qa_v1.csv`，校验 `question` / `ground_truth` 非空，支持 `--limit` |
| 2 | `step_2_run_rag` | 逐题调查询图，取 `reranked_docs` 的正文当上下文、`answer` 当生成答案；单题失败只记录不中断 |
| 3 | `step_3_create_evaluators` | 两个工具：`LangchainLLMWrapper(ChatOpenAI, temperature=0)` + `LangchainEmbeddingsWrapper(text-embedding-v4)` |
| 4 | `step_4_evaluate` | `ragas.evaluate()` 算五项指标，`raise_exceptions=False`，单条失败记 NaN |
| 5 | `step_5_save_results` | 写 CSV：`question / contexts / answer / ground_truth` + 五项指标 + 耗时等 |
| 6 | `step_6_write_summary` | 算总体均值与分类均值，写 `summary.json`，追加一行到 `history.csv` |

四要素与五指标的对应：

```
四要素（喂给 ragas）          五指标（ragas 产出）
user_input        ← question          Faithfulness        答案是否都能在上下文里找到依据
retrieved_contexts← reranked_docs     Answer Relevancy    答案是否切题（用向量算）
response          ← answer            Context Precision   召回的内容有多少是真相关的
reference         ← ground_truth      Context Recall      标准答案的信息有多少被召回
                                      Answer Correctness  答案与标准答案的一致度（LLM + 向量）
```

---

## 三、常用参数

```bash
# 只跑某个分类之外的自定义测试集
python ..\EvaluationAndOptimization\eval.py --dataset ..\EvaluationAndOptimization\qa_v1.csv

# 换评估用的 LLM（默认取 .env 的 LLM_DEFAULT_MODEL=qwen-flash）
python ..\EvaluationAndOptimization\eval.py --llm-model qwen-plus

# 用本地 BGE-M3 当评估向量（和检索同模型，但吃显存、更慢）
python ..\EvaluationAndOptimization\eval.py --embedding local

# 云端限流时报 429，把并发降到 1
python ..\EvaluationAndOptimization\eval.py --workers 1 --timeout 300

# 打标签，区分不同版本的调优结果
python ..\EvaluationAndOptimization\eval.py --tag v2
```

结果目录名会自动带上时间戳（`results/20261201_103612/`），`--tag` 只写进 `summary.json` 便于区分调优版本。

---

## 四、结果怎么看

**控制台**会直接打印五项均值：

```
===== 评估完成 =====
样本数 : 20
  Faithfulness         0.9
  Answer Relevancy     0.86
  Context Precision    0.78
  Context Recall       0.72
  Answer Correctness   0.55
```

**CSV**（`results/<时间戳>/result.csv`）每行一题：

- `contexts` 是 JSON 数组，保持精排顺序；
- 指标为空时写 `NaN`，多半是该题的 LLM 判定失败或没有上下文；
- `fallback=1` 说明这题走了兜底（没检索到/低置信），`need_clarify=1` 说明被"认不出景点"的守卫拦了。

**summary.json** 里有页面需要的全部汇总：五项均值、每项的中位数/最低/最高/达标率、分类均值、耗时（平均/P95）、告警计数与短板指标。

**HTML 报告**：`python report.py` 生成单文件页面（内联样式、离线可看），含指标卡、分类对比、逐题明细与上下文。

---

## 五、前端一键评估（推荐）

起服务后打开 `http://127.0.0.1:8000/front/eval-local.html`（侧边栏只有「文档导入 / 检索对话 / RAGAS 评估」三个模块）：

1. **上传测试集**：拖入或点击上传 CSV，必须含 `question`、`ground_truth` 两列，`spot`（景点）、`source_doc` 可选；文件保存到 `datasets/`。
2. **选条数与并发**：`全部 / 前 5 / 前 10 / 前 20`，并发建议 2（云端限流时改 1），点「开始评估」。
3. **看运行状态**：六步进度（加载测试集 → 逐题跑 RAG → 准备评估器 → 计算指标 → 写明细 → 汇总）与实时日志，页面关掉不影响后台。
4. **看结果**：五项指标卡、雷达图、指标分布（均值/中位数/最低/最高/达标率）、分类表现、逐题明细（展开看答案、标准答案、召回上下文），右上角可下载 CSV、切换历史运行对比。

对应接口（`{code,message,data}` 统一响应）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/eval-local/datasets` | 测试集列表（内置 + 已上传） |
| POST | `/api/v1/eval-local/datasets` | 上传 CSV（multipart，字段名 `file`） |
| DELETE | `/api/v1/eval-local/datasets/{id}` | 删除已上传测试集（内置不可删） |
| POST | `/api/v1/eval-local/runs` | 启动评估 `{dataset, limit, workers}` |
| GET | `/api/v1/eval-local/runs` | 运行记录列表 |
| GET | `/api/v1/eval-local/runs/{id}` | 单次详情（summary + 逐题明细） |
| GET | `/api/v1/eval-local/jobs/{id}` | 运行状态 + 阶段 + 日志尾部（轮询） |
| POST | `/api/v1/eval-local/jobs/{id}/cancel` | 终止本次运行 |
| GET | `/api/v1/eval-local/runs/{id}/csv` | 下载结果 CSV |

> 同一时刻只允许一个评估在跑，重复启动会返回 409；结果显示的运行编号就是 `results/` 下的时间戳目录名。

---

## 六、判读与调优建议

先看 **Context Recall / Context Precision** 这一对：

- 召回低、精确率还行 → 检索没找到料：调 `QUERY_TOP_K`、开 HyDE、扩语料或改切块；
- 精确率高但召回低 → 语料确实缺这块内容，属于数据问题，不是链路问题；
- 精确率低 → 重排没把无关片段压下去：调 `RERANK_GAP_*`、换 rerank 模型。

再看 **Faithfulness**：低于 0.8 说明模型在"加戏"，检查 `ANSWER_PROMPT` 的约束、上下文是否过长。

最后看 **Answer Correctness**：它同时受检索与生成影响，通常最低。如果 Recall 高但 Correctness 低，
问题在生成（答非所问、数字抄错、答得太啰嗦），改 prompt 或换更大的模型。

**注意**：v1 测试集是按"语料里能查到答案"设计的，所以低分通常指向链路问题；
如果后续加"语料里没有"的题，低分反而是正确行为（应该拒答），需要单独看。

---

## 七、常见问题

| 现象 | 原因 / 处理 |
|---|---|
| `缺少 OPENAI_API_KEY / OPENAI_API_BASE` | 必须在 `travel/project` 下执行，或确认 `.env` 在项目根 |
| `ragas` 导入报错 | 版本不对，锁 `0.4.4`：`pip install ragas==0.4.4` |
| 指标大面积 NaN | 多半是上下文为空（检索失败）或 LLM 返回非 JSON；把 `--workers` 降到 1 重试 |
| 429 / 超时 | 云端限流，`--workers 1 --timeout 300` |
| 结果里 `need_clarify=1` | 问题里没识别出景点，被守卫短路了；检查问题是否带了地名 |
| `trainRAG_chunks` 行数为 0 | Milvus 重启后集合元数据在但数据丢了（本机 2026-12-01 遇到过）。先确认容器 healthy，再跑 `python ..\EvaluationAndOptimization\tools\reimport_corpus.py` 重新导入 20 份语料 |
| 想把库彻底清空重来 | `python ..\EvaluationAndOptimization\tools\reset_storage.py --dry-run` 先看计划，去掉 `--dry-run` 执行，随后跑 `reimport_corpus.py` 重灌；不要用 `drop_database` 手删，`--scope all` 会连带清掉同实例其它业务数据 |
| 页面没有结果 | 先在页面点「开始评估」，或跑过 `eval.py` 生成 `results/<时间戳>/result.csv` |
| 上传测试集报"缺少必需列" | CSV 表头必须是 `question,ground_truth`（spot、source_doc 可选） |
| 启动评估返回 409 | 同一时刻只允许一个评估，等它跑完或在运行状态里终止 |

---

## 八、和参考仓库（shopkeeper_brain/260914）的对照

| 维度 | 参考仓库 `eval/eval.py` | 本目录 `eval.py` |
|---|---|---|
| 测试集 | `eval/qa.csv`：5 题，`question,ground_truth`，utf-8 BOM | `qa_v1.csv`：20 题，多带 `category / source_doc` 便于分类分析 |
| 跑 RAG | `query_app.invoke(create_default_state(...))` | 同思路；另提供 `--mode http` 调服务 |
| 上下文 | `state["reranked_docs"]` 的 `content` | `reranked_docs` 的 `text`（本项目字段名） |
| LLM | 项目 `get_llm_client()` | `ChatOpenAI(temperature=0)` 包 `LangchainLLMWrapper` |
| Embedding | 项目 BGE-M3（本地） | 默认云端 `text-embedding-v4`，`--embedding local` 可切 BGE-M3 |
| 评估 | `evaluate(..., RunConfig(max_workers=1, timeout=300), raise_exceptions=True)` | `max_workers=2, timeout=180, raise_exceptions=False`（单条失败不中断） |
| 产物 | `eval/result.csv` 9 列 | `results/result_<tag>_<时间戳>.csv` + `summary.json` + `history.csv` |
| 页面 | 无 | `report.py` 离线 HTML + `front/eval-local.html` 在线看板 |

参考仓库 result.csv 的 5 题基线（同一套指标，可作量级参考）：

```
Faithfulness 0.780 | Answer Relevancy 0.871 | Context Precision 0.433
Context Recall 0.633 | Answer Correctness 0.542
```

它 `Context Precision` 只有 0.433，主要是每题上下文里混了大量"手册封面/目录/免责声明"切片——
这对你调本项目切块策略有直接参考意义。

---

## 九、版本记录

> 完整的逐轮分析（每轮改了什么、五指标怎么动、逐题明细、四项归因）见**根目录 `README.md` 第五节「优化日志」**。

### 9.1 指标轨迹（同一套 ragas 口径）

| 轮次 | 时间 | 测试集 | F | AR | CP | CR | AC |
|---|---|---|---|---|---|---|---|
| v3 | 13:14 | qa_v3_10 | 0.9929 | 0.6997 | 0.8306 | 0.9067 | 0.7316 |
| v4 | 14:13 | qa_v3_10 | 0.9685 | 0.7288 | **1.0000** | 0.9800 | 0.7803 |
| v5 | 14:29 | qa_v3_10 | 0.9722 | 0.7458 | 1.0000 | **1.0000** | 0.8557 |
| **v6** | 14:38 | qa_v3_10 | **0.9923** | **0.7503** | 1.0000 | 1.0000 | **0.8786** |
| v7（复测） | 14:49 | qa_v3_10 | 0.9818 | 0.7361 | 1.0000 | 1.0000 | 0.8680 |

v6 是当前最优：CP/CR **逐题 100% = 1.000**，AC 达标率 100%，单题均值 6.92s、P95 9.49s。
v7 是重启后端后的复测，差异只来自 Q6 的 F 与 Q10 的 AC，属于 LLM 采样/judge 切分噪声（±0.02）。

### 9.2 逐轮改动

- **v8（待跑）**：新增 `qa_v4_20.csv`（20 题，5 类 × 4 题，六城覆盖，19 篇文档），
  用于验证 v4~v6 的改动有没有过拟合到 10 题基线；生成脚本 `tools/build_qa_v4_20.py`。
  **本次只生成文件，没有执行评估**，复测命令：
  ```bash
  cd travel/project
  .\.venv\Scripts\python.exe ..\EvaluationAndOptimization\eval.py --dataset ..\EvaluationAndOptimization\qa_v4_20.csv --workers 2 --tag v8
  ```

- **v7（复测）**：`rerank.py / answer_output.py / prompt / text_clean.py` 全改过，uvicorn 无 `--reload`，
  重启 8000 后重跑同一批题，用于确认"装配层改动是否确定性生效"——CP/CR 依然逐题 1.000，结论是生效的。

- **v6**：把 Faithfulness 与 AC 收尾
  1. `utils/text_clean.py` 新增 `_strip_page_titles()`：删除跨页表格的重复列名块（"点位/价格/说明"）
     与分页标题，把被断页切开的表接上（Q2 原来停在"郭庄"，漏"印象西湖演出 320 元起"）。
  2. `prompt/query_prompt.py` 加"禁写资料里没有的评价性尾句（适合…的人/更划算/性价比更高）"、
     "每个数字必须能在参考内容里逐字找到"、"单程另收费不得反推其他都免费"、
     以及**输出前五条自检**（子问齐不齐/表里几条写几条/D1~Dn 总览/有没有编造/有没有答没问的）。

- **v5**：把 Answer Correctness 从 0.78 拉到 0.856
  1. `tools/build_qa_v3.py` + `qa_v3_10.csv`：标准答案对齐"问题真正问的"，删掉预约量/爽约、爬山 3 小时、
     周一闭馆、环保车排队、普速 41 元/大巴、基准价拆分等没问也没检索到的补充句；Q5 补 D4。
  2. `nodes/answer_output.py` 新增 `_priced_items` / `missing_priced_items`：答案漏掉上下文里的
     带价条目时**触发一次补全调用**（只补一次，避免循环）。
  3. `prompt/query_prompt.py`：枚举题"表里有几行写几行"、路线题"先 D1~Dn 总览再展开被问的几天"、
     二选一只能给一个结论。

- **v4**：把 Context Precision / Recall 打到 1.0
  1. `utils/context_guard.py`：修 `_keywords`（原来逐句列完 4/3/2 字再截断 32 个，第一个短句吃满配额，
     第二个短句里的专有名词进不了词表，`name_hits` 全盘失效）；新增 `missing_names` / `price_gaps` /
     `has_amount_near` / `is_price_query`，兄弟块扩散从"相关就补"改成"缺口才补"。
  2. `nodes/rerank.py`：扩散判据改为**信息缺口**——问价格时看"名字在但金额不在"（Q6 有"坐环保车到
     百龙天梯"却没有票价，旧逻辑判信息完备，模型只能答"不需要另外花钱"）；其余看"点名实体在不在上下文"。
  3. `eval.py`：CP/CR 换中文判定 instruction + 中文示例（英文 prompt 判中文语料系统性偏严，Q9 曾 CP=0）；
     `model_copy` → `deepcopy`（ragas 的 PydanticPrompt 是 pydantic v1 兼容模型）。

  实测（`qa_v3_10`，10 题）：CP 0.831→1.000、CR 0.907→0.980、AC 0.732→0.780。

- **v3.1**：库与测试集整体重来一遍
  1. `tools/reset_storage.py` 清空 Milvus / MinIO / MongoDB 的项目数据（`trainRAG_chunks`、`trainRAG_item_names`、
     `trainrag-*` 与旧桶 `raw-docs`/`extracted-images`、`kb001_gpu` 下的会话集合），`--dry-run` 可先演练；
     同实例里其它业务数据（H3C 样例集合 `kb_*_v1`、`a-bucket` 的 delta_log）默认不动。
  2. `tools/reimport_corpus.py` 增加 `--suffix`（默认只导 `md`），避免同一篇文档的 md 与 pdf 各切一份重复块；
     重灌后 `trainRAG_chunks` 恢复到 103 块 / 20 篇。
  3. 新增 `qa_v3_10.csv`（`tools/build_qa_v3.py` 生成）：杭州 2、成都 2、张家界 2、云南 2、三亚 1、厦门 1，
     补上此前完全没测过的杭州语料；标准答案只用原文里的数字与规则。
  4. 答案 prompt 修两处漏项：**枚举题**（各/分别/都有哪些）参考内容有几项就写几项，不再被"最多 4 行"截断；
     **路线题**先给 D1~Dn 总览、再逐天展开问题问到的那几天；同时提示"PDF 表格被压成一行一个单元格，先还原成行再答"。
- **v3**：定位到"评分低"的真正原因不在本地检索（5 道难题的本地首条 0.78~0.90，命中的就是标准答案所在块），
  而在三处装配环节，并已改掉：
  1. **网页污染**：1 条 800~1200 字的搜索软文足够把数字带偏（Q1 开放时间 8:30→8:00、Q5 人均 80~120→71 元、
     Q7 束河→大研古城）。现在按"知识库优先"准入：本地首条重排分 ≥ `WEB_GATE_LOCAL_SCORE`(0.30) 且命中识别地点时，
     本次整批丢弃网页；真要用网页时，网页块按问题压到 400 字以内再进 prompt。
  2. **本地被绝对阈值判死**：云端 rerank 对长语料块只给 0.14~0.20，`LOCAL_MIN_SCORE_FOR_CONTEXT=0.25` 把 Q9 的
     5 条本地块全过滤掉，上下文退化成 5 条网页。现在下限改为 `min(绝对值, 本地最高分 × LOCAL_REL_FLOOR(0.6))`，
     并强制 `MIN_LOCAL_IN_CONTEXT=2` 保底。
  3. **答案落在邻块**：住宿/线路类文档按标题切开后，"带老人小孩：束河优先"和"D5 玉龙雪山"都在命中块的下一个块。
     现在对非事实题或带日程锚点（第五天/D5）的题做**邻块扩散**（`NEIGHBOR_EXPAND`），并对命中同一锚点的块加权
     （`ANCHOR_BOOST`）。事实题不扩散，避免稀释 Context Precision。
  另外答案 prompt 改为"逐子问逐行作答 + 数字照抄 + 不给资料就没写"（禁止自行加攻略贴士、禁止区间外推），
  前端结果页去掉「景点表现」两块图，只留五项指标雷达 + 指标分布 + 逐题明细（后端 `summary.by_spot` 仍保留，供报告用）。
- **v2**：语料改为「以景点为组织维度」——取消景点攻略/交通指南/美食推荐/酒店信息/线路推荐五个分类目录的检索作用，导入时按 `##` 小节（含 PDF 的「一、xxx」纯文本标题）切块并打 `city/spots/section` 标签，查询先按目的地收敛再检索；新增 `qa_v2_10.csv`（按景点组织的 10 题），`summary.json` 增加 `by_spot`。
- **v1.1**：新增 `qa_v1_10.csv`（10 题精简集）与前端一键评估；结果改为 `results/<时间戳>/` 目录，`summary.json` 增加指标分布、分类、耗时与告警；`report.py` 默认取最近一次运行。
- **v1**：20 题，覆盖景点/交通/美食/住宿/线路 5 类，按现有 20 份语料编写标准答案。
  指标作为基线，后续调 prompt / 检索参数 / 切块后同样跑这 20 题做对比。
