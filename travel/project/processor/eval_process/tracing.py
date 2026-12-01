"""链路追踪与成本监控（Langfuse + 本地降级）。

能力：
1. 每个 run 一个 Langfuse trace，逐题一个 span，记录各节点耗时；
2. 每次 LLM 调用记录 token usage 与换算后的金额（cost_details）；
3. 未配置 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY 时自动降级为
   进程内追踪（TraceRecorder），保留完整树结构供 API 返回与前端展示；
4. RAGAS 的 LLM 调用也统计 token（通过 TokenMeter 手动累加）。

所有追踪调用均为「尽力而为」，绝不因追踪失败阻断评估主流程。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from processor.eval_process.config import EvalConfig, get_config
from processor.eval_process.eval_progress import cost_of


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def merge_usage(target: dict[str, int], addition: Optional[dict[str, Any]]) -> dict[str, int]:
    """累加 token 用量字典。"""
    if not addition:
        return target
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = addition.get(key)
        if value is None and key == "prompt_tokens":
            value = addition.get("input_tokens")
        if value is None and key == "completion_tokens":
            value = addition.get("output_tokens")
        try:
            target[key] = int(target.get(key, 0)) + int(value or 0)
        except (TypeError, ValueError):
            pass
    if "total_tokens" not in target:
        target["total_tokens"] = target.get("prompt_tokens", 0) + target.get("completion_tokens", 0)
    return target


class TokenMeter:
    """线程安全的 token/成本累加器。"""

    def __init__(self, price_in: float, price_out: float, currency: str = "CNY"):
        self._usage: dict[str, int] = {}
        self._by_call: list[dict[str, Any]] = []
        self._price_in = price_in
        self._price_out = price_out
        self.currency = currency
        self._lock = threading.Lock()

    def add(self, model: str, usage: Optional[dict[str, Any]], label: str = "") -> None:
        if not usage:
            return
        with self._lock:
            merge_usage(self._usage, usage)
            self._by_call.append({
                "model": model,
                "label": label,
                "usage": dict(usage),
                "cost": cost_of(usage, self._price_in, self._price_out),
                "at": utc_now(),
            })

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            usage = dict(self._usage)
            return {
                "usage": usage,
                "cost": cost_of(usage, self._price_in, self._price_out),
                "currency": self.currency,
                "calls": list(self._by_call),
                "call_count": len(self._by_call),
            }


@dataclass
class TraceNode:
    id: str
    name: str
    kind: str = "span"
    parent_id: Optional[str] = None
    started_at: str = field(default_factory=utc_now)
    finished_at: Optional[str] = None
    duration_ms: int = 0
    input: Any = None
    output: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=dict)
    cost: float = 0.0
    model: str = ""


class TraceRecorder:
    """进程内追踪树（Langfuse 不可用时的降级实现）。"""

    def __init__(self, trace_id: str, name: str, metadata: Optional[dict[str, Any]] = None):
        self.trace_id = trace_id
        self.name = name
        self.metadata = metadata or {}
        self.started_at = utc_now()
        self._start = time.time()
        self.nodes: list[TraceNode] = []
        self._stack: list[str] = []
        self._lock = threading.Lock()

    def _new_node(self, name: str, kind: str, input: Any = None,
                  metadata: Optional[dict[str, Any]] = None, model: str = "") -> TraceNode:
        node = TraceNode(
            id=uuid.uuid4().hex,
            name=name,
            kind=kind,
            parent_id=self._stack[-1] if self._stack else None,
            input=input,
            metadata=metadata or {},
            model=model,
        )
        with self._lock:
            self.nodes.append(node)
        return node

    def add_node(self, name: str, kind: str = "span", input: Any = None,
                 output: Any = None, metadata: Optional[dict[str, Any]] = None,
                 model: str = "", usage: Optional[dict[str, Any]] = None,
                 cost: float = 0.0, duration_ms: int = 0) -> TraceNode:
        node = self._new_node(name, kind, input, metadata, model)
        node.output = output
        node.duration_ms = duration_ms
        node.finished_at = utc_now()
        if usage:
            merge_usage(node.usage, usage)
        node.cost = cost
        return node

    def start_span(self, name: str, kind: str = "span", input: Any = None,
                   metadata: Optional[dict[str, Any]] = None, model: str = "") -> TraceNode:
        node = self._new_node(name, kind, input, metadata, model)
        node._started_ts = time.time()  # type: ignore[attr-defined]
        self._stack.append(node.id)
        return node

    def end_span(self, node: TraceNode, output: Any = None,
                 usage: Optional[dict[str, Any]] = None, cost: float = 0.0) -> None:
        started = getattr(node, "_started_ts", None)
        node.duration_ms = max(0, int((time.time() - started) * 1000)) if started else node.duration_ms
        node.finished_at = utc_now()
        node.output = output
        if usage:
            merge_usage(node.usage, usage)
        node.cost = cost
        if self._stack and self._stack[-1] == node.id:
            self._stack.pop()

    def score(self, name: str, value: float, comment: str = "") -> None:
        with self._lock:
            self.nodes.append(TraceNode(
                id=uuid.uuid4().hex, name=f"score:{name}", kind="score",
                output=value, metadata={"comment": comment},
            ))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            nodes = []
            for node in self.nodes:
                data = {
                    "id": node.id, "name": node.name, "kind": node.kind,
                    "parent_id": node.parent_id, "started_at": node.started_at,
                    "finished_at": node.finished_at, "duration_ms": node.duration_ms,
                    "input": node.input, "output": node.output,
                    "metadata": node.metadata, "usage": node.usage,
                    "cost": node.cost, "model": node.model,
                }
                nodes.append(data)
            total_usage: dict[str, int] = {}
            total_cost = 0.0
            for node in self.nodes:
                merge_usage(total_usage, node.usage)
                total_cost += float(node.cost or 0.0)
            return {
                "trace_id": self.trace_id,
                "name": self.name,
                "backend": "local",
                "started_at": self.started_at,
                "duration_ms": max(0, int((time.time() - self._start) * 1000)),
                "node_count": len(nodes),
                "nodes": nodes,
                "usage": total_usage,
                "cost": round(total_cost, 6),
            }


class LangfuseTraceRecorder(TraceRecorder):
    """Langfuse 后端：本地树 + 远端上报（尽力而为）。"""

    def __init__(self, trace_id: str, name: str, config: EvalConfig,
                 metadata: Optional[dict[str, Any]] = None):
        super().__init__(trace_id, name, metadata)
        self.backend = "langfuse"
        self._client: Any = None
        try:
            from langfuse import Langfuse

            self._client = Langfuse(
                public_key=config.langfuse_public_key,
                secret_key=config.langfuse_secret_key,
                host=config.langfuse_host,
                tracing_enabled=True,
            )
            # Langfuse 5.x 用 update_current_trace 关联自定义 trace id
            self._client.update_current_trace(
                name=name, metadata=metadata or {},
            )
        except Exception as exc:  # pragma: no cover - 远端不可用时静默降级
            self.backend = "local"
            self._client = None
            self._init_error = str(exc)

    def add_node(self, *args: Any, **kwargs: Any) -> TraceNode:
        node = super().add_node(*args, **kwargs)
        self._report(node, generation=(kwargs.get("kind") in {"generation", "embedding"}))
        return node

    def end_span(self, node: TraceNode, output: Any = None,
                 usage: Optional[dict[str, Any]] = None, cost: float = 0.0) -> None:
        super().end_span(node, output, usage, cost)
        self._report(node, generation=(node.kind in {"generation", "embedding"}))

    def _report(self, node: TraceNode, generation: bool = False) -> None:
        if self._client is None:
            return
        try:
            as_type = "generation" if generation else node.kind
            with self._client.start_as_current_observation(
                name=node.name,
                as_type=as_type if as_type in {"generation", "embedding", "span", "retriever", "evaluator"} else "span",
                input=node.input,
                output=node.output,
                metadata=node.metadata,
                model=node.model or None,
                usage_details={k: int(v) for k, v in node.usage.items() if isinstance(v, (int, float))} or None,
                cost_details={"input": node.cost, "output": 0.0} if node.cost else None,
            ):
                pass
        except Exception:  # pragma: no cover - 追踪绝不影响主流程
            pass

    def score(self, name: str, value: float, comment: str = "") -> None:
        super().score(name, value, comment)
        if self._client is None:
            return
        try:
            self._client.update_current_trace(metadata={f"score_{name}": value})
        except Exception:
            pass

    def snapshot(self) -> dict[str, Any]:
        data = super().snapshot()
        data["backend"] = self.backend
        if self._client is not None:
            try:
                self._client.flush()
            except Exception:
                pass
        return data


def create_recorder(run_id: str, name: str, config: Optional[EvalConfig] = None,
                    metadata: Optional[dict[str, Any]] = None) -> TraceRecorder:
    cfg = config or get_config()
    enabled = cfg.langfuse_enabled and bool(cfg.langfuse_public_key and cfg.langfuse_secret_key)
    if enabled:
        return LangfuseTraceRecorder(run_id, name, cfg, metadata)
    return TraceRecorder(run_id, name, metadata)


def estimate_tokens(text: str) -> int:
    """粗略 token 估算（中文约 1.5 字/token，英文约 4 字符/token）。"""
    if not text:
        return 0
    chinese = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - chinese
    return int(chinese / 1.5 + other / 4) + 1


def usage_from_text(prompt: str, completion: str) -> dict[str, int]:
    p, c = estimate_tokens(prompt), estimate_tokens(completion)
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}


# ---------------- 全局追踪器 registry（供 API 返回） ----------------
_recorders: dict[str, TraceRecorder] = {}
_lock = threading.Lock()


def register_recorder(run_id: str, recorder: TraceRecorder) -> None:
    with _lock:
        _recorders[run_id] = recorder


def get_recorder(run_id: str) -> Optional[TraceRecorder]:
    with _lock:
        return _recorders.get(run_id)


def unregister_recorder(run_id: str) -> None:
    with _lock:
        _recorders.pop(run_id, None)
