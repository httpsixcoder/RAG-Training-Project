"""评估中心路由（RAGAS）：测试集管理 → 一键跑评估 → 读取结果。

和 `eval_router` 的区别：
- `eval_router` 是服务内置的"小样本在线评估"，数据放内存；
- 本路由驱动 `EvaluationAndOptimization/eval.py`，每次运行在
  `EvaluationAndOptimization/results/<时间戳>/` 下落 `result.csv` + `summary.json`，
  页面上只做「上传测试集 / 启动 / 看结果」，不参与指标计算。

接口：
    GET    /api/v1/eval-local/datasets               测试集列表（内置 + 已上传）
    POST   /api/v1/eval-local/datasets               上传 CSV（question / ground_truth）
    DELETE /api/v1/eval-local/datasets/{dataset_id}  删除已上传的测试集
    POST   /api/v1/eval-local/runs                   启动一次评估（后台子进程）
    GET    /api/v1/eval-local/runs                   运行记录列表
    GET    /api/v1/eval-local/runs/{run_id}          单次运行详情（汇总 + 逐题明细）
    GET    /api/v1/eval-local/runs/{run_id}/csv      下载该次结果 CSV
    GET    /api/v1/eval-local/jobs/{run_id}          运行状态 + 日志尾部（轮询）
    POST   /api/v1/eval-local/jobs/{run_id}/cancel   终止运行
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, FastAPI, File, UploadFile
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter(prefix="/api/v1", tags=["evaluation-local"])

# api/ 的上两级是 travel/，评估资产与项目代码同级
EVAL_DIR = Path(__file__).resolve().parents[2] / "EvaluationAndOptimization"
PROJECT_DIR = EVAL_DIR.parent / "project"
RESULT_DIR = EVAL_DIR / "results"
DATASET_DIR = EVAL_DIR / "datasets"
EVAL_SCRIPT = EVAL_DIR / "eval.py"

METRICS = ["Faithfulness", "Answer Relevancy", "Context Precision",
           "Context Recall", "Answer Correctness"]
METRIC_ALIAS = {
    "Faithfulness": "忠实度",
    "Answer Relevancy": "答案相关性",
    "Context Precision": "上下文精确率",
    "Context Recall": "上下文召回率",
    "Answer Correctness": "答案正确性",
}
STAGE_LABELS = {
    1: "加载测试集",
    2: "逐题跑 RAG",
    3: "准备评估器",
    4: "计算五项指标",
    5: "写入明细 CSV",
    6: "汇总结果",
}
MAX_UPLOAD_BYTES = 4 * 1024 * 1024
_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_PROGRESS_RE = re.compile(r"生成回答\s*(\d+)\s*/\s*(\d+)")
_STEP_RE = re.compile(r"step_([1-6])")

# 运行中的子进程（只存在于当前进程内；重启后靠 job.json 判断状态）
_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()


def ok(data: Any = None, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code,
                        content={"code": 0, "message": "success", "data": data})


def fail(code: int, message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status_code,
                        content={"code": code, "message": message, "data": None})


# --------------------------------------------------------------------------
# 通用工具
# --------------------------------------------------------------------------
def _to_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: list[float | None]) -> float | None:
    usable = [v for v in values if v is not None]
    return round(sum(usable) / len(usable), 4) if usable else None


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """CSV 读取，utf-8-sig 优先，其次 GBK（Excel 另存的中文文件）。"""
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "gbk"):
        try:
            with path.open("r", encoding=encoding, newline="") as fh:
                reader = csv.DictReader(fh)
                fields = [f for f in (reader.fieldnames or []) if f]
                return fields, list(reader)
        except UnicodeDecodeError as exc:  # 换编码再试
            last_error = exc
    raise ValueError(f"CSV 编码无法识别（请另存为 UTF-8）：{last_error}")


def _tail(text: str, lines: int) -> str:
    if lines <= 0:
        return ""
    return "\n".join(text.splitlines()[-lines:])


# --------------------------------------------------------------------------
# 测试集
# --------------------------------------------------------------------------
def _dataset_info(path: Path) -> dict[str, Any]:
    stat = path.stat()
    info: dict[str, Any] = {
        "id": str(path.relative_to(EVAL_DIR)).replace("\\", "/"),
        "name": path.name,
        "source": "uploaded" if path.parent == DATASET_DIR else "builtin",
        "size": stat.st_size,
        "mtime": int(stat.st_mtime),
        "samples": 0,
        "categories": [],
        "columns": [],
        "valid": False,
        "error": "",
    }
    try:
        fields, rows = _read_csv(path)
        usable = [r for r in rows if (r.get("question") or "").strip()
                  and (r.get("ground_truth") or "").strip()]
        info["columns"] = fields
        info["samples"] = len(usable)
        # 以景点为组织维度；旧测试集只有 category 时用它兜底
        info["spots"] = sorted({(r.get("spot") or "").strip() for r in usable
                                if (r.get("spot") or "").strip()})
        info["categories"] = sorted({(r.get("category") or "").strip() for r in usable
                                     if (r.get("category") or "").strip()})
        missing = [c for c in ("question", "ground_truth") if c not in fields]
        info["missing"] = missing
        if missing:
            info["error"] = "缺少必需列：" + "、".join(missing)
        elif not usable:
            info["error"] = "没有同时填了 question 与 ground_truth 的行"
        else:
            info["valid"] = True
    except (OSError, ValueError) as exc:
        info["error"] = str(exc)
    return info


@router.get("/eval-local/datasets")
async def list_datasets() -> JSONResponse:
    """内置（EvaluationAndOptimization/*.csv）与已上传（datasets/*.csv）的测试集。"""
    paths: list[Path] = []
    if EVAL_DIR.exists():
        paths.extend(sorted(EVAL_DIR.glob("*.csv")))
    if DATASET_DIR.exists():
        paths.extend(sorted(DATASET_DIR.glob("*.csv")))
    items = [_dataset_info(p) for p in paths]
    # 内置在前、上传在后；同组按修改时间倒序
    items.sort(key=lambda i: (i["source"] != "builtin", -i["mtime"]))
    return ok({"dir": str(EVAL_DIR), "items": items})


def _decode_upload(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别文件编码，请另存为 UTF-8 编码的 CSV")


@router.post("/eval-local/datasets", status_code=201)
async def upload_dataset(file: UploadFile = File(...)) -> JSONResponse:
    """上传测试集：只接受 CSV，必须有 question / ground_truth 两列。"""
    filename = Path(file.filename or "").name
    if not filename.lower().endswith(".csv"):
        return fail(41501, "只支持 .csv 测试集文件", 415)

    raw = await file.read()
    if not raw:
        return fail(40001, "文件内容为空", 400)
    if len(raw) > MAX_UPLOAD_BYTES:
        return fail(41301, "文件超过 4MB，请拆分测试集", 413)

    try:
        text = _decode_upload(raw)
    except ValueError as exc:
        return fail(40002, str(exc), 400)

    try:
        fields = next(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    except (StopIteration, csv.Error):
        return fail(40003, "CSV 解析失败，请检查文件格式", 400)
    missing = [c for c in ("question", "ground_truth") if c not in [f.strip() for f in fields]]
    if missing:
        return fail(40004, f"缺少必需列：{'、'.join(missing)}（当前列：{', '.join(fields)}）", 400)

    stem = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", Path(filename).stem).strip("_") or "dataset"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = DATASET_DIR / f"{stem[:40]}_{stamp}.csv"
    DATASET_DIR.mkdir(parents=True, exist_ok=True)
    # 统一成 UTF-8 BOM，后续 eval.py 与 Excel 都能直接读
    target.write_text(text.lstrip("\ufeff"), encoding="utf-8-sig")

    info = _dataset_info(target)
    if not info["valid"]:
        target.unlink(missing_ok=True)
        return fail(40005, info.get("error") or "测试集不可用", 400)
    return ok(info, status_code=201)


@router.delete("/eval-local/datasets/{dataset_id:path}")
async def delete_dataset(dataset_id: str) -> JSONResponse:
    try:
        path = _resolve_dataset(dataset_id)
    except ValueError as exc:
        return fail(40402, str(exc), 404)
    if path.parent != DATASET_DIR:
        return fail(40301, "内置测试集不可删除", 403)
    path.unlink(missing_ok=True)
    return ok({"id": dataset_id, "deleted": True})


def _resolve_dataset(dataset_id: str) -> Path:
    """只允许内置 CSV 或 datasets/ 下的 CSV，防目录穿越。"""
    if not dataset_id:
        raise ValueError("请选择测试集")
    rel = Path(dataset_id)
    if rel.is_absolute() or ".." in rel.parts or rel.suffix.lower() != ".csv":
        raise ValueError("非法的测试集标识")
    path = (EVAL_DIR / rel).resolve()
    if path.parent not in {EVAL_DIR.resolve(), DATASET_DIR.resolve()} or not path.exists():
        raise ValueError("测试集不存在")
    return path


# --------------------------------------------------------------------------
# 运行记录：读盘
# --------------------------------------------------------------------------
def _run_dirs() -> list[Path]:
    if not RESULT_DIR.exists():
        return []
    dirs = [d for d in RESULT_DIR.iterdir()
            if d.is_dir() and ((d / "result.csv").exists()
                               or (d / "job.json").exists()
                               or (d / "summary.json").exists())]
    return sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True)


def _job_state(run_dir: Path) -> dict[str, Any]:
    """job.json 是后端写的运行状态；summary.json 是 eval.py 写的产出。"""
    job = _read_json(run_dir / "job.json")
    summary = _read_json(run_dir / "summary.json")
    status = str(job.get("status") or "")
    if status == "running" and run_dir.name not in _JOBS:
        # 进程已不在（服务重启过）：有 summary 视为完成，否则标记中断
        status = "done" if summary else "interrupted"
        job["status"] = status
        if status == "interrupted":
            job.setdefault("error", "服务重启，运行状态丢失（可查看日志尾部）")
        _write_json(run_dir / "job.json", job)
    if not status:
        status = "done" if summary else "unknown"
    return {"job": job, "summary": summary, "status": status}


def _run_brief(run_dir: Path) -> dict[str, Any]:
    state = _job_state(run_dir)
    summary, job = state["summary"], state["job"]
    return {
        "id": run_dir.name,
        "status": state["status"],
        "legacy": False,
        "dataset": summary.get("dataset") or job.get("dataset") or "",
        "samples": summary.get("samples") or 0,
        "metrics": summary.get("metrics") or {},
        "elapsed_s": summary.get("elapsed_s") or 0,
        "generated_at": summary.get("generated_at") or "",
        "_sort": job.get("started_at") or summary.get("generated_at") or "",
    }


def _legacy_brief(path: Path) -> dict[str, Any]:
    summary = _read_json(path.with_name(path.stem + ".summary.json"))
    return {
        "id": path.name,
        "status": "done",
        "legacy": True,
        "dataset": summary.get("dataset") or "",
        "samples": summary.get("samples") or 0,
        "metrics": summary.get("metrics") or {},
        "elapsed_s": summary.get("elapsed_s") or 0,
        "generated_at": summary.get("generated_at") or "",
        "_sort": summary.get("generated_at") or "",
    }


def _list_run_briefs(limit: int) -> list[dict[str, Any]]:
    items = [_run_brief(d) for d in _run_dirs()]
    if RESULT_DIR.exists():
        # 兼容改造前落在 results 根目录的 result_*.csv
        legacy = sorted(RESULT_DIR.glob("result_*.csv"),
                        key=lambda p: p.stat().st_mtime, reverse=True)
        items.extend(_legacy_brief(p) for p in legacy)
    items.sort(key=lambda i: i.get("_sort") or "", reverse=True)
    trimmed = items[: max(1, min(100, limit))]
    for item in trimmed:
        item.pop("_sort", None)
    return trimmed


def _summarize_rows(rows: list[dict[str, str]]) -> dict[str, Any]:
    """没有 summary.json 时的兜底：直接从 CSV 聚合。"""
    grouped: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        grouped.setdefault(row.get("spot") or row.get("category") or "未标注", []).append(row)
    by_spot = {
        name: {
            "samples": len(items),
            "metrics": {m: _mean([_to_float(r.get(m)) for r in items]) for m in METRICS},
        }
        for name, items in grouped.items()
    }
    return {
        "samples": len(rows),
        "metrics": {name: _mean([_to_float(r.get(name)) for r in rows]) for name in METRICS},
        "metric_stats": {},
        "by_spot": by_spot,
        # 兼容旧前端字段名
        "by_category": by_spot,
        "warnings": {},
        "latency": {},
        "generated_at": "",
        "elapsed_s": 0,
        "dataset": "",
        "run_id": "",
    }


def _detail_items(rows: list[dict[str, str]], limit: int, context_chars: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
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
            "contexts": [str(c)[: max(200, context_chars)] for c in contexts],
            "spot": row.get("spot", "") or row.get("category", ""),
            "category": row.get("category", ""),
            "source_doc": row.get("source_doc", ""),
            "latency_ms": int(_to_float(row.get("latency_ms")) or 0),
            "fallback": str(row.get("fallback", "")).strip() in {"1", "True", "true"},
            "need_clarify": str(row.get("need_clarify", "")).strip() in {"1", "True", "true"},
            "metrics": {name: _to_float(row.get(name)) for name in METRICS},
        })
    return items


@router.get("/eval-local/runs")
async def list_runs(limit: int = 40) -> JSONResponse:
    """运行记录列表：新的时间戳目录在前，附带旧版根目录 CSV。"""
    return ok({"dir": str(RESULT_DIR), "items": _list_run_briefs(limit)})


@router.get("/eval-local/runs/{run_id}")
async def get_run(run_id: str, limit: int = 200, context_chars: int = 900) -> JSONResponse:
    """单次运行详情：summary（含分类/统计）+ 逐题明细。"""
    if not _ID_RE.match(run_id or "") or ".." in run_id:
        return fail(40401, "非法的运行标识", 404)

    run_dir = RESULT_DIR / run_id
    if run_dir.is_dir():
        state = _job_state(run_dir)
        summary = state["summary"]
        csv_path = run_dir / "result.csv"
        if not summary and csv_path.exists():
            _, rows = _read_csv(csv_path)
            summary = _summarize_rows(rows)
        rows: list[dict[str, str]] = []
        if csv_path.exists():
            _, rows = _read_csv(csv_path)
        job = state["job"]
        return ok({
            "id": run_id,
            "status": state["status"],
            "legacy": False,
            "job": {
                "status": state["status"],
                "dataset": job.get("dataset_name") or "",
                "started_at": job.get("started_at") or "",
                "finished_at": job.get("finished_at") or "",
                "error": job.get("error") or "",
            },
            "summary": summary or {"samples": 0, "metrics": {}, "by_category": {}},
            "items": _detail_items(rows, limit, context_chars),
        })

    # 兼容旧文件：results/result_v1_xxx.csv
    legacy = RESULT_DIR / run_id
    if legacy.suffix.lower() != ".csv" or legacy.parent != RESULT_DIR or not legacy.exists():
        return fail(40401, "运行记录不存在", 404)
    _, rows = _read_csv(legacy)
    summary = _read_json(legacy.with_name(legacy.stem + ".summary.json")) or _summarize_rows(rows)
    return ok({
        "id": run_id,
        "status": "done",
        "legacy": True,
        "job": {},
        "summary": summary,
        "items": _detail_items(rows, limit, context_chars),
    })


@router.get("/eval-local/runs/{run_id}/csv", response_model=None)
async def download_run_csv(run_id: str) -> FileResponse | JSONResponse:
    if not _ID_RE.match(run_id or "") or ".." in run_id:
        return fail(40401, "非法的运行标识", 404)
    run_dir = RESULT_DIR / run_id
    path = (run_dir / "result.csv") if run_dir.is_dir() else (RESULT_DIR / run_id)
    if path.suffix.lower() != ".csv" or not path.exists():
        return fail(40402, "结果文件不存在", 404)
    return FileResponse(path, filename=f"ragas_{run_id}.csv", media_type="text/csv")


# --------------------------------------------------------------------------
# 启动评估 / 轮询状态
# --------------------------------------------------------------------------
def _python_exe() -> Path:
    for candidate in (PROJECT_DIR / ".venv" / "Scripts" / "python.exe",
                      PROJECT_DIR / ".venv" / "bin" / "python"):
        if candidate.exists():
            return candidate
    return Path(sys.executable)


def _detect_stage(log_text: str) -> tuple[int, dict[str, int] | None]:
    stage = 0
    for match in _STEP_RE.finditer(log_text):
        stage = max(stage, int(match.group(1)))
    progress: dict[str, int] | None = None
    matches = _PROGRESS_RE.findall(log_text)
    if matches:
        done, total = matches[-1]
        progress = {"done": int(done), "total": int(total)}
    return stage, progress


def _running_ids() -> list[str]:
    with _JOBS_LOCK:
        alive = []
        for job_id, ctx in list(_JOBS.items()):
            proc = ctx.get("proc")
            if proc is not None and proc.poll() is None:
                alive.append(job_id)
        return alive


def _watch(run_id: str, proc: subprocess.Popen, log_handle: Any, run_dir: Path) -> None:
    """等待子进程结束，把最终状态写回 job.json。"""
    exit_code = proc.wait()
    try:
        log_handle.close()
    except Exception:  # noqa: BLE001 - 关闭失败不影响状态
        pass

    job = _read_json(run_dir / "job.json")
    cancelled = bool(_JOBS.get(run_id, {}).get("cancelled"))
    summary_exists = (run_dir / "summary.json").exists()
    if cancelled:
        status = "cancelled"
    elif exit_code == 0 and summary_exists:
        status = "done"
    else:
        status = "failed"
    job.update({
        "status": status,
        "exit_code": exit_code,
        "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })
    if status in {"failed", "cancelled"} and not job.get("error"):
        log_text = ""
        log_path = run_dir / "run.log"
        if log_path.exists():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
        job["error"] = ("已手动终止" if status == "cancelled"
                        else _tail(log_text, 20) or f"进程退出码 {exit_code}")
    _write_json(run_dir / "job.json", job)
    with _JOBS_LOCK:
        _JOBS.pop(run_id, None)


@router.post("/eval-local/runs", status_code=202)
async def start_run(payload: dict[str, Any] = Body(default={})) -> JSONResponse:
    """启动一次离线 RAGAS 评估（后台子进程，接口立即返回）。"""
    dataset_id = str(payload.get("dataset") or "").strip()
    try:
        dataset_path = _resolve_dataset(dataset_id)
    except ValueError as exc:
        return fail(40011, str(exc), 400)

    info = _dataset_info(dataset_path)
    if not info["valid"]:
        return fail(40012, f"测试集不可用：{info.get('error')}", 400)

    running = _running_ids()
    if running:
        return fail(40901, f"已有评估在运行（{running[0]}），请等它跑完或先终止", 409)

    try:
        limit = int(payload.get("limit") or 0)
        workers = int(payload.get("workers") or 2)
    except (TypeError, ValueError):
        return fail(40013, "limit / workers 必须是整数", 400)
    limit = max(0, min(500, limit))
    workers = max(1, min(4, workers))
    tag = re.sub(r"[^0-9A-Za-z_\-]+", "", str(payload.get("tag") or "ui"))[:20] or "ui"
    mode = "http" if str(payload.get("mode")) == "http" else "inproc"
    embedding = "local" if str(payload.get("embedding")) == "local" else "cloud"

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = RESULT_DIR / run_id
    if run_dir.exists():
        run_id = f"{run_id}_{int(time.time() * 1000) % 1000:03d}"
        run_dir = RESULT_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(_python_exe()), str(EVAL_SCRIPT),
        "--dataset", str(dataset_path),
        "--out-dir", str(run_dir),
        "--tag", tag,
        "--mode", mode,
        "--embedding", embedding,
        "--workers", str(workers),
    ]
    if limit:
        cmd += ["--limit", str(limit)]

    env = os.environ.copy()
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"})

    job = {
        "id": run_id,
        "status": "running",
        "dataset": info["id"],
        "dataset_name": info["name"],
        "samples": limit or info["samples"],
        "limit": limit,
        "workers": workers,
        "tag": tag,
        "mode": mode,
        "embedding": embedding,
        "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": "",
        "exit_code": None,
        "error": "",
    }
    _write_json(run_dir / "job.json", job)

    log_handle = (run_dir / "run.log").open("w", encoding="utf-8", errors="replace", buffering=1)
    try:
        proc = subprocess.Popen(  # noqa: S603 - 参数全部由服务端拼装并校验
            cmd,
            cwd=str(PROJECT_DIR),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        log_handle.close()
        job.update({"status": "failed", "error": f"无法启动评估进程：{exc}",
                    "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        _write_json(run_dir / "job.json", job)
        return fail(50011, job["error"], 500)

    job["pid"] = proc.pid
    _write_json(run_dir / "job.json", job)
    with _JOBS_LOCK:
        _JOBS[run_id] = {"proc": proc, "log": log_handle, "cancelled": False}
    threading.Thread(target=_watch, args=(run_id, proc, log_handle, run_dir),
                     daemon=True).start()

    return ok({"id": run_id, "status": "running", "dataset": info["id"],
               "samples": job["samples"], "started_at": job["started_at"]}, status_code=202)


@router.get("/eval-local/jobs/{run_id}")
async def get_job(run_id: str, tail: int = 60) -> JSONResponse:
    """轮询用：状态 + 当前阶段 + 日志尾部 + 已有指标。"""
    if not _ID_RE.match(run_id or "") or ".." in run_id:
        return fail(40401, "非法的运行标识", 404)
    run_dir = RESULT_DIR / run_id
    if not run_dir.is_dir():
        return fail(40402, "运行记录不存在", 404)

    state = _job_state(run_dir)
    job, summary = state["job"], state["summary"]
    log_path = run_dir / "run.log"
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    stage, progress = _detect_stage(log_text)

    return ok({
        "id": run_id,
        "status": state["status"],
        "stage": stage,
        "stage_label": STAGE_LABELS.get(stage, "等待启动"),
        "stage_total": len(STAGE_LABELS),
        "progress": progress,
        "dataset": job.get("dataset_name") or summary.get("dataset") or "",
        "samples": summary.get("samples") or job.get("samples") or 0,
        "metrics": summary.get("metrics") or {},
        "elapsed_s": summary.get("elapsed_s") or 0,
        "started_at": job.get("started_at") or "",
        "finished_at": job.get("finished_at") or "",
        "error": job.get("error") or "",
        "log": _tail(log_text, max(0, min(400, tail))),
    })


@router.post("/eval-local/jobs/{run_id}/cancel")
async def cancel_job(run_id: str) -> JSONResponse:
    if not _ID_RE.match(run_id or "") or ".." in run_id:
        return fail(40401, "非法的运行标识", 404)
    with _JOBS_LOCK:
        ctx = _JOBS.get(run_id)
        if not ctx:
            return fail(40403, "该运行已结束或不在本进程管理", 404)
        ctx["cancelled"] = True
        proc = ctx.get("proc")
        if proc is not None and proc.poll() is None:
            proc.terminate()
    return ok({"id": run_id, "status": "cancelling"})


def register_eval_local_router(app: FastAPI) -> None:
    app.include_router(router)
