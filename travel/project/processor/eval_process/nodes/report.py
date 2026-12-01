"""节点 4：聚合指标 + 写 CSV + 追踪快照。

- 聚合值为该 run 内所有非 null 单题分的算术平均（对齐 API 2.6）；
- CSV 列顺序固定、UTF-8 BOM，写入 eval-artifacts/{run_id}/results.csv（本地 temp-files 回退）；
- 将节点耗时、token/成本、Langfuse trace 汇总写入 state，供服务层持久化。
"""

from __future__ import annotations

import csv
import io
from typing import Any, Optional

from processor.eval_process.base import BaseNode
from processor.eval_process.eval_progress import get_eval_progress_store
from processor.eval_process.nodes.metrics_calc import METRIC_KEYS

CSV_HEADERS = [
    "case_index", "question", "reference_answer", "retrieved_contexts",
    "generated_answer", *METRIC_KEYS, "latency_ms", "status",
]


class ReportNode(BaseNode):
    name = "report_node"

    def process(self, state: dict[str, Any]) -> dict[str, Any]:
        records: list[dict[str, Any]] = list(state.get("case_records") or [])
        scores: list[dict[str, Any]] = list(state.get("metric_scores") or [])

        aggregates: dict[str, Any] = {}
        for key in METRIC_KEYS:
            values = [s.get(key) for s in scores if isinstance(s, dict) and s.get(key) is not None]
            aggregates[key] = round(sum(float(v) for v in values) / len(values), 4) if values else None

        success = [r for r in records if r.get("status") == "success"]
        failed = len(records) - len(success)
        aggregates["case_count"] = len(records)
        aggregates["success_case_count"] = len(success)
        aggregates["failed_case_count"] = failed
        latencies = [int(r.get("latency_ms") or 0) for r in success]
        aggregates["avg_latency_ms"] = int(sum(latencies) / len(latencies)) if latencies else 0

        # ---- CSV ----
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=CSV_HEADERS, extrasaction="ignore")
        writer.writeheader()
        score_by_index = {int(s.get("case_index", i + 1)): s for i, s in enumerate(scores)}
        # 注意：metric_scores 与 records 一一对应（由服务层按 index 对齐后传入）
        for idx, record in enumerate(records):
            metric = scores[idx] if idx < len(scores) else {}
            contexts = []
            for c in record.get("retrieved_contexts") or []:
                contexts.append({
                    "doc_name": c.get("doc_name", ""), "page_no": c.get("page_no"),
                    "type": c.get("type", "text"), "score": c.get("score"),
                    "text": c.get("text", ""),
                })
            import json

            writer.writerow({
                "case_index": record.get("case_index", idx + 1),
                "question": record.get("question", ""),
                "reference_answer": record.get("reference_answer", ""),
                "retrieved_contexts": json.dumps(contexts, ensure_ascii=False),
                "generated_answer": record.get("generated_answer", ""),
                **{k: (metric.get(k) if metric.get(k) is not None else "") for k in METRIC_KEYS},
                "latency_ms": record.get("latency_ms", 0),
                "status": record.get("status", "success"),
            })
        csv_text = "\ufeff" + out.getvalue()

        run_id = str(state.get("run_id") or "")
        csv_path = ""
        try:
            from core.paths import get_eval_artifact_path

            path = get_eval_artifact_path(run_id, "results.csv")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(csv_text, encoding="utf-8")
            csv_path = str(path)
        except Exception as exc:
            self.logger.warning(f"本地 CSV 写入失败（不影响内存结果）：{exc}")

        # ---- 追踪快照 ----
        trace_summary: dict[str, Any] = {}
        recorder = state.get("_recorder")
        if recorder is not None:
            try:
                trace_summary = recorder.snapshot()
            except Exception as exc:
                trace_summary = {"error": str(exc)}
        store = get_eval_progress_store()
        if run_id:
            run = store.get(run_id)
            store.update_task(
                run_id, failed_case_count=failed,
                progress=100, stage="report",
            )

        self.log_step(self.name, f"聚合完成 case_count={len(records)} failed={failed}")
        return {
            "aggregates": aggregates,
            "failed_case_count": failed,
            "csv_path": csv_path,
            "trace_summary": trace_summary,
            "stage": "report",
            "progress": 100,
        }
