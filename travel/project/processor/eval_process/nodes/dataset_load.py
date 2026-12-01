"""节点 1：加载测试集题目。

从服务层注入的 dataset_cases 读取题目，规范化为四要素输入。
- 若 state 已有 dataset_cases（服务层从内存仓储取出），直接使用；
- 否则若注入 _dataset_fn，用它按 dataset_id 加载。
"""

from __future__ import annotations

from typing import Any

from processor.eval_process.base import BaseNode
from processor.eval_process.eval_progress import get_eval_progress_store
from processor.eval_process.exceptions import DatasetError


class DatasetLoadNode(BaseNode):
    name = "dataset_load_node"

    def process(self, state: dict[str, Any]) -> dict[str, Any]:
        cases = state.get("dataset_cases") or []
        dataset_id = str(state.get("dataset_id") or "")
        if not cases and dataset_id and callable(state.get("_dataset_fn")):
            try:
                cases = state["_dataset_fn"](dataset_id)
            except Exception as exc:
                raise DatasetError(f"加载测试集失败：{exc}", node_name=self.name, cause=exc) from exc
        if not cases:
            raise DatasetError("测试集没有可评估的题目", node_name=self.name)

        normalized: list[dict[str, Any]] = []
        for idx, case in enumerate(cases, start=1):
            question = str(case.get("question") or "").strip()
            reference = str(case.get("reference_answer") or "").strip()
            if not question:
                continue
            normalized.append({
                "case_index": int(case.get("case_index") or idx),
                "question": question,
                "reference_answer": reference,
            })
        if not normalized:
            raise DatasetError("测试集题目全为空", node_name=self.name)

        run_id = str(state.get("run_id") or "")
        if run_id:
            get_eval_progress_store().update_counts(
                run_id, 0, total_cases=len(normalized), progress=8
            )
        self.log_step(self.name, f"加载 {len(normalized)} 题")
        return {
            "dataset_cases": normalized,
            "stage": "dataset",
        }
