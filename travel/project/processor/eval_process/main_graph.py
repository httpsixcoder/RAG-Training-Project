"""评估图：dataset_load → rag_run → metrics_calc → report → END。

与 import_process / query_process 一致：节点均为 BaseNode 可调用对象，
每个节点的 before/after、耗时与 token 会自动写入 EvalProgressStore。
"""

from __future__ import annotations

from typing import Any, Optional

from langgraph.graph import END, StateGraph

from processor.eval_process.base import setup_logging
from processor.eval_process.config import get_config
from processor.eval_process.eval_progress import get_eval_progress_store
from processor.eval_process.nodes import (
    DatasetLoadNode, MetricsCalcNode, RagRunNode, ReportNode,
)
from processor.eval_process.state import EvalGraphState, create_default_state

setup_logging()


def create_eval_graph():
    """构建并返回编译后的评估图。"""
    workflow = StateGraph(EvalGraphState)
    workflow.add_node("dataset_load_node", DatasetLoadNode())
    workflow.add_node("rag_run_node", RagRunNode())
    workflow.add_node("metrics_calc_node", MetricsCalcNode())
    workflow.add_node("report_node", ReportNode())

    workflow.set_entry_point("dataset_load_node")
    workflow.add_edge("dataset_load_node", "rag_run_node")
    workflow.add_edge("rag_run_node", "metrics_calc_node")
    workflow.add_edge("metrics_calc_node", "report_node")
    workflow.add_edge("report_node", END)
    return workflow.compile()


eval_graph = create_eval_graph()


def run_eval(state: EvalGraphState, graph: Optional[Any] = None,
             dataset_fn: Optional[Any] = None,
             rag_fn: Optional[Any] = None,
             recorder: Optional[Any] = None) -> EvalGraphState:
    """执行完整评估图并同步任务状态。"""
    merged = dict(state)
    if dataset_fn is not None:
        merged["_dataset_fn"] = dataset_fn
    if rag_fn is not None:
        merged["_rag_fn"] = rag_fn
    if recorder is not None:
        merged["_recorder"] = recorder

    run_id = str(merged.get("run_id") or "")
    store = get_eval_progress_store()
    if run_id:
        store.start(run_id, len(merged.get("dataset_cases") or []))
    try:
        final = dict((graph or eval_graph).invoke(merged))
    except Exception as exc:
        if run_id:
            store.fail(run_id, str(exc))
        raise
    if run_id:
        # 全部失败视为整体失败；部分失败仍是 success
        if final.get("failed_case_count", 0) > 0 and not (final.get("case_records") or []):
            store.fail(run_id, "所有题目执行失败")
        else:
            store.succeed(
                run_id,
                aggregates=final.get("aggregates"),
                trace_summary=final.get("trace_summary") or {},
            )
    return final  # type: ignore[return-value]


def eval_result(state: EvalGraphState) -> dict[str, Any]:
    """提取前端需要的评估结果（逐题摘要 + 聚合）。"""
    return {
        "aggregates": state.get("aggregates") or {},
        "case_records": state.get("case_records") or [],
        "metric_engine": state.get("metric_engine") or "",
        "trace_summary": state.get("trace_summary") or {},
        "csv_path": state.get("csv_path") or "",
    }
