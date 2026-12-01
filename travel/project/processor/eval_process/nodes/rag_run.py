"""节点 2：逐题调用 M2 查询链路，产出四要素与观测数据。

- 复用 ChatService.debug_search 或注入的 _rag_fn，保证“评估所见即线上所答”；
- 不写会话、不写用户消息；
- 每题记录 retrieved_contexts / generated_answer / latency_ms / usage /
  node_timings（各查询节点耗时），供前端成本与耗时监控；
- 单题失败记录 status=failed 并继续，不阻断整批；
- 支持取消（检查 store.is_canceling）。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from processor.eval_process.base import BaseNode
from processor.eval_process.eval_progress import get_eval_progress_store
from processor.eval_process.tracing import (
    TokenMeter, TraceRecorder, create_recorder, merge_usage, usage_from_text,
)


def _default_rag(question: str, config: dict[str, Any], group_id: Optional[str]) -> dict[str, Any]:
    """默认 RAG 执行器：复用 ChatService.debug_search（只检索不写会话）。

    注意：debug_search 只跑到重排，不生成答案；这里改为完整问答但去掉会话写入。
    """
    from processor.query_process.main_graph import create_query_grapy
    from processor.query_process.state import create_default_state

    options = {k: config.get(k) for k in ("top_k", "top_n", "rrf_k", "enable_hyde", "enable_mcp")
               if k in config}
    state = create_default_state(
        original_query=question,
        knowledge_group_id=group_id,
        options=options,
        is_stream=False,
    )
    started = time.time()
    final = dict(create_query_grapy().invoke(state))
    latency_ms = int((time.time() - started) * 1000)

    contexts = []
    for rank, doc in enumerate(final.get("reranked_docs") or [], start=1):
        contexts.append({
            "chunk_id": str(doc.get("chunk_id") or ""),
            "doc_id": str(doc.get("doc_id") or ""),
            "doc_name": str(doc.get("doc_name") or ""),
            "page_no": doc.get("page_no"),
            "type": str(doc.get("type") or "text"),
            "score": doc.get("score"),
            "text": str(doc.get("text") or doc.get("content") or ""),
            "rank": rank,
        })
    return {
        "generated_answer": str(final.get("answer") or ""),
        "retrieved_contexts": contexts,
        "latency_ms": latency_ms,
        "usage": dict(final.get("usage") or {}),
        "fallback": bool(final.get("fallback")),
        "fallback_reason": final.get("fallback_reason"),
        "candidate_count": int(final.get("candidate_count") or 0),
        "task_id": final.get("task_id") or "",
    }


class RagRunNode(BaseNode):
    name = "rag_run_node"

    def process(self, state: dict[str, Any]) -> dict[str, Any]:
        cases = state.get("dataset_cases") or []
        config = dict(state.get("config") or {})
        group_id = state.get("knowledge_group_id")
        run_id = str(state.get("run_id") or "")
        rag_fn: Callable = state.get("_rag_fn") or _default_rag

        store = get_eval_progress_store()
        meter = TokenMeter(self.config.price_input_per_m, self.config.price_output_per_m, self.config.currency)
        recorder: Optional[TraceRecorder] = state.get("_recorder") or create_recorder(
            run_id, f"eval-run-{run_id[:8]}", self.config,
            {"dataset_id": state.get("dataset_id"), "config": config},
        )
        state["_recorder"] = recorder

        records: list[dict[str, Any]] = []
        total = len(cases)
        for index, case in enumerate(cases, start=1):
            if run_id and store.is_canceling(run_id):
                self.log_step(self.name, f"检测到取消，停止于第 {index} 题")
                state["canceled"] = True
                break

            question = case["question"]
            reference = case["reference_answer"]
            span = recorder.start_span(
                f"case#{case.get('case_index', index)}", kind="chain",
                input={"question": question[:200]},
                metadata={"case_index": case.get("case_index", index)},
            )
            case_started = time.time()
            try:
                result = rag_fn(question, config, group_id)
                if not isinstance(result, dict):
                    raise TypeError("rag_fn 未返回字典")
                answer = str(result.get("generated_answer") or "")
                contexts = list(result.get("retrieved_contexts") or [])
                usage = dict(result.get("usage") or {})
                # 若查询链路没有返回 usage，按文本估算（保证成本监控有数据）
                if not usage.get("total_tokens"):
                    prompt_text = question + "\n" + "\n".join(
                        str(c.get("text") or "")[:500] for c in contexts[:5]
                    )
                    usage = usage_from_text(prompt_text, answer)
                meter.add(self.config.llm_model, usage, f"case#{case.get('case_index', index)}:generate")

                latency_ms = int(result.get("latency_ms") or (time.time() - case_started) * 1000)
                records.append({
                    "case_index": case.get("case_index", index),
                    "question": question,
                    "reference_answer": reference,
                    "retrieved_contexts": contexts,
                    "generated_answer": answer,
                    "latency_ms": latency_ms,
                    "usage": usage,
                    "node_timings": dict(result.get("node_timings") or {}),
                    "fallback": bool(result.get("fallback")),
                    "fallback_reason": result.get("fallback_reason"),
                    "candidate_count": int(result.get("candidate_count") or 0),
                    "status": "success",
                    "error_message": None,
                })
                recorder.end_span(
                    span, output={"answer": answer[:200], "contexts": len(contexts)},
                    usage=usage,
                    cost=usage.get("cost", 0.0) or 0.0,
                )
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                records.append({
                    "case_index": case.get("case_index", index),
                    "question": question,
                    "reference_answer": reference,
                    "retrieved_contexts": [],
                    "generated_answer": "",
                    "latency_ms": int((time.time() - case_started) * 1000),
                    "usage": {},
                    "node_timings": {},
                    "fallback": False,
                    "fallback_reason": None,
                    "candidate_count": 0,
                    "status": "failed",
                    "error_message": error,
                })
                self.logger.warning(f"case#{case.get('case_index', index)} 失败：{exc}")

            if run_id:
                finished = index
                failed = sum(1 for r in records if r["status"] == "failed")
                store.update_counts(
                    run_id, finished, total_cases=total, failed_case_count=failed,
                    progress=5 + int(65 * finished / max(1, total)),
                )

        meter_snap = meter.snapshot()
        if run_id:
            store.update_task(
                run_id,
                usage=meter_snap["usage"],
                cost=meter_snap["cost"],
                latency_ms=sum(r["latency_ms"] for r in records),
            )
        self.log_step(self.name, f"完成 {len(records)}/{total} 题，token={meter_snap['usage'].get('total_tokens', 0)}")
        return {
            "case_records": records,
            "trace_summary": {"recorder": True},
        }
