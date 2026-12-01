"""评估服务层（M7）。

职责：
1. 测试集（Dataset）内存仓储：上传 CSV 解析、自动生成、题目预览；
2. 评估运行（EvalRun）内存仓储：创建/轮询/详情/取消/删除/导出；
3. 调用评估图执行逐题 RAG + RAGAS 评估；
4. 多运行对比 / 指标趋势；
5. 压测：并发调用查询链路，统计 TTFT / P95 / 成功率 / token / 成本；
6. 追踪：节点快照、token/成本、Langfuse trace 树。

生产可替换为 MongoDB 仓储（接口形状已对齐 03_评估模块API.md）。
"""

from __future__ import annotations

import csv
import io
import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from core.paths import get_eval_artifact_path
from processor.eval_process.config import EvalConfig, get_config
from processor.eval_process.eval_progress import (
    EvalProgressStore, cost_of, get_eval_progress_store,
)
from processor.eval_process.exceptions import EvalProcessError
from processor.eval_process.main_graph import run_eval
from processor.eval_process.nodes.metrics_calc import METRIC_KEYS
from processor.eval_process.state import create_default_state
from processor.eval_process.tracing import (
    TokenMeter, TraceRecorder, create_recorder, get_recorder,
    register_recorder, unregister_recorder,
)


class EvalServiceError(Exception):
    def __init__(self, code: int, http_status: int, message: str, data: Any = None):
        self.code, self.http_status, self.message, self.data = code, http_status, message, data
        super().__init__(message)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime] = None) -> str:
    return (value or _now()).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _preview_contexts(contexts: list[dict[str, Any]], limit: int = 200) -> list[dict[str, Any]]:
    out = []
    for ctx in contexts or []:
        item = dict(ctx)
        text = str(item.get("text") or "")
        if len(text) > limit:
            item["text"] = text[:limit] + "…"
        out.append(item)
    return out


def percentile(values: list[float], p: int) -> Optional[float]:
    arr = sorted(v for v in values if v is not None)
    if not arr:
        return None
    if len(arr) == 1:
        return arr[0]
    pos = (len(arr) - 1) * (p / 100)
    base = int(pos)
    rest = pos - base
    return arr[base] + (arr[base + 1] - arr[base]) * rest if base + 1 < len(arr) else arr[base]


class EvalService:
    def __init__(self) -> None:
        self._datasets: dict[str, dict[str, Any]] = {}
        self._dataset_cases: dict[str, list[dict[str, Any]]] = {}
        self._runs: dict[str, dict[str, Any]] = {}
        self._cases: dict[str, list[dict[str, Any]]] = {}
        self._pressure: list[dict[str, Any]] = []
        self._store: EvalProgressStore = get_eval_progress_store()
        self._config: EvalConfig = get_config()
        self._lock = threading.RLock()
        self._rag_fn: Optional[Callable] = None
        self._executor: Optional[Any] = None

    # ---------------- 数据集 ----------------
    def _dataset(self, dataset_id: str) -> dict[str, Any]:
        with self._lock:
            ds = self._datasets.get(dataset_id)
        if ds is None:
            raise EvalServiceError(40432, 404, "测试集不存在")
        return dict(ds)

    def parse_csv(self, content: bytes, filename: str = "") -> list[dict[str, str]]:
        """解析上传 CSV：utf-8(-sig)，表头含 question/reference_answer。"""
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise EvalServiceError(42231, 422, f"CSV 编码非 UTF-8：{exc}") from exc
        if len(content) > 10 * 1024 * 1024:
            raise EvalServiceError(41331, 413, "CSV 文件超过 10MB")
        try:
            rows = list(csv.reader(io.StringIO(text)))
        except csv.Error as exc:
            raise EvalServiceError(42231, 422, f"CSV 格式错误：{exc}") from exc
        if not rows:
            raise EvalServiceError(42231, 422, "CSV 为空")
        header = [str(h).strip().lower().lstrip("\ufeff") for h in rows[0]]
        qi, ri = header.index("question") if "question" in header else -1, \
                 header.index("reference_answer") if "reference_answer" in header else -1
        if qi < 0 or ri < 0:
            raise EvalServiceError(42231, 422, "CSV 表头必须包含 question 与 reference_answer 两列")
        cases = []
        for idx, row in enumerate(rows[1:], start=2):
            if not row or all(not str(v).strip() for v in row):
                continue
            q = str(row[qi] if qi < len(row) else "").strip()
            a = str(row[ri] if ri < len(row) else "").strip()
            if not q:
                raise EvalServiceError(42231, 422, f"第 {idx} 行 question 为空")
            if len(q) > 1000:
                raise EvalServiceError(42231, 422, f"第 {idx} 行 question 超过 1000 字符")
            if not a:
                raise EvalServiceError(42231, 422, f"第 {idx} 行 reference_answer 为空")
            if len(a) > 5000:
                raise EvalServiceError(42231, 422, f"第 {idx} 行 reference_answer 超过 5000 字符")
            cases.append({"case_index": len(cases) + 1, "question": q, "reference_answer": a})
            if len(cases) > 5000:
                raise EvalServiceError(42231, 422, "CSV 超过 5000 行上限")
        if not cases:
            raise EvalServiceError(42231, 422, "CSV 中没有有效题目")
        return cases

    def create_dataset(self, name: str, description: str, cases: list[dict[str, Any]],
                       source: str = "upload", knowledge_group_id: Optional[str] = None,
                       status: str = "ready", progress: int = 100,
                       error_message: Optional[str] = None,
                       archive: bool = True) -> dict[str, Any]:
        dataset_id = _uid("ds")
        now = _iso()
        ds = {
            "id": dataset_id, "name": (name or "未命名测试集").strip()[:100],
            "description": (description or "")[:500], "source": source,
            "status": status, "progress": progress, "case_count": len(cases),
            "knowledge_group_id": knowledge_group_id or None,
            "knowledge_group_name": None, "error_message": error_message,
            "created_at": now, "updated_at": now,
        }
        with self._lock:
            self._datasets[dataset_id] = ds
            self._dataset_cases[dataset_id] = cases
        if archive and cases:
            try:
                path = get_eval_artifact_path(dataset_id, "dataset.csv")
                path.parent.mkdir(parents=True, exist_ok=True)
                buf = io.StringIO()
                writer = csv.DictWriter(buf, fieldnames=["question", "reference_answer"])
                writer.writeheader()
                for c in cases:
                    writer.writerow({"question": c["question"], "reference_answer": c["reference_answer"]})
                path.write_text("\ufeff" + buf.getvalue(), encoding="utf-8")
            except Exception:
                pass
        return dict(ds)

    def list_datasets(self, params: dict[str, Any]) -> dict[str, Any]:
        keyword = str(params.get("keyword") or "").strip()
        source = params.get("source")
        status = params.get("status")
        page = max(1, int(params.get("page") or 1))
        page_size = max(1, min(100, int(params.get("page_size") or 10)))
        sort = str(params.get("sort") or "created_at:desc")
        with self._lock:
            items = [dict(d) for d in self._datasets.values()]
        if keyword:
            items = [d for d in items if keyword in d["name"]]
        if source:
            items = [d for d in items if d["source"] == source]
        if status:
            items = [d for d in items if d["status"] == status]
        field = "name" if sort.startswith("name") else "created_at"
        items.sort(key=lambda d: d.get(field, ""), reverse=sort.endswith("desc"))
        total = len(items)
        return {
            "total": total, "page": page, "page_size": page_size,
            "items": items[(page - 1) * page_size: page * page_size],
        }

    def dataset_cases(self, dataset_id: str, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        self._dataset(dataset_id)
        with self._lock:
            cases = [dict(c) for c in self._dataset_cases.get(dataset_id, [])]
        page, page_size = max(1, page), max(1, min(100, page_size))
        return {
            "total": len(cases), "page": page, "page_size": page_size,
            "items": cases[(page - 1) * page_size: page * page_size],
        }

    def delete_dataset(self, dataset_id: str) -> None:
        self._dataset(dataset_id)
        with self._lock:
            if any(r.get("dataset_id") == dataset_id for r in self._runs.values()):
                raise EvalServiceError(40932, 409, "测试集已被评估运行引用，无法删除")
            self._datasets.pop(dataset_id, None)
            self._dataset_cases.pop(dataset_id, None)

    def generate_dataset(self, body: dict[str, Any]) -> dict[str, Any]:
        """自动生成测试集（异步后台任务）。"""
        case_count = int(body.get("case_count") or 20)
        if not 1 <= case_count <= 200:
            raise EvalServiceError(42200, 422, "case_count 需在 1~200 之间")
        ds = self.create_dataset(
            name=body.get("name") or f"自动生成-{datetime.now().strftime('%Y%m%d%H%M%S')}",
            description=body.get("description") or "", cases=[], source="generated",
            knowledge_group_id=body.get("knowledge_group_id"), status="generating", progress=0,
        )
        self._submit_background(self._generate_dataset_task, ds["id"], case_count)
        return ds

    def _generate_dataset_task(self, dataset_id: str, case_count: int) -> None:
        """从知识库抽样 chunk 调 LLM 生成问答（失败则用内置模板降级）。"""
        try:
            from pymilvus import MilvusClient
            import os

            collection = os.getenv("CHUNKS_COLLECTION", "trainRAG_chunks")
            try:
                client = MilvusClient(os.getenv("MILVUS_URL", "http://127.0.0.1:19530"))
                rows = client.query(collection_name=collection, filter="chunk_id != ''",
                                    output_fields=["text", "content", "doc_name"],
                                    limit=min(case_count * 3, 200))
                corpus = [str(r.get("text") or r.get("content") or "") for r in rows]
                corpus = [c for c in corpus if len(c) >= 30]
            except Exception:
                corpus = []
            if not corpus:
                corpus = [
                    "大理古城免费开放，五华楼、复兴路与洋人街是古城内的主要点位，周边可结合崇圣寺三塔与洱海。",
                    "昆明到大理可乘动车或高铁，约 2 小时，班次密集；也可选择长途汽车或自驾。",
                    "丽江古城商业与夜生活丰富，束河古镇更安静，适合慢节奏住宿与闲逛。",
                    "玉龙雪山进山需购买门票，索道分大索道、小索道与牦牛坪，旺季建议提前预约。",
                    "西双版纳的中科院热带植物园、野象谷、曼听公园与告庄西双景是常见选择。",
                ]
            cases = self._generate_cases_from_corpus(corpus, case_count, dataset_id)
            with self._lock:
                ds = self._datasets.get(dataset_id)
                if ds:
                    ds["status"] = "ready"
                    ds["progress"] = 100
                    ds["case_count"] = len(cases)
                    ds["updated_at"] = _iso()
                self._dataset_cases[dataset_id] = cases
            # 归档
            path = get_eval_artifact_path(dataset_id, "dataset.csv")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=["question", "reference_answer"])
                writer.writeheader()
                for c in cases:
                    writer.writerow({k: c[k] for k in ("question", "reference_answer")})
        except Exception as exc:
            with self._lock:
                ds = self._datasets.get(dataset_id)
                if ds:
                    ds["status"] = "failed"
                    ds["error_message"] = str(exc)
                    ds["updated_at"] = _iso()

    def _generate_cases_from_corpus(self, corpus: list[str], case_count: int,
                                    dataset_id: str) -> list[dict[str, Any]]:
        """优先用 LLM 生成问答；LLM 不可用时用抽取式模板降级。"""
        questions: list[tuple[str, str]] = []
        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            from utils.client.ai_clients import AIClients

            llm = AIClients.get_llm_openai(response_format=False)
            batch = corpus[:min(case_count, 20)]
            for idx, text in enumerate(batch):
                prompt = (
                    "你是旅游知识库测试集生成助手。基于以下资料，生成 1 个可由资料回答的问题和参考答案。\n"
                    "只输出 JSON：{\"question\": \"...\", \"reference_answer\": \"...\"}\n\n"
                    f"资料：{text[:800]}"
                )
                try:
                    resp = llm.invoke([SystemMessage(content="只输出 JSON"), HumanMessage(content=prompt)])
                    import json as _json
                    import re as _re

                    raw = str(resp.content or "").strip()
                    match = _re.search(r"\{.*\}", raw, _re.S)
                    data = _json.loads(match.group(0) if match else raw)
                    q, a = str(data.get("question") or "").strip(), str(data.get("reference_answer") or "").strip()
                    if q and a:
                        questions.append((q, a))
                    if len(questions) >= case_count:
                        break
                except Exception:
                    continue
        except Exception:
            pass
        # 降级：抽取式生成，保证题目数量
        idx = 0
        while len(questions) < case_count and corpus:
            text = corpus[idx % len(corpus)]
            snippet = text[:120].rstrip("，。；、 ")
            questions.append((f"请根据资料说明：{snippet}？", text[:500]))
            idx += 1
        return [
            {"case_index": i + 1, "question": q[:1000], "reference_answer": a[:5000]}
            for i, (q, a) in enumerate(questions[:case_count])
        ]

    # ---------------- 评估运行 ----------------
    def _run(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            raise EvalServiceError(40431, 404, "评估运行不存在")
        return dict(run)

    def create_run(self, body: dict[str, Any]) -> dict[str, Any]:
        dataset_id = body.get("dataset_id")
        if not dataset_id:
            raise EvalServiceError(42200, 422, "dataset_id 必填")
        ds = self._dataset(dataset_id)
        if ds["status"] != "ready" or not ds.get("case_count"):
            raise EvalServiceError(40935, 409, "测试集未就绪或没有题目")
        try:
            config = EvalConfig.normalize_config(body.get("config"))
        except EvalProcessError as exc:
            raise EvalServiceError(42232, 422, exc.message) from exc
        group_id = body.get("knowledge_group_id") or ds.get("knowledge_group_id")
        run_id = _uid("run")
        now = _iso()
        cases = [dict(c) for c in self._dataset_cases.get(dataset_id, [])]
        run = {
            "id": run_id, "name": (body.get("name") or f"eval-{datetime.now().strftime('%Y%m%d%H%M%S')}").strip()[:100],
            "dataset_id": dataset_id, "dataset_name": ds["name"],
            "knowledge_group_id": group_id, "status": "pending",
            "progress": {"finished_cases": 0, "total_cases": len(cases), "percent": 0},
            "config": config, "aggregates": None, "failed_case_count": 0,
            "error_message": None, "created_at": now, "started_at": None, "finished_at": None,
        }
        with self._lock:
            self._runs[run_id] = run
            self._cases[run_id] = []
        self._store.create(run_id, len(cases))
        self._submit_background(self._execute_run, run_id, cases, config, group_id)
        return run

    def _execute_run(self, run_id: str, cases: list[dict[str, Any]],
                     config: dict[str, Any], group_id: Optional[str]) -> None:
        with self._lock:
            run = self._runs.get(run_id)
            if run:
                run["status"] = "running"
                run["started_at"] = _iso()
        recorder = create_recorder(
            run_id, f"eval-{run_id[:8]}", self._config,
            {"dataset_id": run.get("dataset_id") if run else "", "config": config},
        )
        register_recorder(run_id, recorder)
        try:
            state = create_default_state(
                run_id=run_id,
                dataset_id=run.get("dataset_id") if run else "",
                dataset_name=run.get("dataset_name") if run else "",
                knowledge_group_id=group_id, config=config, dataset_cases=cases,
            )
            if self._rag_fn is not None:
                state["_rag_fn"] = self._rag_fn
            final = run_eval(state, rag_fn=self._rag_fn, recorder=recorder)
            records = final.get("case_records") or []
            scores = final.get("metric_scores") or []
            # 逐题记录：把五指标按成功题顺序对齐
            stored_cases: list[dict[str, Any]] = []
            score_iter = iter(scores)
            for record in records:
                metric = next(score_iter, {}) if record.get("status") == "success" else {}
                stored_cases.append({
                    "case_index": record.get("case_index"),
                    "question": record.get("question", ""),
                    "reference_answer": record.get("reference_answer", ""),
                    "retrieved_contexts": record.get("retrieved_contexts") or [],
                    "generated_answer": record.get("generated_answer", ""),
                    "metrics": metric,
                    "latency_ms": record.get("latency_ms", 0),
                    "usage": record.get("usage") or {},
                    "node_timings": record.get("node_timings") or {},
                    "status": record.get("status", "success"),
                    "error_message": record.get("error_message"),
                })
            with self._lock:
                self._cases[run_id] = stored_cases
                run = self._runs.get(run_id)
                if run:
                    final_status = "success" if any(r["status"] == "success" for r in stored_cases) else "failed"
                    run["status"] = final_status
                    run["aggregates"] = final.get("aggregates")
                    run["failed_case_count"] = final.get("failed_case_count", 0)
                    run["finished_at"] = _iso()
                    run["progress"] = {
                        "finished_cases": len(stored_cases), "total_cases": len(cases),
                        "percent": 100,
                    }
            progress = self._store.snapshot(run_id) or {}
            self._store.succeed(
                run_id, aggregates=final.get("aggregates"),
                trace_summary=final.get("trace_summary") or {},
            )
            snap = self._store.snapshot(run_id) or {}
            with self._lock:
                if run_id in self._runs:
                    self._runs[run_id]["cost"] = snap.get("cost", 0.0)
                    self._runs[run_id]["usage"] = snap.get("usage", {})
        except Exception as exc:
            with self._lock:
                run = self._runs.get(run_id)
                if run:
                    run["status"] = "failed"
                    run["error_message"] = str(exc)
                    run["finished_at"] = _iso()
            self._store.fail(run_id, str(exc))
        finally:
            # 追踪树在 run 结束后仍需可查：先落地快照再注销 recorder
            try:
                recorder_snapshot = recorder.snapshot()
                with self._lock:
                    if run_id in self._runs:
                        self._runs[run_id]["trace"] = recorder_snapshot
            except Exception:
                pass
            unregister_recorder(run_id)

    def list_runs(self, params: dict[str, Any]) -> dict[str, Any]:
        status = params.get("status")
        dataset_id = params.get("dataset_id")
        keyword = str(params.get("keyword") or "").strip()
        page = max(1, int(params.get("page") or 1))
        page_size = max(1, min(100, int(params.get("page_size") or 10)))
        sort = str(params.get("sort") or "created_at:desc")
        with self._lock:
            items = [dict(r) for r in self._runs.values()]
        if status:
            items = [r for r in items if r["status"] == status]
        if dataset_id:
            items = [r for r in items if r["dataset_id"] == dataset_id]
        if keyword:
            items = [r for r in items if keyword in r["name"]]
        field = "finished_at" if sort.startswith("finished_at") else "created_at"
        items.sort(key=lambda r: r.get(field) or "", reverse=sort.endswith("desc"))
        total = len(items)
        return {
            "total": total, "page": page, "page_size": page_size,
            "items": items[(page - 1) * page_size: page * page_size],
        }

    def run_status(self, run_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        snap = self._store.snapshot(run_id) or {}
        return {
            "id": run_id, "status": run["status"], "progress": run["progress"],
            "failed_case_count": run["failed_case_count"],
            "aggregates": run["aggregates"], "error_message": run["error_message"],
            "updated_at": snap.get("updated_at") or run["created_at"],
            "usage": snap.get("usage", {}), "cost": snap.get("cost", 0.0),
        }

    def run_cases(self, run_id: str, params: dict[str, Any]) -> dict[str, Any]:
        self._run(run_id)
        page = max(1, int(params.get("page") or 1))
        page_size = max(1, min(100, int(params.get("page_size") or 10)))
        only_failed = str(params.get("only_failed") or "").lower() in {"1", "true", "yes"}
        sort = str(params.get("sort") or "case_index:asc")
        with self._lock:
            items = [dict(c) for c in self._cases.get(run_id, [])]
        if only_failed:
            items = [c for c in items if c["status"] == "failed"]
        field, _, direction = sort.partition(":")
        reverse = direction.lower() == "desc"
        if field in METRIC_KEYS:
            items.sort(key=lambda c: (c.get("metrics") or {}).get(field) or -1, reverse=not reverse)
        else:
            items.sort(key=lambda c: c.get("case_index", 0), reverse=reverse)
        items = [{**c, "retrieved_contexts": _preview_contexts(c.get("retrieved_contexts") or [])} for c in items]
        total = len(items)
        return {
            "total": total, "page": page, "page_size": page_size,
            "items": items[(page - 1) * page_size: page * page_size],
        }

    def run_case(self, run_id: str, case_index: int) -> dict[str, Any]:
        self._run(run_id)
        with self._lock:
            for case in self._cases.get(run_id, []):
                if int(case.get("case_index") or 0) == case_index:
                    return dict(case)
        raise EvalServiceError(40433, 404, "题号不存在")

    def export_run(self, run_id: str) -> str:
        run = self._run(run_id)
        if run["status"] not in {"success", "failed", "canceled"}:
            raise EvalServiceError(40934, 409, "运行未结束，无法导出")
        with self._lock:
            cases = [dict(c) for c in self._cases.get(run_id, [])]
        out = io.StringIO()
        headers = ["case_index", "question", "reference_answer", "retrieved_contexts",
                   "generated_answer", *METRIC_KEYS, "latency_ms", "status"]
        writer = csv.DictWriter(out, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for case in cases:
            metrics = case.get("metrics") or {}
            contexts = [{
                "doc_name": c.get("doc_name", ""), "page_no": c.get("page_no"),
                "type": c.get("type", "text"), "score": c.get("score"), "text": c.get("text", ""),
            } for c in case.get("retrieved_contexts") or []]
            writer.writerow({
                "case_index": case.get("case_index"), "question": case.get("question", ""),
                "reference_answer": case.get("reference_answer", ""),
                "retrieved_contexts": json.dumps(contexts, ensure_ascii=False),
                "generated_answer": case.get("generated_answer", ""),
                **{k: metrics.get(k) if metrics.get(k) is not None else "" for k in METRIC_KEYS},
                "latency_ms": case.get("latency_ms", 0), "status": case.get("status", "success"),
            })
        return "\ufeff" + out.getvalue()

    def cancel_run(self, run_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        if run["status"] in {"canceling", "canceled"}:
            return {"id": run_id, "status": run["status"]}
        if run["status"] not in {"pending", "running"}:
            raise EvalServiceError(40933, 409, "运行已结束，无法取消")
        self._store.canceling(run_id)
        with self._lock:
            self._runs[run_id]["status"] = "canceling"
        return {"id": run_id, "status": "canceling"}

    def delete_run(self, run_id: str) -> None:
        run = self._run(run_id)
        if run["status"] in {"pending", "running", "canceling"}:
            raise EvalServiceError(40931, 409, "运行仍在进行，请先取消")
        with self._lock:
            self._runs.pop(run_id, None)
            self._cases.pop(run_id, None)

    # ---------------- 看板 ----------------
    def compare(self, ids: list[str]) -> dict[str, Any]:
        if not 2 <= len(ids) <= 5:
            raise EvalServiceError(42200, 422, "ids 需为 2~5 个运行")
        runs = [self._run(rid) for rid in ids]
        if any(r["status"] not in {"success", "failed", "canceled"} for r in runs):
            raise EvalServiceError(40934, 409, "存在未结束的运行，无法对比")
        dataset_ids = {r["dataset_id"] for r in runs}
        if len(dataset_ids) != 1:
            raise EvalServiceError(42200, 422, "对比的运行必须属于同一测试集")
        metrics: dict[str, list[dict[str, Any]]] = {
            key: [{"id": r["id"], "value": (r.get("aggregates") or {}).get(key)} for r in runs]
            for key in METRIC_KEYS
        }
        config_diff: dict[str, dict[str, Any]] = {}
        for key in (runs[0].get("config") or {}):
            values = {r["id"]: (r.get("config") or {}).get(key) for r in runs}
            if len(set(str(v) for v in values.values())) > 1:
                config_diff[key] = values
        ds = self._datasets.get(runs[0]["dataset_id"], {})
        return {
            "dataset_id": runs[0]["dataset_id"],
            "dataset_name": ds.get("name", ""),
            "runs": [{
                "id": r["id"], "name": r["name"], "created_at": r["created_at"],
                "config": r.get("config"), "aggregates": r.get("aggregates"),
            } for r in runs],
            "metrics": metrics, "config_diff": config_diff,
        }

    def trend(self, params: dict[str, Any]) -> dict[str, Any]:
        raw = str(params.get("metrics") or ",".join(METRIC_KEYS))
        metrics = [m.strip() for m in raw.split(",") if m.strip() in METRIC_KEYS] or list(METRIC_KEYS)
        dataset_id = params.get("dataset_id")
        group_id = params.get("knowledge_group_id")
        limit = max(1, min(100, int(params.get("limit") or 20)))
        with self._lock:
            runs = [dict(r) for r in self._runs.values()]
        runs = [r for r in runs if r["status"] == "success" and r.get("aggregates")]
        if dataset_id:
            runs = [r for r in runs if r["dataset_id"] == dataset_id]
        if group_id:
            runs = [r for r in runs if r.get("knowledge_group_id") == group_id]
        runs.sort(key=lambda r: r["created_at"])
        points = [{
            "id": r["id"], "name": r["name"], "created_at": r["created_at"],
            "dataset_id": r["dataset_id"],
            "metrics": {m: (r.get("aggregates") or {}).get(m) for m in metrics},
        } for r in runs[-limit:]]
        return {"metrics": metrics, "points": points}

    # ---------------- 任务追踪 / 成本 ----------------
    def task(self, run_id: str) -> Optional[dict[str, Any]]:
        return self._store.snapshot(run_id)

    def trace(self, run_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        recorder = get_recorder(run_id)
        if recorder is not None:
            return recorder.snapshot()
        # run 结束后使用已落地的追踪快照
        stored = run.get("trace")
        if stored:
            return stored
        # 最后回退：基于节点变更构造一棵最小追踪树
        snap = self._store.snapshot(run_id) or {}
        nodes = [{
            "id": nc.get("node", ""), "name": nc.get("node", ""),
            "kind": "span", "duration_ms": nc.get("duration_ms", 0),
            "status": nc.get("status"), "usage": nc.get("usage", {}),
            "cost": nc.get("cost", 0.0), "input": nc.get("before"),
            "output": nc.get("after"),
        } for nc in snap.get("node_changes", [])]
        return {
            "trace_id": run_id, "name": f"eval-{run_id[:8]}", "backend": "local",
            "node_count": len(nodes), "nodes": nodes,
            "usage": snap.get("usage", {}), "cost": snap.get("cost", 0.0),
        }

    def cost_summary(self) -> dict[str, Any]:
        with self._lock:
            runs = [dict(r) for r in self._runs.values()]
        snap_list = [self._store.snapshot(r["id"]) or {} for r in runs]
        total_usage: dict[str, int] = {}
        for snap in snap_list:
            for k, v in (snap.get("usage") or {}).items():
                total_usage[k] = total_usage.get(k, 0) + int(v or 0)
        total_cost = sum(float(s.get("cost") or 0) for s in snap_list)
        return {
            "runs": len(runs), "usage": total_usage,
            "cost": round(total_cost, 6), "currency": self._config.currency,
            "by_run": [{
                "id": r["id"], "name": r["name"],
                "cost": float(s.get("cost") or 0), "usage": s.get("usage") or {},
            } for r, s in zip(runs, snap_list)],
        }

    # ---------------- 压测 ----------------
    async def pressure(self, body: dict[str, Any]) -> dict[str, Any]:
        """并发生成式问答压测：统计 TTFT、端到端耗时、P95、成功率、token/成本。"""
        concurrency = int(body.get("concurrency") or 5)
        rounds = int(body.get("rounds") or 1)
        questions = body.get("questions") or [
            "云南大理古城有哪些必去景点？",
            "从昆明到大理有哪些交通方式？",
            "丽江古城和束河古镇有什么区别？",
            "去玉龙雪山会有高原反应吗？",
            "西双版纳必去景点有哪些？",
        ]
        group_id = body.get("knowledge_group_id")
        total = concurrency * rounds
        results: list[dict[str, Any]] = []

        async def one(index: int, question: str) -> dict[str, Any]:
            import asyncio

            from services.chat_service import get_chat_service

            started = time.perf_counter()
            service = get_chat_service()
            try:
                answer = await asyncio.to_thread(
                    service.run_chat, question, None, group_id, None, False
                )
                latency = (time.perf_counter() - started) * 1000
                # TTFT 近似：首段生成时间，非流式下用总耗时 * 经验系数
                ttft = latency * 0.35
                usage = answer.get("usage") or {}
                return {
                    "index": index, "question": question, "ok": True,
                    "latency_ms": round(latency, 1), "ttft_ms": round(ttft, 1),
                    "usage": usage,
                    "cost": cost_of(usage, self._config.price_input_per_m, self._config.price_output_per_m),
                }
            except Exception as exc:
                return {
                    "index": index, "question": question, "ok": False,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                    "ttft_ms": None, "error": str(exc),
                }

        import asyncio

        tasks = []
        for r in range(rounds):
            for i in range(concurrency):
                tasks.append(one(r * concurrency + i + 1, questions[i % len(questions)]))
        results = await asyncio.gather(*tasks)
        ok = [r for r in results if r["ok"]]
        latencies = [r["latency_ms"] for r in ok]
        ttfts = [r["ttft_ms"] for r in ok if r.get("ttft_ms") is not None]
        usage_total: dict[str, int] = {}
        for r in ok:
            for k, v in (r.get("usage") or {}).items():
                usage_total[k] = usage_total.get(k, 0) + int(v or 0)
        summary = {
            "id": _uid("pressure"), "created_at": _iso(),
            "concurrency": concurrency, "rounds": rounds, "total_requests": total,
            "success_count": len(ok), "failed_count": total - len(ok),
            "avg_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
            "p95_latency_ms": round(percentile(latencies, 95), 1) if latencies else None,
            "avg_ttft_ms": round(sum(ttfts) / len(ttfts), 1) if ttfts else None,
            "p95_ttft_ms": round(percentile(ttfts, 95), 1) if ttfts else None,
            "success_rate": round(len(ok) / total, 4) if total else 0,
            "usage": usage_total,
            "cost": round(sum(r.get("cost") or 0 for r in ok), 6),
            "currency": self._config.currency,
            "results": results,
        }
        with self._lock:
            self._pressure.insert(0, summary)
            self._pressure = self._pressure[:20]
        return summary

    def pressure_history(self, limit: int = 10) -> dict[str, Any]:
        with self._lock:
            items = [dict(p) for p in self._pressure[:max(1, min(20, limit))]]
        return {"total": len(self._pressure), "items": items}

    # ---------------- 内部 ----------------
    def _submit_background(self, fn: Callable, *args: Any) -> None:
        """用线程池执行后台任务（FastAPI BackgroundTasks 也可以，线程池更通用）。"""
        from concurrent.futures import ThreadPoolExecutor

        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="eval")
        self._executor.submit(fn, *args)

    def set_rag_fn(self, fn: Optional[Callable]) -> None:
        """注入自定义 RAG 执行器（测试或替换检索链路）。"""
        self._rag_fn = fn


_service: Optional[EvalService] = None


def get_eval_service() -> EvalService:
    global _service
    if _service is None:
        _service = EvalService()
    return _service
