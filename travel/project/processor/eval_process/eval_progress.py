"""评估任务的阶段进度、节点变更与成本追踪。

设计对齐 import_process/progress.py 与 query_process/query_progress.py：
1. 看板阶段 dataset → rag → metrics → report → done；
2. 每个节点记录 before/after 快照、耗时、状态，肉眼可见“每个节点改了什么”；
3. 额外记录 usage（token）与 cost（金额），供前端成本监控；
4. 默认内存实现，可用 set_eval_progress_store 替换为 MongoDB。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import time
from threading import RLock
from typing import Any, Optional

EVAL_STAGES: tuple[str, ...] = ("dataset", "rag", "metrics", "report", "done")

# 图节点 -> (阶段, 完成后的进度)
NODE_STAGES: dict[str, tuple[str, int]] = {
    "dataset_load_node": ("dataset", 10),
    "rag_run_node": ("rag", 70),
    "metrics_calc_node": ("metrics", 92),
    "report_node": ("report", 100),
}

RUN_STATUS = {"pending", "running", "canceling", "success", "failed", "canceled"}
NODE_STATUS = {"pending", "success", "skipped", "failed"}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def cost_of(usage: dict[str, Any], price_in: float, price_out: float) -> float:
    """按 token 用量计算金额（元）。"""
    if not usage:
        return 0.0
    p = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    c = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return round(p / 1_000_000 * price_in + c / 1_000_000 * price_out, 6)


@dataclass
class EvalNodeChange:
    node: str
    stage: str
    status: str = "pending"
    started_at: str = field(default_factory=utc_now)
    finished_at: Optional[str] = None
    duration_ms: int = 0
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    cost: float = 0.0
    _started_ts: float = field(default=0.0, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("_started_ts", None)
        return data


@dataclass
class EvalRunProgress:
    run_id: str
    status: str = "pending"
    stage: str = "dataset"
    progress: int = 0
    finished_cases: int = 0
    total_cases: int = 0
    failed_case_count: int = 0
    aggregates: Optional[dict[str, Any]] = None
    usage: dict[str, int] = field(default_factory=dict)
    cost: float = 0.0
    currency: str = "CNY"
    latency_ms: int = 0
    metric_engine: str = ""
    trace_summary: dict[str, Any] = field(default_factory=dict)
    node_changes: list[EvalNodeChange] = field(default_factory=list)
    error_message: Optional[str] = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["node_changes"] = [
            item.to_dict() if isinstance(item, EvalNodeChange) else item
            for item in self.node_changes
        ]
        return data


class EvalProgressStore:
    """线程安全的评估进度存储。"""

    def __init__(self, price_in: float = 0.3, price_out: float = 0.6, currency: str = "CNY"):
        self._runs: dict[str, EvalRunProgress] = {}
        self._started: dict[tuple[str, str], int] = {}
        self._price_in = price_in
        self._price_out = price_out
        self._currency = currency
        self._lock = RLock()

    # ---------------- 基础 ----------------
    def create(self, run_id: str, total_cases: int = 0,
               price_in: Optional[float] = None, price_out: Optional[float] = None) -> EvalRunProgress:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                run = EvalRunProgress(run_id=run_id, total_cases=total_cases)
                self._runs[run_id] = run
            if total_cases:
                run.total_cases = total_cases
            return run

    def start(self, run_id: str, total_cases: int = 0, **fields: Any) -> None:
        with self._lock:
            run = self.create(run_id, total_cases)
            run.status = "running"
            run.stage = "dataset"
            run.started_at = run.started_at or utc_now()
            run.updated_at = utc_now()
            for key, value in fields.items():
                if hasattr(run, key):
                    setattr(run, key, value)

    def get(self, run_id: str) -> Optional[EvalRunProgress]:
        with self._lock:
            return self._runs.get(run_id)

    def snapshot(self, run_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            run = self._runs.get(run_id)
            return run.to_dict() if run else None

    def list_snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [r.to_dict() for r in self._runs.values()]

    def set_prices(self, price_in: float, price_out: float) -> None:
        self._price_in, self._price_out = price_in, price_out

    # ---------------- 阶段与进度 ----------------
    def set_stage(self, run_id: str, stage: str, progress: Optional[int] = None) -> None:
        with self._lock:
            run = self.create(run_id)
            if stage in EVAL_STAGES:
                run.stage = stage
            if progress is not None:
                run.progress = max(run.progress, int(progress))
            run.updated_at = utc_now()

    def update_progress(self, run_id: str, progress: int, stage: Optional[str] = None) -> None:
        with self._lock:
            run = self.create(run_id)
            run.progress = max(run.progress, min(100, int(progress)))
            if stage and stage in EVAL_STAGES:
                run.stage = stage
            run.updated_at = utc_now()

    def update_counts(self, run_id: str, finished_cases: int,
                      total_cases: Optional[int] = None,
                      failed_case_count: Optional[int] = None,
                      progress: Optional[int] = None) -> None:
        with self._lock:
            run = self.create(run_id)
            run.finished_cases = max(run.finished_cases, int(finished_cases))
            if total_cases is not None:
                run.total_cases = int(total_cases)
            if failed_case_count is not None:
                run.failed_case_count = int(failed_case_count)
            if progress is not None:
                run.progress = max(run.progress, min(100, int(progress)))
            run.updated_at = utc_now()

    def update_task(self, run_id: str, **fields: Any) -> None:
        with self._lock:
            run = self.create(run_id)
            for key, value in fields.items():
                if hasattr(run, key):
                    setattr(run, key, value)
            run.updated_at = utc_now()

    # ---------------- 节点变更 ----------------
    def _current(self, run_id: str, node: str) -> Optional[EvalNodeChange]:
        index = self._started.get((run_id, node))
        if index is None:
            return None
        run = self._runs.get(run_id)
        if run is None or index >= len(run.node_changes):
            return None
        return run.node_changes[index]

    def start_node(self, run_id: str, node: str, before: Optional[dict[str, Any]] = None) -> None:
        with self._lock:
            run = self.create(run_id)
            stage, prog = NODE_STAGES.get(node, (run.stage, run.progress))
            change = EvalNodeChange(
                node=node, stage=stage, status="pending",
                before=dict(before or {}),
            )
            change._started_ts = time.time()
            run.node_changes.append(change)
            self._started[(run_id, node)] = len(run.node_changes) - 1
            run.stage = stage
            run.progress = max(run.progress, prog - 5)
            run.updated_at = utc_now()

    def finish_node(self, run_id: str, node: str, after: Optional[dict[str, Any]] = None,
                    message: str = "", usage: Optional[dict[str, int]] = None,
                    progress: Optional[int] = None) -> None:
        with self._lock:
            change = self._current(run_id, node)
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
            if usage:
                change.usage = dict(usage)
                change.cost = cost_of(usage, self._price_in, self._price_out)
            run = self._runs[run_id]
            if progress is None:
                progress = NODE_STAGES.get(node, (run.stage, run.progress))[1]
            run.progress = max(run.progress, int(progress))
            run.updated_at = utc_now()

    def skip_node(self, run_id: str, node: str, reason: str = "") -> None:
        with self._lock:
            change = self._current(run_id, node)
            if change is None:
                return
            change.status = "skipped"
            change.finished_at = utc_now()
            change.after = dict(change.before)
            change.message = reason
            self._runs[run_id].updated_at = utc_now()

    def fail_node(self, run_id: str, node: str, error: str) -> None:
        with self._lock:
            change = self._current(run_id, node)
            if change is not None:
                change.status = "failed"
                change.finished_at = utc_now()
                change.message = error
                if change._started_ts:
                    change.duration_ms = max(0, int((time.time() - change._started_ts) * 1000))
            run = self.create(run_id)
            run.error_message = error
            run.updated_at = utc_now()

    # ---------------- 终态 ----------------
    def succeed(self, run_id: str, **fields: Any) -> None:
        with self._lock:
            run = self.create(run_id)
            run.status = "success"
            run.stage = "done"
            run.progress = 100
            for key, value in fields.items():
                if hasattr(run, key):
                    setattr(run, key, value)
            run.finished_at = utc_now()
            run.updated_at = utc_now()

    def fail(self, run_id: str, error: str, status: str = "failed") -> None:
        with self._lock:
            run = self.create(run_id)
            run.status = status
            run.error_message = error
            run.finished_at = utc_now()
            run.updated_at = utc_now()

    def canceling(self, run_id: str) -> None:
        with self._lock:
            run = self.create(run_id)
            if run.status in {"pending", "running"}:
                run.status = "canceling"
            run.updated_at = utc_now()

    def is_canceling(self, run_id: str) -> bool:
        run = self.get(run_id)
        return bool(run and run.status == "canceling")


_default_store = EvalProgressStore()
_store: EvalProgressStore = _default_store


def get_eval_progress_store() -> EvalProgressStore:
    return _store


def set_eval_progress_store(store: EvalProgressStore) -> None:
    global _store
    if store is None:
        raise ValueError("EvalProgressStore 不能为 None")
    _store = store
