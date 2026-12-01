# 评估与优化（EvaluationAndOptimization）

本目录放"离线、可复现"的 RAG 评估资产：测试集、评估脚本、结果文件与报告。
评估脚本的设计对齐参考仓库 `gitee.com/windyzj/shopkeeper_brain`（分支 `260914`）的 `eval/eval.py`：
**固定测试集 → 逐题跑 RAG → ragas 五项指标 → 落 CSV**，一条命令跑完，产物可直接对比。

```
EvaluationAndOptimization/
├── qa_v1.csv                 # v1 测试集：20 题，5 类各 4 题（question/ground_truth/category/source_doc）
├── eval.py                   # 评估主程序（step_1 ~ step_6）
├── report.py                 # 结果 CSV → 离线 HTML 报告
├── requirements-eval.txt     # 额外依赖（ragas==0.4.4 等）
├── results/                  # 运行后生成
│   ├── result_v1_YYYYmmdd_HHMMSS.csv        # 四要素 + 五指标
│   ├── result_v1_YYYYmmdd_HHMMSS.summary.json
│   ├── result_v1_latest.csv                 # 始终指向最近一次
│   ├── history.csv                          # 每次运行的指标均值，用于看趋势
│   └── report_result_v1_latest.html         # 离线报告
└── README.md
```

---

## 一、跑评估（三条命令）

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

# 2) 全量 20 条（约 10~15 分钟，逐题要跑完整 RAG + 5 个指标）
.\.venv\Scripts\python.exe ..\EvaluationAndOptimization\eval.py

# 3) 生成离线 HTML 报告（读 results/result_v1_latest.csv）
.\.venv\Scripts\python.exe ..\EvaluationAndOptimization\report.py
```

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

结果文件名会自动带上 `--tag` 和时间戳，`result_<tag>_latest.csv` 始终是最新一次。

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

**CSV**（`results/result_v1_*.csv`）每行一题：

- `contexts` 是 JSON 数组，保持精排顺序；
- 指标为空时写 `NaN`，多半是该题的 LLM 判定失败或没有上下文；
- `fallback=1` 说明这题走了兜底（没检索到/低置信），`need_clarify=1` 说明被"认不出景点"的守卫拦了。

**HTML 报告**：`python report.py` 生成单文件页面（内联样式、离线可看），含指标卡、分类对比、逐题明细与上下文。

**页面查看**（需要起服务）：`http://127.0.0.1:8000/front/eval-local.html`
对应接口：`GET /api/v1/eval-local/runs`、`GET /api/v1/eval-local/runs/{文件名}`。

---

## 五、判读与调优建议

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

## 六、常见问题

| 现象 | 原因 / 处理 |
|---|---|
| `缺少 OPENAI_API_KEY / OPENAI_API_BASE` | 必须在 `travel/project` 下执行，或确认 `.env` 在项目根 |
| `ragas` 导入报错 | 版本不对，锁 `0.4.4`：`pip install ragas==0.4.4` |
| 指标大面积 NaN | 多半是上下文为空（检索失败）或 LLM 返回非 JSON；把 `--workers` 降到 1 重试 |
| 429 / 超时 | 云端限流，`--workers 1 --timeout 300` |
| 结果里 `need_clarify=1` | 问题里没识别出景点，被守卫短路了；检查问题是否带了地名 |
| `trainRAG_chunks` 行数为 0 | Milvus 重启后集合元数据在但数据丢了（本机 2026-12-01 遇到过）。先确认容器 healthy，再跑 `python ..\EvaluationAndOptimization\tools\reimport_corpus.py` 重新导入 20 份语料 |
| 报告页空白 | 先跑过 `eval.py` 生成 `result_*.csv`，再刷新页面 |

---

## 七、和参考仓库（shopkeeper_brain/260914）的对照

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

## 八、版本记录

- **v1（本次）**：20 题，覆盖景点/交通/美食/住宿/线路 5 类，按现有 20 份语料编写标准答案。
  指标作为基线，后续调 prompt / 检索参数 / 切块后同样跑这 20 题做对比。
