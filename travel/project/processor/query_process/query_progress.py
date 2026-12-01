"""查询任务的阶段进度与节点变更记录。

与导入模块 ``import_process/progress.py`` 对齐的设计：
1. 前端聊天页展示 5 个阶段：connect / retrieval / generate / citations / done。
2. 图里的每个节点都记录 before/after 快照、耗时、状态，供调试接口和
   ``/api/v1/chat/tasks/{task_id}`` 返回，肉眼可见「每个节点改了什么」。
3. 默认内存实现；可通过 ``set_query_progress_store`` 换成 MongoDB 实现。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import time
from threading import RLock
from typing import Any, Optional

# 前端 chat.js 中的 NODES key
CHAT_STAGES: tuple[str, ...] = ("connect", "retrieval", "generate", "citations", "done")

# 图节点 -> 前端阶段
NODE_STAGES: dict[str, str] = {
    "item_name_confirm": "retrieval",
    "search_embedding": "retrieval",
    "search_embedding_hyde": "retrieval",
    "web_search_mcp": "retrieval",
    "rrf": "retrieval",
    "rerank": "retrieval",
    "answer_output": "generate",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class QueryNodeChange:
    node: str
    stage: str
    status: str = "pending"  # pending / success / skipped / failed
    started_at: str = field(default_factory=utc_now)
    finished_at: Optional[str] = None
    duration_ms: int = 0
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    _started_ts: float = field(default=0.0, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("_started_ts", None)
        return data


@dataclass
class QueryTaskProgress:
    task_id: str
    session_id: str = ""
    status: str = "pending"  # pending / processing / success / failed / aborted / error
    stage: str = "connect"
    question: str = ""
    answer: str = ""
    fallback: bool = False
    fallback_reason: Optional[str] = None
    latency_ms: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    retrieval: dict[str, Any] = field(default_factory=dict)
    citations: list[dict[str, Any]] = field(default_factory=list)
    node_changes: list[QueryNodeChange] = field(default_factory=list)
    error_message: Optional[str] = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["node_changes"] = [
            item.to_dict() if isinstance(item, QueryNodeChange) else item
            for item in self.node_changes
        ]
        return data


class QueryProgressStore:
    """线程安全的查询任务进度存储。"""

    def __init__(self) -> None:
        self._tasks: dict[str, QueryTaskProgress] = {}
        self._started: dict[tuple[str, str], int] = {}
        self._lock = RLock()

    def create(self, task_id: str, session_id: str = "", question: str = "") -> QueryTaskProgress:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                task = QueryTaskProgress(task_id=task_id, session_id=session_id, question=question)
                self._tasks[task_id] = task
            else:
                if session_id:
                    task.session_id = session_id
                if question:
                    task.question = question
            return task

    def start(self, task_id: str, session_id: str = "", question: str = "") -> None:
        with self._lock:
            task = self.create(task_id, session_id, question)
            task.status = "processing"
            task.stage = "connect"
            task.created_at = task.created_at or utc_now()
            task.updated_at = utc_now()

    def get(self, task_id: str) -> Optional[QueryTaskProgress]:
        with self._lock:
            return self._tasks.get(task_id)

    def snapshot(self, task_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(task_id)
            return task.to_dict() if task else None

    def list_snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [task.to_dict() for task in self._tasks.values()]

    def set_stage(self, task_id: str, stage: str) -> None:
        with self._lock:
            task = self.create(task_id)
            if stage in CHAT_STAGES:
                task.stage = stage
            task.updated_at = utc_now()

    def start_node(self, task_id: str, node: str, before: dict[str, Any] | None = None) -> None:
        with self._lock:
            task = self.create(task_id)
            change = QueryNodeChange(
                node=node, stage=NODE_STAGES.get(node, task.stage), status="pending",
                before=dict(before or {}),
            )
            change._started_ts = time.time()
            task.node_changes.append(change)
            self._started[(task_id, node)] = len(task.node_changes) - 1
            task.stage = change.stage
            task.updated_at = utc_now()

    def _current(self, task_id: str, node: str) -> Optional[QueryNodeChange]:
        index = self._started.get((task_id, node))
        if index is None:
            return None
        task = self._tasks.get(task_id)
        if task is None or index >= len(task.node_changes):
            return None
        return task.node_changes[index]

    def finish_node(self, task_id: str, node: str, after: dict[str, Any] | None = None,
                    message: str = "") -> None:
        with self._lock:
            change = self._current(task_id, node)
            if change is None:
                return
            change.after = dict(after or {})
            change.message = message
            change.status = "success"
            change.finished_at = utc_now()
            if change._started_ts:
                change.duration_ms = max(0, int((time.time() - change._started_ts) * 1000))
            else:
                started = datetime.fromisoformat(change.started_at.replace("Z", "+00:00"))
                change.duration_ms = max(
                    0, int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
                )
            task = self._tasks[task_id]
            task.updated_at = utc_now()

    def skip_node(self, task_id: str, node: str, reason: str = "") -> None:
        with self._lock:
            change = self._current(task_id, node)
            if change is None:
                return
            change.status = "skipped"
            change.finished_at = utc_now()
            change.after = dict(change.before)
            change.message = reason
            self._tasks[task_id].updated_at = utc_now()

    def fail_node(self, task_id: str, node: str, error: str) -> None:
        with self._lock:
            change = self._current(task_id, node)
            if change is not None:
                change.status = "failed"
                change.finished_at = utc_now()
                change.message = error
            task = self.create(task_id)
            task.error_message = error
            task.updated_at = utc_now()

    def update_task(self, task_id: str, **fields: Any) -> None:
        """更新任务级字段（answer / citations / retrieval / usage / fallback 等）。"""
        with self._lock:
            task = self.create(task_id)
            for key, value in fields.items():
                if hasattr(task, key):
                    setattr(task, key, value)
            task.updated_at = utc_now()

    def succeed(self, task_id: str) -> None:
        with self._lock:
            task = self.create(task_id)
            task.status = "success"
            task.stage = "done"
            task.finished_at = None
            task.updated_at = utc_now()

    def fail(self, task_id: str, error: str, status: str = "failed") -> None:
        with self._lock:
            task = self.create(task_id)
            task.status = status
            task.error_message = error
            task.updated_at = utc_now()


_default_store = QueryProgressStore()
_store: QueryProgressStore = _default_store


def get_query_progress_store() -> QueryProgressStore:
    return _store


def set_query_progress_store(store: QueryProgressStore) -> None:
    global _store
    if store is None:
        raise ValueError("query progress store 不能为 None")
    _store = store
