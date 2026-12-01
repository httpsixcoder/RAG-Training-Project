"""节点 3：RAGAS 五指标计算（失败自动降级为启发式指标）。

优先使用 RAGAS 0.4.x 的 evaluate()：
- Faithfulness / ContextRecall / ContextPrecision / AnswerCorrectness 用 LLM 判定；
- AnswerRelevancy 用 Embedding；
- 复用项目 AIClients.get_llm_openai（Qwen-Flash，OpenAI 兼容）；
- Embedding 默认使用轻量确定性实现，避免本机 BGE-M3 加载失败阻断评估。

任一异常（依赖缺失、模型不可用、超时）都会降级到启发式评分，
保证评估任务始终可以产出结果（metric_engine=heuristic）。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Optional

from processor.eval_process.base import BaseNode
from processor.eval_process.exceptions import MetricsError
from processor.eval_process.tracing import TokenMeter, estimate_tokens

METRIC_KEYS = (
    "context_recall", "context_precision", "faithfulness",
    "answer_relevancy", "answer_correctness",
)

_STOP = set("的 了 和 是 在 有 与 及 或 一个 一些 什么 怎么 哪些 多少 吗 呢 吧 可以 需要 建议 比较 非常".split())


def _tokens(text: str) -> list[str]:
    """轻量中文/英文分词：连续的中文按 2-gram，英文按单词。"""
    text = (text or "").lower()
    parts = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text)
    out: list[str] = []
    for part in parts:
        if re.match(r"[a-z0-9]", part):
            if len(part) > 1:
                out.append(part)
        else:
            out.extend(part[i:i + 2] for i in range(len(part) - 1)) or [part]
    return [t for t in out if t not in _STOP]


def _overlap(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    ca, cb = Counter(ta), Counter(tb)
    common = sum(min(ca[k], cb[k]) for k in ca.keys() & cb.keys())
    precision = common / len(ta)
    recall = common / len(tb)
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def _round4(value: Optional[float]) -> Optional[float]:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return round(max(0.0, min(1.0, float(value))), 4)


class HeuristicMetrics:
    """无外部模型依赖的启发式指标（降级路径）。"""

    @staticmethod
    def score(row: dict[str, Any]) -> dict[str, Optional[float]]:
        question = str(row.get("user_input") or "")
        answer = str(row.get("response") or "")
        reference = str(row.get("reference") or "")
        contexts = [str(c) for c in (row.get("retrieved_contexts") or [])]
        context_text = "\n".join(contexts)

        # 忠实度：答案的 token 有多大比例能在上下文中找到
        at, ct = _tokens(answer), _tokens(context_text)
        faithfulness = None
        if at and ct:
            cc = Counter(ct)
            faithfulness = sum(1 for t in at if cc[t] > 0) / len(at)

        # 上下文召回：参考答案的要点被上下文覆盖
        recall = _overlap(reference, context_text)

        # 上下文精确率：与问题相关的上下文块比例（按排序加权）
        precision = None
        if contexts:
            scores = [_overlap(question, c) for c in contexts]
            if any(s > 0 for s in scores):
                weights = [1.0 / (i + 1) for i in range(len(scores))]
                precision = sum(s * w for s, w in zip(scores, weights)) / sum(weights) * 2
                precision = min(1.0, precision)

        relevancy = _overlap(question, answer)
        correctness = _overlap(answer, reference)
        return {
            "context_recall": _round4(recall),
            "context_precision": _round4(precision if precision is not None else 0.0),
            "faithfulness": _round4(faithfulness if faithfulness is not None else 0.0),
            "answer_relevancy": _round4(relevancy),
            "answer_correctness": _round4(correctness),
        }


class DeterministicEmbeddings:
    """轻量确定性 Embedding（仅用于 RAGAS AnswerRelevancy，避免加载 BGE-M3）。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        import hashlib

        vec = [0.0] * 256
        for token in _tokens(text):
            digest = hashlib.md5(token.encode("utf-8")).digest()
            idx = digest[0] % 256
            vec[idx] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


def _ragas_score(rows: list[dict[str, Any]], config: dict[str, Any],
                 eval_config: Any) -> list[dict[str, Optional[float]]]:
    """真实 RAGAS 评估。任何异常向上抛出，由调用方降级。"""
    import warnings

    from langchain_core.embeddings import Embeddings
    from ragas import EvaluationDataset, RunConfig, evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper

    # RAGAS 0.4.x：collections 版指标要求 InstructorLLM，LangchainLLMWrapper 只能配
    # 旧版指标（ragas.metrics）。旧版在 0.4 仍可用，1.0 才会移除，这里显式静音提示。
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from ragas.metrics import (
            AnswerCorrectness, AnswerRelevancy, ContextPrecision,
            ContextRecall, Faithfulness,
        )

    class _DetEmb(Embeddings):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return DeterministicEmbeddings().embed_documents(texts)

        def embed_query(self, text: str) -> list[float]:
            return DeterministicEmbeddings().embed_query(text)

    from utils.client.ai_clients import AIClients

    llm = LangchainLLMWrapper(config.get("_ragas_llm") or AIClients.get_llm_openai(response_format=False))
    embeddings = LangchainEmbeddingsWrapper(config.get("_ragas_embeddings") or _DetEmb())
    metrics = [
        ContextRecall(llm=llm),
        ContextPrecision(llm=llm),
        Faithfulness(llm=llm),
        AnswerRelevancy(llm=llm, embeddings=embeddings),
        AnswerCorrectness(llm=llm, embeddings=embeddings),
    ]
    dataset = EvaluationDataset.from_list([dict(r) for r in rows])
    result = evaluate(
        dataset,
        metrics=metrics,
        run_config=RunConfig(
            timeout=int(getattr(eval_config, "ragas_timeout", 300)),
            max_retries=int(getattr(eval_config, "ragas_max_retries", 2)),
            max_workers=int(getattr(eval_config, "ragas_max_workers", 2)),
        ),
        raise_exceptions=True,
        show_progress=False,
        batch_size=int(getattr(eval_config, "ragas_batch_size", 10)),
    )
    scores = result.scores or []
    out: list[dict[str, Optional[float]]] = []
    for score in scores:
        out.append({
            "context_recall": _round4(score.get("context_recall")),
            "context_precision": _round4(score.get("context_precision")),
            "faithfulness": _round4(score.get("faithfulness")),
            "answer_relevancy": _round4(score.get("answer_relevancy")),
            "answer_correctness": _round4(score.get("answer_correctness")),
        })
    if len(out) != len(rows):
        raise MetricsError(f"RAGAS 返回 {len(out)} 条分数，与题目数 {len(rows)} 不一致")
    return out


class MetricsCalcNode(BaseNode):
    name = "metrics_calc_node"

    def process(self, state: dict[str, Any]) -> dict[str, Any]:
        records = [r for r in (state.get("case_records") or []) if r.get("status") == "success"]
        rows: list[dict[str, Any]] = []
        for record in records:
            contexts = [str(c.get("text") or c.get("content") or "") for c in record.get("retrieved_contexts") or []]
            contexts = [c for c in contexts if c.strip()]
            rows.append({
                "user_input": record["question"],
                "retrieved_contexts": contexts or [""],
                "response": record.get("generated_answer") or "",
                "reference": record.get("reference_answer") or "",
            })
        if not rows:
            return {
                "eval_rows": [], "metric_scores": [],
                "metric_engine": "none", "metric_error": "没有成功题目可评估",
            }

        engine = "heuristic"
        error: Optional[str] = None
        scores: list[dict[str, Optional[float]]]
        if getattr(self.config, "ragas_enabled", True):
            try:
                scores = _ragas_score(rows, dict(state.get("config") or {}), self.config)
                engine = "ragas"
                self.log_step(self.name, f"RAGAS 完成 {len(scores)} 题")
            except Exception as exc:
                error = f"RAGAS 不可用，降级启发式：{type(exc).__name__}: {exc}"
                self.logger.warning(error)
                scores = [HeuristicMetrics.score(row) for row in rows]
        else:
            scores = [HeuristicMetrics.score(row) for row in rows]
            error = "RAGAS 已在配置中关闭"

        # RAGAS 判定也会消耗 token：按输入文本量估算并计入成本监控
        judge_usage = {
            "prompt_tokens": sum(
                estimate_tokens(r["user_input"] + "".join(r["retrieved_contexts"]) + r["reference"])
                for r in rows
            ),
            "completion_tokens": sum(estimate_tokens(str(s)) for s in scores),
        }
        judge_usage["total_tokens"] = judge_usage["prompt_tokens"] + judge_usage["completion_tokens"]

        run_id = str(state.get("run_id") or "")
        recorder = state.get("_recorder")
        if run_id:
            from processor.eval_process.eval_progress import cost_of, get_eval_progress_store

            store = get_eval_progress_store()
            existing = dict(store.get(run_id).usage if store.get(run_id) else {})  # type: ignore[union-attr]
            merged = dict(existing)
            for key, value in judge_usage.items():
                merged[key] = int(merged.get(key, 0)) + int(value)
            store.update_task(
                run_id, usage=merged,
                cost=cost_of(merged, self.config.price_input_per_m, self.config.price_output_per_m),
                metric_engine=engine,
            )
        if recorder is not None:
            recorder.add_node(
                "ragas_metrics", kind="evaluator",
                input={"rows": len(rows), "engine": engine},
                output={"engine": engine},
                metadata={"error": error} if error else {},
                usage=judge_usage,
                cost=cost_of(judge_usage, self.config.price_input_per_m, self.config.price_output_per_m),
            )

        if engine == "heuristic" and error:
            self.logger.warning(f"指标降级原因：{error}")
        return {
            "eval_rows": rows,
            "metric_scores": scores,
            "metric_engine": engine,
            "metric_error": error,
            "stage": "metrics",
        }
