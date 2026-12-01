"""评估节点基类：统一 before/after 快照、耗时与进度上报。

与 import_process/base.py、query_process/base.py 同一模式：
图里每个节点都是一个 BaseNode 可调用对象；快照写入 EvalProgressStore，
供 /api/v1/eval/tasks/{run_id} 查看“每个节点改了什么”。
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Optional

from processor.eval_process.config import EvalConfig, get_config
from processor.eval_process.eval_progress import get_eval_progress_store
from processor.eval_process.exceptions import EvalProcessError

logger = logging.getLogger("eval_process")


def _preview(value: Any, limit: int = 120, depth: int = 0) -> Any:
    if depth > 3:
        return "..."
    if isinstance(value, str):
        return value[:limit] + ("…" if len(value) > limit else "")
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return {"count": len(value), "sample": _preview(value[:2], limit, depth + 1)}
    if isinstance(value, dict):
        return {k: _preview(v, limit, depth + 1) for k, v in list(value.items())[:10]}
    return str(value)[:limit]


def snapshot(state: dict[str, Any], limit: int = 120) -> dict[str, Any]:
    """提取可展示的状态摘要（避免大对象/不可序列化对象入快照）。"""
    keys = (
        "run_id", "stage", "progress", "dataset_id", "dataset_name",
        "knowledge_group_id", "config", "dataset_cases", "case_records",
        "eval_rows", "metric_scores", "metric_engine", "metric_error",
        "aggregates", "failed_case_count", "csv_path", "trace_summary",
        "canceled", "error_message",
    )
    return {k: _preview(state.get(k), limit) for k in keys if k in state}


class BaseNode(ABC):
    name = "base_node"

    def __init__(self, config: Optional[EvalConfig] = None):
        self.config = config or get_config()
        self.logger = logger

    def capture_before(self, state: dict[str, Any]) -> dict[str, Any]:
        return snapshot(state)

    def capture_after(self, state: dict[str, Any]) -> dict[str, Any]:
        return snapshot(state)

    def __call__(self, state: dict[str, Any]) -> dict[str, Any]:
        run_id = str(state.get("run_id") or "")
        store = get_eval_progress_store()
        started = time.time()
        before = self.capture_before(state)
        if run_id:
            store.start_node(run_id, self.name, before)
        try:
            result = self.process(state)
            merged = dict(state)
            if isinstance(result, dict):
                merged.update(result)
            after = self.capture_after(merged)
            if run_id:
                store.finish_node(run_id, self.name, after=after)
            self.log_step(self.name, f"done in {int((time.time() - started) * 1000)}ms")
            return merged
        except Exception as exc:
            if run_id:
                store.fail_node(run_id, self.name, str(exc))
            if isinstance(exc, EvalProcessError):
                raise
            raise EvalProcessError(str(exc), node_name=self.name, cause=exc) from exc

    @abstractmethod
    def process(self, state: dict[str, Any]) -> dict[str, Any]:
        ...

    def log_step(self, step_name: str, message: str = "") -> None:
        self.logger.info(f"[{step_name}] {message}" if message else f"[{step_name}]")


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
