"""查询流程节点基类。

旅游 RAG 版在旧版基础上增加：
- 每个节点执行前后自动写入 QueryProgressStore，供接口展示 before/after 对比；
- 节点耗时写入 task_util；
- 失败时记录 failed 快照，由服务层决定降级还是兜底。
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Optional, TypeVar

from processor.query_process.config import QueryConfig, get_config
from processor.query_process.exceptions import QueryProcessError
from processor.query_process.query_progress import get_query_progress_store
from utils.sse_util import SSEEvent, push_sse_event
from utils.task_util import (
    add_done_task,
    add_running_task,
    add_node_duration,
    get_done_task_list,
    get_running_task_list,
    get_task_status,
    update_task_status,
)

T = TypeVar("T")


def _preview(value: Any, limit: int = 120, depth: int = 0) -> Any:
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, (list, tuple)):
        if not value:
            return []
        if depth >= 2:
            return f"<{len(value)} items>"
        return {"count": len(value), "sample": [_preview(item, limit, depth + 1) for item in value[:2]]}
    if isinstance(value, dict):
        if not value:
            return {}
        if depth >= 2:
            return f"<{len(value)} keys>"
        return {str(k): _preview(v, limit, depth + 1) for k, v in list(value.items())[:8]}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return type(value).__name__


def snapshot(state: dict[str, Any] | None, limit: int = 120) -> dict[str, Any]:
    """生成节点 before/after 的紧凑快照（避免把大段向量/正文塞进接口）。"""
    if not state:
        return {}
    keys = (
        "original_query", "rewritten_query", "spots", "item_names",
        "embedding_chunks", "hyde_embedding_chunks", "web_search_docs",
        "rrf_chunks", "reranked_docs", "prompt", "answer", "citations",
        "fallback", "fallback_reason", "route_stats",
    )
    return {key: _preview(state.get(key), limit) for key in keys if key in state and state.get(key) not in (None, "", [], {})}


class BaseNode(ABC):
    """所有查询节点的统一入口。"""

    name: str = "base_node"

    def __init__(self, config: Optional[QueryConfig] = None):
        self.config = config or get_config()
        self.logger = logging.getLogger(f"query.{self.name}")

    def __call__(self, state: T) -> T:
        task_id = (state or {}).get("task_id", "")
        is_stream = (state or {}).get("is_stream", False)
        store = get_query_progress_store()
        started = time.time()
        before = snapshot(state)  # type: ignore[arg-type]

        try:
            self.logger.info(f"--- {self.name} 开始 ---")
            if task_id:
                update_task_status(task_id, "processing")
                add_running_task(task_id, self.name)
                store.start_node(task_id, self.name, before)
            result = self.process(state)
            if task_id:
                merged = dict(state or {})  # type: ignore[arg-type]
                if isinstance(result, dict):
                    merged.update(result)
                after_all = snapshot(merged)
                # 仅保留真正发生变化的字段，before/after 一目了然
                after = {
                    key: value for key, value in after_all.items()
                    if key not in before or before[key] != value
                }
                add_done_task(task_id, self.name)
                add_node_duration(task_id, self.name, time.time() - started)
                store.finish_node(task_id, self.name, after)
                if is_stream:
                    self._push_progress(task_id)
            self.logger.info(f"--- {self.name} 完成 ---")
            return result
        except Exception as exc:
            self.logger.error(f"{self.name} 执行失败: {exc}")
            if task_id:
                add_node_duration(task_id, self.name, time.time() - started)
                store.fail_node(task_id, self.name, str(exc))
            raise QueryProcessError(message=str(exc), node_name=self.name, cause=exc) from exc

    @abstractmethod
    def process(self, state: T) -> T:
        """节点核心逻辑。"""

    def log_step(self, step_name: str, message: str = "") -> None:
        log_msg = f"[{step_name}]"
        if message:
            log_msg += f" {message}"
        self.logger.info(log_msg)

    @staticmethod
    def _push_progress(task_id: str) -> None:
        push_sse_event(
            task_id=task_id,
            event=SSEEvent.PROGRESS,
            data={
                "status": get_task_status(task_id),
                "done_list": get_done_task_list(task_id),
                "running_list": get_running_task_list(task_id),
            },
        )


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,
    )
