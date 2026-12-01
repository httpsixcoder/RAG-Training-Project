"""评估结果读取路由（M7 补充）：把 EvaluationAndOptimization/results 下的 CSV 暴露给前端。

和 `eval_router` 的区别：
- `eval_router` 管的是服务内置的"数据集 + 运行"，数据放内存/内存仓储；
- 本路由只读评估脚本（EvaluationAndOptimization/eval.py）落盘的 CSV，
  用于在页面上查看"离线跑出来的 ragas 结果"，不触发任何计算。

接口：
    GET /api/v1/eval-local/runs            结果文件列表（含五项指标均值）
    GET /api/v1/eval-local/runs/{name}     单个结果的逐题明细
"""

from __future__ import annotations

import csv
import json
import math
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/v1", tags=["evaluation-local"])

# api/ 的上两级是 travel/，评估产物在同级的 EvaluationAndOptimization/results
RESULT_DIR = Path(__file__).resolve().parents[2] / "EvaluationAndOptimization" / "results"
METRICS = ["Faithfulness", "Answer Relevancy", "Context Precision", "Context Recall", "Answer Correctness"]
_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+\.csv$")


def ok(data: Any = None, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"code": 0, "message": "success", "data": data})


def fail(code: int, message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"code": code, "message": message, "data": None})


def _to_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: list[float | None]) -> float | None:
    usable = [v for v in values if v is not None]
    return round(sum(usable) / len(usable), 4) if usable else None


def _read_summary(csv_path: Path) -> dict[str, Any] | None:
    """优先读 eval.py 写好的 summary.json，省掉重复计算。"""
    summary_path = csv_path.with_name(csv_path.stem + ".summary.json")
    if not summary_path.exists():
        return None
    try:
        return json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _summarize(csv_path: Path) -> dict[str, Any]:
    summary = _read_summary(csv_path)
    if summary:
        return {
            "samples": summary.get("samples", 0),
            "metrics": summary.get("metrics", {}),
            "generated_at": summary.get("generated_at", ""),
            "elapsed_s": summary.get("elapsed_s", 0),
            "by_category": summary.get("by_category", {}),
            "warnings": summary.get("warnings", {}),
        }
    # 没有 summary 时兜底：直接扫一遍 CSV 求均值，并按 category 分组
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))

    by_category: dict[str, Any] = {}
    grouped: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        grouped.setdefault(row.get("category") or "未分类", []).append(row)
    for name, items in grouped.items():
        by_category[name] = {
            "samples": len(items),
            "metrics": {m: _mean([_to_float(r.get(m)) for r in items]) for m in METRICS},
        }

    return {
        "samples": len(rows),
        "metrics": {name: _mean([_to_float(r.get(name)) for r in rows]) for name in METRICS},
        "generated_at": "",
        "elapsed_s": 0,
        "by_category": by_category,
        "warnings": {},
    }


def _resolve(name: str) -> Path:
    """只允许读 results 目录下的 csv，防目录穿越。"""
    if not _NAME_RE.match(name or ""):
        raise ValueError("非法的结果文件名")
    path = (RESULT_DIR / name).resolve()
    if path.parent != RESULT_DIR.resolve() or not path.exists():
        raise ValueError("结果文件不存在")
    return path


@router.get("/eval-local/runs")
async def list_runs(limit: int = 20) -> JSONResponse:
    """按修改时间倒序列出评估结果文件。"""
    if not RESULT_DIR.exists():
        return ok({"dir": str(RESULT_DIR), "items": []})
    files = sorted(RESULT_DIR.glob("result_*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    items = []
    for path in files[: max(1, min(100, limit))]:
        stat = path.stat()
        info = _summarize(path)
        items.append({
            "name": path.name,
            "size": stat.st_size,
            "mtime": int(stat.st_mtime),
            **info,
        })
    return ok({"dir": str(RESULT_DIR), "items": items})


@router.get("/eval-local/runs/{name}")
async def get_run(name: str, limit: int = 100, context_chars: int = 1200) -> JSONResponse:
    """返回逐题明细；上下文按 context_chars 截断，避免响应过大。"""
    try:
        path = _resolve(name)
    except ValueError as exc:
        return fail(40401, str(exc), 404)

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))

    items = []
    for index, row in enumerate(rows[: max(1, min(500, limit))], 1):
        try:
            contexts = json.loads(row.get("contexts") or "[]")
        except json.JSONDecodeError:
            contexts = []
        items.append({
            "index": index,
            "question": row.get("question", ""),
            "answer": row.get("answer", ""),
            "ground_truth": row.get("ground_truth", ""),
            "contexts": [str(c)[:context_chars] for c in contexts],
            "category": row.get("category", ""),
            "source_doc": row.get("source_doc", ""),
            "latency_ms": int(_to_float(row.get("latency_ms")) or 0),
            "fallback": row.get("fallback") in {"1", "True", "true"},
            "metrics": {name: _to_float(row.get(name)) for name in METRICS},
        })

    # 结果文件可能已经没有同名 summary（手动拷贝过），这里带上兜底汇总
    return ok({"name": path.name, "summary": _summarize(path), "items": items})


def register_eval_local_router(app: FastAPI) -> None:
    app.include_router(router)
