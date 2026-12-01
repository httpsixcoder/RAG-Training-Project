# -*- coding: utf-8 -*-
"""旅游 RAG 的 RAGAS 评估脚本（v1）。

流程（对齐参考仓库 shopkeeper_brain/260914 的 eval/eval.py，但适配本项目）：

    step_1_load_dataset   读取 qa_v1.csv，校验 question / ground_truth
    step_2_run_rag        逐题调用查询图，拿到「上下文 + 生成答案」
    step_3_create_evaluators  准备两个工具：LLM 客户端、Embedding 客户端
    step_4_evaluate       ragas.evaluate() 计算五项指标
    step_5_save_results   四要素 + 五指标写入 CSV
    step_6_write_summary  汇总均值 / 分类均值，写 JSON 并追加历史

产物目录（每次运行一个，目录名即时间戳）：
    results/<YYYYmmdd_HHMMSS>/
        result.csv      四要素 + 五指标逐题明细
        summary.json    汇总（前端与报告直接读）

用法：
    cd travel/project
    .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\eval.py --limit 2
    .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\eval.py
    .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\eval.py --dataset ..\\EvaluationAndOptimization\\qa_v1_10.csv

依赖：项目原有依赖 + ragas（见 requirements-eval.txt）。
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import logging
import math
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

EVAL_DIR = Path(__file__).resolve().parent
PROJECT_DIR = EVAL_DIR.parent / "project"   # travel/project
RESULT_DIR = EVAL_DIR / "results"
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

LOGGER = logging.getLogger("rag_eval")

# 五项指标 → CSV 列名（列名带空格，和参考仓库保持一致，方便横向对比）
METRIC_COLUMNS = {
    "faithfulness": "Faithfulness",
    "answer_relevancy": "Answer Relevancy",
    "context_precision": "Context Precision",
    "context_recall": "Context Recall",
    "answer_correctness": "Answer Correctness",
}
CORE_COLUMNS = ["question", "contexts", "answer", "ground_truth", *METRIC_COLUMNS.values()]
EXTRA_COLUMNS = ["spot", "category", "source_doc", "latency_ms", "fallback", "need_clarify"]
ALL_COLUMNS = CORE_COLUMNS + EXTRA_COLUMNS


# --------------------------------------------------------------------------
# step_1：加载评估测试集
# --------------------------------------------------------------------------
def step_1_load_dataset(csv_path: Path, limit: int | None = None) -> list[dict[str, str]]:
    """读取 CSV 并校验必需列，保留原始顺序；spot / category / source_doc 可选。"""
    if not csv_path.exists():
        raise FileNotFoundError(f"测试集不存在：{csv_path}")
    if limit is not None and limit < 1:
        raise ValueError("--limit 必须大于 0")

    samples: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        missing = {"question", "ground_truth"} - set(fields)
        if missing:
            raise ValueError(f"测试集缺少必需列：{sorted(missing)}，当前列：{fields}")
        for row in reader:
            question = (row.get("question") or "").strip()
            ground_truth = (row.get("ground_truth") or "").strip()
            if not question or not ground_truth:
                LOGGER.warning("跳过第 %s 行：问题或标准答案为空", reader.line_num)
                continue
            samples.append({
                "question": question,
                "ground_truth": ground_truth,
                "spot": (row.get("spot") or "").strip(),
                "category": (row.get("category") or "").strip(),
                "source_doc": (row.get("source_doc") or "").strip(),
            })
            if limit and len(samples) >= limit:
                break
    if not samples:
        raise ValueError("测试集没有可用样本")
    LOGGER.info("step_1 已加载 %s 条测试样本（%s）", len(samples), csv_path.name)
    return samples


# --------------------------------------------------------------------------
# step_2：跑 RAG，产出「上下文 + 答案」
# --------------------------------------------------------------------------
def _build_inproc_runner(enable_web: bool = False) -> Callable[[str], dict[str, Any]]:
    """进程内直接调用查询图：不需要起服务，和线上同一套节点。

    enable_web 默认关闭：联网结果是外部实时搜索，同一题两次可能一次返回软文、
    一次返回空，指标会跟着抖（实测 Q8 一轮混进 1200 字软文、下一轮 web_available=0）。
    评估要的是"知识库召得准不准"，所以默认只测本地语料，需要测联网时加 --enable-web。
    """
    from processor.query_process.main_graph import create_query_grapy
    from processor.query_process.state import create_default_state

    graph = create_query_grapy()
    options = {"enable_mcp": bool(enable_web)}

    def run(question: str) -> dict[str, Any]:
        state = create_default_state(original_query=question, is_stream=False, options=options)
        started = time.time()
        final = dict(graph.invoke(state))
        contexts = [
            str(doc.get("text") or doc.get("content") or "").strip()
            for doc in final.get("reranked_docs") or []
            if str(doc.get("text") or doc.get("content") or "").strip()
        ]
        return {
            "answer": str(final.get("answer") or "").strip(),
            "contexts": contexts,
            "latency_ms": int((time.time() - started) * 1000),
            "fallback": bool(final.get("fallback")),
            "need_clarify": bool(final.get("need_clarify")),
            "spots": final.get("spots") or [],
        }

    return run


def _build_http_runner(base_url: str, timeout: float = 300.0) -> Callable[[str], dict[str, Any]]:
    """调用已启动的服务 /api/v1/chat。

    注意：HTTP 只返回引用片段（snippet），上下文长度不如进程内完整，
    Context Recall/Precision 会略偏低；要对齐线上效果请优先用默认的 inproc 模式。
    """
    import requests

    endpoint = base_url.rstrip("/") + "/api/v1/chat"

    def run(question: str) -> dict[str, Any]:
        started = time.time()
        resp = requests.post(endpoint, json={"question": question}, timeout=timeout)
        resp.raise_for_status()
        payload = (resp.json() or {}).get("data") or {}
        citations = payload.get("citations") or []
        return {
            "answer": str(payload.get("answer") or "").strip(),
            "contexts": [
                str(c.get("snippet") or c.get("text") or "").strip()
                for c in citations
                if str(c.get("snippet") or c.get("text") or "").strip()
            ],
            "latency_ms": int((time.time() - started) * 1000),
            "fallback": bool(payload.get("fallback")),
            "need_clarify": bool(payload.get("need_clarify")),
            "spots": payload.get("spots") or [],
        }

    return run


def step_2_run_rag(samples: list[dict[str, str]],
                   runner: Callable[[str], dict[str, Any]]) -> list[dict[str, Any]]:
    """逐题执行 RAG，单题失败只记录不中断整批。"""
    records: list[dict[str, Any]] = []
    for index, sample in enumerate(samples, 1):
        LOGGER.info("step_2 生成回答 %s/%s：%s", index, len(samples), sample["question"][:40])
        started = time.time()
        try:
            out = runner(sample["question"])
            status, error = "ok", ""
        except Exception as exc:  # noqa: BLE001 - 单题失败不影响整批
            LOGGER.error("第 %s 题执行失败：%s", index, exc)
            out = {"answer": "", "contexts": [], "fallback": False,
                   "need_clarify": False, "spots": []}
            status, error = "failed", f"{type(exc).__name__}: {exc}"
        record = {
            **sample,
            "answer": out["answer"],
            "contexts": out["contexts"],
            "latency_ms": int(out.get("latency_ms") or (time.time() - started) * 1000),
            "fallback": out.get("fallback", False),
            "need_clarify": out.get("need_clarify", False),
            "status": status,
            "error": error,
        }
        if not record["answer"]:
            LOGGER.warning("第 %s 题没有答案（fallback=%s need_clarify=%s）",
                           index, record["fallback"], record["need_clarify"])
        if not record["contexts"]:
            LOGGER.warning("第 %s 题没有可用上下文，Context 指标会失真", index)
        records.append(record)
    failed = sum(1 for r in records if r["status"] != "ok")
    LOGGER.info("step_2 完成：成功 %s / 失败 %s", len(records) - failed, failed)
    return records


# --------------------------------------------------------------------------
# step_3：两个工具 —— Embedding 与 LLM
# --------------------------------------------------------------------------
def step_3_create_evaluators(embedding_backend: str = "cloud",
                             llm_model: str | None = None) -> tuple[Any, Any]:
    """构建 ragas 需要的 LLM 与 Embedding 包装器。

    embedding_backend:
      cloud = DashScope text-embedding-v4（默认，不占显存、速度快）
      local = 项目本地 BGE-M3（与检索同模型，但 6G 显存下更慢，且会占卡）
    """
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper

    api_key = os.getenv("OPENAI_API_KEY") or ""
    base_url = os.getenv("OPENAI_API_BASE") or ""
    if not api_key or not base_url:
        raise RuntimeError("缺少 OPENAI_API_KEY / OPENAI_API_BASE，无法初始化评估 LLM")

    # 评估必须稳定复现，温度固定 0
    llm = ChatOpenAI(
        model=llm_model or os.getenv("LLM_DEFAULT_MODEL", "qwen-flash"),
        api_key=api_key,
        openai_api_base=base_url,
        temperature=0,
    )
    LOGGER.info("step_3 LLM：%s @ %s", llm.model_name, base_url)

    if embedding_backend == "local":
        from langchain_core.embeddings import Embeddings

        from utils.client.ai_clients import AIClients

        model = AIClients.get_bge_m3_client()

        class BgeM3Embeddings(Embeddings):
            """把项目 BGE-M3 的 dense 向量适配成 ragas 需要的接口。"""

            def embed_documents(self, texts: list[str]) -> list[list[float]]:
                if not texts:
                    return []
                return [list(map(float, v)) for v in model.encode_documents(texts)["dense"]]

            def embed_query(self, text: str) -> list[float]:
                return list(map(float, model.encode_queries([text])["dense"][0]))

        embeddings = BgeM3Embeddings()
        LOGGER.info("step_3 Embedding：本地 BGE-M3")
    else:
        dash_key = os.getenv("DASHSCOPE_API_KEY") or api_key
        dash_base = os.getenv("DASHSCOPE_BASE_URL") or base_url
        embeddings = OpenAIEmbeddings(
            model=os.getenv("EMBEDDING_MODEL", "text-embedding-v4"),
            api_key=dash_key,
            openai_api_base=dash_base,
            check_embedding_ctx_length=False,   # DashScope 不接受 token 数组入参
            chunk_size=10,
        )
        LOGGER.info("step_3 Embedding：%s @ %s", embeddings.model, dash_base)

    return LangchainLLMWrapper(llm), LangchainEmbeddingsWrapper(embeddings)


# --------------------------------------------------------------------------
# step_4：执行 ragas.evaluate()
# --------------------------------------------------------------------------
def _localized_context_metrics() -> tuple[Any, Any]:
    """返回中文判定口径的 ContextPrecision / ContextRecall。

    为什么要换：ragas 0.4.4 自带的 CP/CR prompt 是英文 instruction + 英文示例，
    拿 qwen 判中文语料时会系统性偏严——同一批完全正确的上下文，实测 CP 在
    0.333 与 0.000 之间跳（换成 qwen-plus 反而更低），而 CR 是 1.0。
    这不是检索的问题，是判定口径的问题。这里把 instruction 与示例都换成中文，
    并明确"部分信息也算有用/能找到依据就算命中"，判定才与人工一致。
    """
    from ragas.metrics import ContextPrecision, ContextRecall
    from ragas.metrics._context_precision import (
        ContextPrecisionPrompt,
        QAC as PrecisionInput,
        Verification,
    )
    from ragas.metrics._context_recall import (
        ContextRecallClassification,
        ContextRecallClassificationPrompt,
        ContextRecallClassifications,
        QCA as RecallInput,
    )

    precision = ContextPrecision()
    prompt = copy.deepcopy(precision.context_precision_prompt)
    prompt.instruction = (
        "给定【问题】【参考答案】和一段【上下文】，判断这段上下文对得出参考答案是否有帮助。"
        "只要上下文提供了参考答案里的一部分事实（价格、时间、地点、规则、天数等）就算有帮助，"
        "verdict 记 1；上下文与问题、答案完全无关时才记 0。"
        "注意：答案往往由多段上下文拼成，一段覆盖其中一部分也算有用。"
        "只输出 JSON：{\"reason\": \"判断理由\", \"verdict\": 1 或 0}"
    )
    prompt.examples = [
        (
            PrecisionInput(
                question="鼓浪屿船票多少钱？岛上收费景点各多少？",
                context="鼓浪屿轮渡往返船票 35 元，实名购票。日光岩 50 元、菽庄花园 30 元。",
                answer="船票往返 35 元；日光岩 50 元、菽庄花园 30 元。",
            ),
            Verification(reason="上下文给出了往返船票 35 元与两个景点门票，直接支撑参考答案。", verdict=1),
        ),
        (
            PrecisionInput(
                question="鼓浪屿船票多少钱？岛上收费景点各多少？",
                context="鼓浪屿全岛步行，建议留半天到一天，早上第一班船上岛人最少。",
                answer="船票往返 35 元；日光岩 50 元、菽庄花园 30 元。",
            ),
            Verification(reason="上下文只讲游览节奏，没有任何票价信息，对答案没有帮助。", verdict=0),
        ),
    ]
    precision.context_precision_prompt = prompt

    recall = ContextRecall()
    recall_prompt = copy.deepcopy(recall.context_recall_prompt)
    recall_prompt.instruction = (
        "给定【上下文】和【参考答案】，把参考答案拆成若干条陈述，逐条判断能否在上下文中找到依据。"
        "上下文里有同一事实（同义表述、同一数字）就记 attributed=1，找不到才记 0。"
        "只输出 JSON：{\"classifications\": [{\"statement\": \"\", \"reason\": \"\", \"attributed\": 1}]}"
    )
    recall_prompt.examples = [
        (
            RecallInput(
                question="鼓浪屿船票多少钱？岛上收费景点各多少？",
                context="鼓浪屿轮渡往返船票 35 元。日光岩 50 元、菽庄花园 30 元、皓月园 15 元。",
                answer="船票往返 35 元。日光岩 50 元、菽庄花园 30 元、皓月园 15 元。联票约 90 元更划算。",
            ),
            ContextRecallClassifications(classifications=[
                ContextRecallClassification(statement="船票往返 35 元。",
                                            reason="上下文原句有 35 元往返船票。", attributed=1),
                ContextRecallClassification(statement="日光岩 50 元、菽庄花园 30 元、皓月园 15 元。",
                                            reason="三个价格都在上下文里。", attributed=1),
                ContextRecallClassification(statement="联票约 90 元更划算。",
                                            reason="上下文没有提到联票价格。", attributed=0),
            ]),
        ),
    ]
    recall.context_recall_prompt = recall_prompt
    return precision, recall


def step_4_evaluate(records: list[dict[str, Any]], llm: Any, embeddings: Any,
                    workers: int = 2, timeout: int = 180,
                    judge_lang: str = "zh") -> list[dict[str, float]]:
    """按 ragas 新版字段构造数据集并计算五项指标。"""
    from ragas import EvaluationDataset, evaluate
    from ragas.metrics import (
        AnswerCorrectness, AnswerRelevancy, ContextPrecision, ContextRecall, Faithfulness,
    )
    from ragas.run_config import RunConfig

    dataset = EvaluationDataset.from_list([
        {
            "user_input": row["question"],
            "retrieved_contexts": row["contexts"] or ["（无检索上下文）"],
            "response": row["answer"] or "（无回答）",
            "reference": row["ground_truth"],
        }
        for row in records
    ])
    if judge_lang == "zh":
        precision, recall = _localized_context_metrics()
    else:
        precision, recall = ContextPrecision(), ContextRecall()
    metrics = [Faithfulness(), AnswerRelevancy(), precision, recall, AnswerCorrectness()]
    LOGGER.info("step_4 开始评估 %s 条样本，并发 %s", len(records), workers)
    result = evaluate(
        dataset=dataset,
        metrics=metrics,
        llm=llm,
        embeddings=embeddings,
        run_config=RunConfig(timeout=timeout, max_retries=2, max_workers=workers),
        raise_exceptions=False,      # 单条失败返回 NaN，不中断整批
        show_progress=True,
    )

    # 新版 ragas 用 result.scores；旧版用 to_pandas()，这里兼容两种
    scores: list[dict[str, Any]] = getattr(result, "scores", None) or []
    if not scores:
        scores = result.to_pandas().to_dict("records")

    normalized: list[dict[str, float]] = []
    for item in scores:
        row: dict[str, float] = {}
        for key in METRIC_COLUMNS:
            value = item.get(key)
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = float("nan")
            row[key] = value
        normalized.append(row)
    LOGGER.info("step_4 完成，得到 %s 条评分", len(normalized))
    return normalized


# --------------------------------------------------------------------------
# step_5：四要素 + 五指标落 CSV
# --------------------------------------------------------------------------
def step_5_save_results(records: list[dict[str, Any]], scores: list[dict[str, float]],
                        output: Path) -> Path:
    """按固定列写 CSV：上下文存 JSON 数组，非有限分数写 NaN。"""
    if len(records) != len(scores):
        raise ValueError(f"评分条数（{len(scores)}）与样本条数（{len(records)}）不一致")

    rows = []
    for record, score in zip(records, scores):
        row: dict[str, Any] = {
            "question": record["question"],
            "contexts": json.dumps(record["contexts"], ensure_ascii=False),
            "answer": record["answer"],
            "ground_truth": record["ground_truth"],
        }
        for key, column in METRIC_COLUMNS.items():
            value = score.get(key, float("nan"))
            if not math.isfinite(value):
                LOGGER.warning("「%s」的 %s 无有效分数，写 NaN", record["question"][:20], column)
                value = float("nan")
            row[column] = round(value, 4) if math.isfinite(value) else float("nan")
        row.update({
            "spot": record.get("spot", ""),
            "category": record.get("category", ""),
            "source_doc": record.get("source_doc", ""),
            "latency_ms": record.get("latency_ms", 0),
            "fallback": int(bool(record.get("fallback"))),
            "need_clarify": int(bool(record.get("need_clarify"))),
        })
        rows.append(row)

    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=ALL_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(output)
    LOGGER.info("step_5 结果已写入 %s", output)
    return output


# --------------------------------------------------------------------------
# step_6：汇总均值 / 分类均值，追加历史
# --------------------------------------------------------------------------
def _mean(values: list[float]) -> float | None:
    usable = [v for v in values if isinstance(v, (int, float)) and math.isfinite(v)]
    return round(sum(usable) / len(usable), 4) if usable else None


def _percentile(values: list[float], ratio: float) -> float | None:
    usable = sorted(v for v in values if isinstance(v, (int, float)) and math.isfinite(v))
    if not usable:
        return None
    pos = (len(usable) - 1) * ratio
    low, high = math.floor(pos), math.ceil(pos)
    if low == high:
        return usable[low]
    return usable[low] + (usable[high] - usable[low]) * (pos - low)


def _metric_stats(values: list[float]) -> dict[str, Any] | None:
    """单个指标的分布信息，给前端"详细参数"表用；全部 NaN 时返回 None。"""
    usable = sorted(v for v in values if isinstance(v, (int, float)) and math.isfinite(v))
    if not usable:
        return None
    count = len(usable)
    middle = count // 2
    median = usable[middle] if count % 2 else (usable[middle - 1] + usable[middle]) / 2
    return {
        "mean": round(sum(usable) / count, 4),
        "median": round(median, 4),
        "min": round(usable[0], 4),
        "max": round(usable[-1], 4),
        # 0.7 是经验达标线：低于它通常意味着该题需要人工看一眼
        "pass_rate": round(sum(1 for v in usable if v >= 0.7) / count, 4),
        "valid": count,
    }


def step_6_write_summary(rows: list[dict[str, Any]], output_csv: Path,
                         elapsed_s: float, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """按总体与 category 汇总五项指标，写 summary.json 并追加一行到 history.csv。"""
    meta = dict(meta or {})
    metric_values = {col: [r[col] for r in rows] for col in METRIC_COLUMNS.values()}
    metrics = {col: _mean(values) for col, values in metric_values.items()}

    latencies = [float(r.get("latency_ms") or 0) / 1000 for r in rows]
    ranked = [(name, value) for name, value in metrics.items() if value is not None]
    weakest = min(ranked, key=lambda kv: kv[1]) if ranked else None
    strongest = max(ranked, key=lambda kv: kv[1]) if ranked else None

    summary: dict[str, Any] = {
        "run_id": output_csv.parent.name,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dataset": meta.get("dataset") or "",
        "mode": meta.get("mode") or "inproc",
        "tag": meta.get("tag") or "",
        "result_file": output_csv.name,
        "samples": len(rows),
        "elapsed_s": round(elapsed_s, 1),
        "metrics": metrics,
        "metric_stats": {col: _metric_stats(values) for col, values in metric_values.items()},
        "by_spot": {},
        # 兼容旧前端字段名，内容与 by_spot 相同
        "by_category": {},
        "latency": {
            "avg_s": round(sum(latencies) / len(latencies), 2) if latencies else 0,
            "p95_s": round(_percentile(latencies, 0.95) or 0, 2),
            "total_s": round(sum(latencies), 1),
        },
        "warnings": {
            "empty_answer": sum(1 for r in rows if not str(r.get("answer") or "").strip()),
            "fallback": sum(1 for r in rows if r.get("fallback")),
            "need_clarify": sum(1 for r in rows if r.get("need_clarify")),
            "nan_metrics": sum(
                1 for r in rows
                if any(not math.isfinite(float(r.get(col, float("nan"))))
                       for col in METRIC_COLUMNS.values())
            ),
        },
        "weakest": {"metric": weakest[0], "value": weakest[1]} if weakest else None,
        "strongest": {"metric": strongest[0], "value": strongest[1]} if strongest else None,
    }

    # 以景点（spot）为组织维度；旧测试集只带 category 时自动降级
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = row.get("spot") or row.get("category") or "未标注"
        groups.setdefault(key, []).append(row)
    for name, items in groups.items():
        summary["by_spot"][name] = {
            "samples": len(items),
            "metrics": {col: _mean([r[col] for r in items]) for col in METRIC_COLUMNS.values()},
        }
    summary["by_category"] = summary["by_spot"]

    json_path = output_csv.with_name("summary.json")
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    history_path = RESULT_DIR / "history.csv"
    is_new = not history_path.exists()
    with history_path.open("a", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        if is_new:
            writer.writerow(["time", "run_id", "dataset", "samples",
                             *METRIC_COLUMNS.values(), "elapsed_s"])
        writer.writerow([
            summary["generated_at"], summary["run_id"], summary["dataset"], summary["samples"],
            *[summary["metrics"][c] if summary["metrics"][c] is not None else "" for c in METRIC_COLUMNS.values()],
            summary["elapsed_s"],
        ])
    LOGGER.info("step_6 汇总已写入 %s", json_path)
    return summary


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def _load_env() -> None:
    """显式加载项目 .env，避免从别的目录执行时读不到密钥。"""
    from dotenv import load_dotenv

    env_file = PROJECT_DIR / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)
            # 评估进程单独跑时也要保证子模块能取到同一个 .env


def main() -> None:
    parser = argparse.ArgumentParser(description="RAGAS 评估旅游 RAG（v1）")
    parser.add_argument("--dataset", default=str(EVAL_DIR / "qa_v1.csv"), help="测试集 CSV 路径")
    parser.add_argument("--limit", type=int, default=None, help="只评估前 N 条，先小样本试点")
    parser.add_argument("--mode", choices=["inproc", "http"], default="inproc",
                        help="inproc=进程内调用查询图（默认）；http=调已启动的服务")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="http 模式的服务地址")
    parser.add_argument("--embedding", choices=["cloud", "local"], default="cloud",
                        help="cloud=text-embedding-v4；local=本地 BGE-M3")
    parser.add_argument("--llm-model", default=None, help="评估用 LLM，默认取 LLM_DEFAULT_MODEL")
    parser.add_argument("--workers", type=int, default=2, help="ragas 并发数，云端限流就调成 1")
    parser.add_argument("--timeout", type=int, default=180, help="单个指标调用超时（秒）")
    parser.add_argument("--tag", default="v1", help="结果标签，写进 summary 便于区分调优版本")
    parser.add_argument("--out-dir", default="", help="结果目录；默认 results/<时间戳>/")
    parser.add_argument("--enable-web", action="store_true",
                        help="评估时启用 MCP 联网（默认关闭：联网结果随机，会让指标不可复现）")
    parser.add_argument("--judge-lang", choices=["zh", "en"], default="zh",
                        help="CP/CR 判定指令语言（zh 默认，中文语料更准；en 用于和旧结果对比）")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _load_env()
    RESULT_DIR.mkdir(parents=True, exist_ok=True)

    started = time.time()
    dataset_path = Path(args.dataset)
    samples = step_1_load_dataset(dataset_path, args.limit)

    runner = (_build_http_runner(args.base_url) if args.mode == "http"
              else _build_inproc_runner(args.enable_web))
    records = step_2_run_rag(samples, runner)

    llm, embeddings = step_3_create_evaluators(args.embedding, args.llm_model)
    scores = step_4_evaluate(records, llm, embeddings, args.workers, args.timeout,
                             args.judge_lang)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.out_dir:
        run_dir = Path(args.out_dir).resolve()
    else:
        run_dir = RESULT_DIR / stamp
        if run_dir.exists() and any(run_dir.iterdir()):
            # 同一秒内重复启动：加毫秒后缀，避免两次结果互相覆盖
            run_dir = RESULT_DIR / f"{stamp}_{int(time.time() * 1000) % 1000:03d}"
    run_dir.mkdir(parents=True, exist_ok=True)
    output = run_dir / "result.csv"
    step_5_save_results(records, scores, output)

    with output.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        for col in METRIC_COLUMNS.values():
            try:
                row[col] = float(row[col])
            except (KeyError, TypeError, ValueError):
                row[col] = float("nan")
        # CSV 里 0/1 是字符串，"0" 也是真值，这里显式转成布尔，避免汇总统计失真
        row["fallback"] = str(row.get("fallback", "")).strip() in {"1", "True", "true"}
        row["need_clarify"] = str(row.get("need_clarify", "")).strip() in {"1", "True", "true"}

    summary = step_6_write_summary(rows, output, time.time() - started, meta={
        "dataset": dataset_path.name,
        "mode": args.mode,
        "tag": args.tag,
        "judge_lang": args.judge_lang,
        "enable_web": bool(args.enable_web),
    })

    print("\n===== 评估完成 =====")
    print(f"样本数 : {summary['samples']}")
    print(f"目录   : {run_dir}")
    print(f"明细   : {output}")
    print(f"汇总   : {run_dir / 'summary.json'}")
    for name, value in summary["metrics"].items():
        print(f"  {name:20s} {value if value is not None else 'NaN'}")


if __name__ == "__main__":
    main()
