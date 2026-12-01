"""导入任务的阶段进度与节点变更记录。

设计目的
--------
1. 对齐旅游 RAG 前端的 6 个阶段：uploaded / parsing / chunking /
   embedding / indexing / done，进度为 0~100 的整数。
2. 让每个节点都能留下「处理前 / 处理后」的快照，供接口返回给前端，
   用最小代价实现「每一个节点修改的内容和原来内容的对比」。
3. 默认使用线程安全的内存实现；如需持久化 MongoDB，只需替换
   ``set_progress_store`` 注册的实现，节点代码不需要改动。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import time
from threading import RLock
from typing import Any, Optional


class ImportStage(str, Enum):
    """前端展示的导入阶段。"""

    UPLOADED = "uploaded"
    PARSING = "parsing"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXING = "indexing"
    DONE = "done"


STAGE_ORDER: tuple[str, ...] = (
    ImportStage.UPLOADED.value,
    ImportStage.PARSING.value,
    ImportStage.CHUNKING.value,
    ImportStage.EMBEDDING.value,
    ImportStage.INDEXING.value,
    ImportStage.DONE.value,
)

# 每个阶段起始进度（ Approximation，仅用于前端展示）
STAGE_BASE_PROGRESS: dict[str, int] = {
    ImportStage.UPLOADED.value: 0,
    ImportStage.PARSING.value: 1,
    ImportStage.CHUNKING.value: 40,
    ImportStage.EMBEDDING.value: 55,
    ImportStage.INDEXING.value: 85,
    ImportStage.DONE.value: 100,
}

# 节点 -> 所属阶段 / 阶段内进度上限。
# 7 个处理节点映射到 6 个前端阶段，其中 parsing 由两个节点共同完成。
NODE_STAGES: dict[str, tuple[str, int]] = {
    "entry_node": (ImportStage.UPLOADED.value, 0),
    "pdf_to_md_node": (ImportStage.PARSING.value, 25),
    "md_img_node": (ImportStage.PARSING.value, 40),
    "document_split_node": (ImportStage.CHUNKING.value, 48),
    "item_name_recognition_node": (ImportStage.CHUNKING.value, 55),
    "bge_embedding_node": (ImportStage.EMBEDDING.value, 85),
    "import_milvus_node": (ImportStage.INDEXING.value, 100),
}


def utc_now() -> str:
    """返回 ISO8601 UTC 时间字符串。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clip_progress(value: int | float | None) -> int:
    if value is None:
        return 0
    return max(0, min(100, int(value)))


@dataclass
class NodeChange:
    """单个节点的处理前后对比记录。"""

    node: str
    stage: str
    status: str = "pending"  # pending / success / failed / skipped
    started_at: str = field(default_factory=utc_now)
    finished_at: Optional[str] = None
    duration_ms: int = 0
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    _started_ts: float = field(default=0.0, repr=False, compare=False)  # 内部计时，不对外暴露

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("_started_ts", None)
        return data


@dataclass
class TaskProgress:
    """一个导入任务的完整进度快照。"""

    task_id: str
    doc_id: str = ""
    status: str = "pending"  # pending / processing / success / failed
    stage: str = ImportStage.UPLOADED.value
    progress: int = 0
    error_message: Optional[str] = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    chunk_count: int = 0
    image_count: int = 0
    page_count: int = 0
    node_changes: list[NodeChange] = field(default_factory=list)
    stage_durations: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["node_changes"] = [item.to_dict() if isinstance(item, NodeChange) else item
                                for item in self.node_changes]
        return data


class ProgressStore:
    """线程安全的任务进度存储（默认内存实现）。

    接口设计保持足够小，方便后续替换为 MongoDB 实现：
    ``create / get / snapshot / set_stage / update_progress /
    start_node / finish_node / skip_node / fail / succeed``。
    """

    def __init__(self) -> None:
        self._tasks: dict[str, TaskProgress] = {}
        self._lock = RLock()
        self._node_started: dict[tuple[str, str], int] = {}

    def create(self, task_id: str, doc_id: str = "") -> TaskProgress:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                task = TaskProgress(task_id=task_id, doc_id=doc_id)
                self._tasks[task_id] = task
            elif doc_id:
                task.doc_id = doc_id
            return task

    def get(self, task_id: str) -> Optional[TaskProgress]:
        with self._lock:
            return self._tasks.get(task_id)

    def snapshot(self, task_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(task_id)
            return task.to_dict() if task else None

    def list_snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [task.to_dict() for task in self._tasks.values()]

    def start(self, task_id: str, doc_id: str = "") -> None:
        """任务由 pending 进入 processing。"""
        with self._lock:
            task = self.create(task_id, doc_id)
            task.status = "processing"
            task.stage = ImportStage.UPLOADED.value
            task.progress = STAGE_BASE_PROGRESS[ImportStage.UPLOADED.value]
            task.started_at = task.started_at or utc_now()
            task.error_message = None
            task.updated_at = utc_now()

    def set_stage(self, task_id: str, stage: str, progress: int | None = None) -> None:
        with self._lock:
            task = self.create(task_id)
            task.stage = stage
            task.progress = _clip_progress(
                STAGE_BASE_PROGRESS.get(stage, task.progress) if progress is None else progress
            )
            task.updated_at = utc_now()

    def update_progress(self, task_id: str, progress: int, stage: str | None = None) -> None:
        with self._lock:
            task = self.create(task_id)
            if stage:
                task.stage = stage
            # 进度不允许倒退，避免轮询时前端进度条跳动
            task.progress = max(task.progress, _clip_progress(progress))
            task.updated_at = utc_now()

    def start_node(self, task_id: str, node: str, before: dict[str, Any] | None = None) -> None:
        with self._lock:
            task = self.create(task_id)
            stage = NODE_STAGES.get(node, (task.stage, task.progress))[0]
            change = NodeChange(node=node, stage=stage, status="pending",
                                before=dict(before or {}))
            change._started_ts = time.time()
            task.node_changes.append(change)
            self._node_started[(task_id, node)] = len(task.node_changes) - 1
            task.stage = stage
            task.updated_at = utc_now()

    def _current_change(self, task_id: str, node: str) -> Optional[NodeChange]:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        index = self._node_started.get((task_id, node))
        if index is None or index >= len(task.node_changes):
            return None
        return task.node_changes[index]

    def finish_node(self, task_id: str, node: str, after: dict[str, Any] | None = None,
                    message: str = "", progress: int | None = None) -> None:
        with self._lock:
            change = self._current_change(task_id, node)
            if change is None:
                return
            change.finished_at = utc_now()
            if change._started_ts:
                change.duration_ms = max(0, int((time.time() - change._started_ts) * 1000))
            else:
                started = datetime.fromisoformat(change.started_at.replace("Z", "+00:00"))
                change.duration_ms = max(0, int((datetime.now(timezone.utc) - started).total_seconds() * 1000))
            change.after = dict(after or {})
            change.message = message
            change.status = "success"

            task = self._tasks[task_id]
            task.stage_durations[node] = change.duration_ms
            if progress is not None:
                self.update_progress(task_id, progress, change.stage)
            task.updated_at = utc_now()

    def skip_node(self, task_id: str, node: str, reason: str = "") -> None:
        with self._lock:
            change = self._current_change(task_id, node)
            if change is None:
                return
            change.status = "skipped"
            change.finished_at = utc_now()
            change.message = reason
            change.after = dict(change.before)
            task = self._tasks[task_id]
            task.updated_at = utc_now()

    def fail_node(self, task_id: str, node: str, error: str) -> None:
        with self._lock:
            change = self._current_change(task_id, node)
            if change is not None:
                change.status = "failed"
                change.finished_at = utc_now()
                change.message = error
            self.fail(task_id, f"[{node}] {error}")

    def fail(self, task_id: str, error: str) -> None:
        with self._lock:
            task = self.create(task_id)
            task.status = "failed"
            task.error_message = error
            task.finished_at = utc_now()
            task.updated_at = utc_now()

    def succeed(self, task_id: str) -> None:
        with self._lock:
            task = self.create(task_id)
            task.status = "success"
            task.stage = ImportStage.DONE.value
            task.progress = 100
            task.error_message = None
            task.finished_at = utc_now()
            task.updated_at = utc_now()

    def update_counts(self, task_id: str, **counts: int) -> None:
        with self._lock:
            task = self.create(task_id)
            for key in ("chunk_count", "image_count", "page_count"):
                if key in counts and counts[key] is not None:
                    setattr(task, key, int(counts[key]))
            task.updated_at = utc_now()


_default_store = ProgressStore()
_store: ProgressStore = _default_store


def get_progress_store() -> ProgressStore:
    """获取当前注册的事件存储。"""
    return _store


def set_progress_store(store: ProgressStore) -> None:
    """替换进度存储实现（例如接入 MongoDB 持久化）。"""
    global _store
    if store is None:
        raise ValueError("progress store 不能为 None")
    _store = store
