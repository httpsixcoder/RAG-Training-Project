"""评估流程状态定义（对齐导入/查询模块的 TypedDict 风格）。"""

from __future__ import annotations

import copy
from typing import Any, TypedDict


class EvalGraphState(TypedDict, total=False):
    # ---- 任务与数据 ----
    run_id: str
    dataset_id: str
    dataset_name: str
    knowledge_group_id: str | None
    config: dict[str, Any]

    # ---- 测试集 ----
    dataset_cases: list[dict[str, Any]]  # [{case_index, question, reference_answer}]

    # ---- 逐题 RAG 产出（四要素 + 元信息）----
    case_records: list[dict[str, Any]]
    # 每项：{case_index, question, reference_answer, retrieved_contexts,
    #        generated_answer, latency_ms, usage, node_timings, status, error_message}

    # ---- RAGAS 评估结果 ----
    eval_rows: list[dict[str, Any]]  # RAGAS 输入：user_input/retrieved_contexts/response/reference
    metric_scores: list[dict[str, Any]]  # 每题五指标
    metric_engine: str  # ragas / heuristic
    metric_error: str | None

    # ---- 聚合与产物 ----
    aggregates: dict[str, Any]
    failed_case_count: int
    csv_path: str
    trace_summary: dict[str, Any]

    # ---- 控制 ----
    stage: str
    progress: int
    error_message: str
    canceled: bool

    # ---- 注入（测试/替换用）----
    _rag_fn: Any          # (question, config, group_id) -> dict
    _metrics_fn: Any      # (rows, config) -> list[dict]
    _dataset_fn: Any      # (dataset_id) -> list[dict]
    _recorder: Any        # TraceRecorder，供各节点写入追踪树
    _llm_client: Any
    _embedding_client: Any


DEFAULT_STATE: EvalGraphState = {
    "run_id": "",
    "dataset_id": "",
    "dataset_name": "",
    "knowledge_group_id": None,
    "config": {},
    "dataset_cases": [],
    "case_records": [],
    "eval_rows": [],
    "metric_scores": [],
    "metric_engine": "",
    "metric_error": None,
    "aggregates": {},
    "failed_case_count": 0,
    "csv_path": "",
    "trace_summary": {},
    "stage": "pending",
    "progress": 0,
    "error_message": "",
    "canceled": False,
    "_rag_fn": None,
    "_metrics_fn": None,
    "_dataset_fn": None,
    "_recorder": None,
    "_llm_client": None,
    "_embedding_client": None,
}


def create_default_state(**overrides: Any) -> EvalGraphState:
    state: dict[str, Any] = copy.deepcopy(DEFAULT_STATE)
    state.update(overrides)
    return state  # type: ignore[return-value]


def get_default_state() -> EvalGraphState:
    return copy.deepcopy(DEFAULT_STATE)


graph_default_state = DEFAULT_STATE
