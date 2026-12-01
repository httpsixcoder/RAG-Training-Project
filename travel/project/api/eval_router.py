"""旅游 RAG 评估模块 API（/api/v1）。

对齐 doc/3_开发文档/API接口文档/03_评估模块API.md 的 17 个接口，
并扩展链路追踪/成本监控/压测接口：
- /eval/tasks/{run_id}：节点 before/after 与耗时（对齐导入/查询模块）
- /eval/tasks/{run_id}/trace：Langfuse / 本地追踪树
- /eval/cost：token 与金额汇总
- /eval/pressure、/eval/pressure/history：压测执行与历史
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from schema.eval_schema import (
    DatasetGenerateRequest, EvalConfigSchema, EvalRunCreate, PressureRequest,
)
from services.eval_service import EvalService, EvalServiceError, get_eval_service

router = APIRouter(prefix="/api/v1", tags=["evaluation"])


def ok(data: Any = None, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"code": 0, "message": "success", "data": data},
    )


def fail(code: int, message: str, status_code: int, data: Any = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "data": data},
    )


def _config(raw: EvalConfigSchema | None) -> dict[str, Any] | None:
    return raw.model_dump(exclude_none=True) if raw else None


# ==================== 测试集 ====================

@router.get("/eval/datasets")
async def list_datasets(request: Request, service: EvalService = Depends(get_eval_service)):
    return ok(service.list_datasets(dict(request.query_params)))


@router.post("/eval/datasets")
async def upload_dataset(
    file: UploadFile = File(...),
    name: str = Form(...),
    description: str = Form(""),
    knowledge_group_id: str = Form(""),
    service: EvalService = Depends(get_eval_service),
):
    content = await file.read()
    filename = file.filename or "dataset.csv"
    if not filename.lower().endswith(".csv"):
        return fail(41531, "仅支持 CSV 文件", 415)
    try:
        cases = service.parse_csv(content, filename)
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)
    ds = service.create_dataset(
        name, description, cases, source="upload",
        knowledge_group_id=knowledge_group_id or None,
    )
    return ok(ds, 201)


@router.post("/eval/datasets/generate")
async def generate_dataset(
    body: DatasetGenerateRequest,
    service: EvalService = Depends(get_eval_service),
):
    try:
        ds = service.generate_dataset(body.model_dump())
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)
    return ok(ds, 202)


@router.get("/eval/datasets/{dataset_id}")
async def get_dataset(dataset_id: str, service: EvalService = Depends(get_eval_service)):
    try:
        return ok(service._dataset(dataset_id))
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.get("/eval/datasets/{dataset_id}/cases")
async def dataset_cases(
    dataset_id: str, request: Request, service: EvalService = Depends(get_eval_service),
):
    try:
        params = dict(request.query_params)
        return ok(service.dataset_cases(
            dataset_id,
            int(params.get("page") or 1),
            int(params.get("page_size") or 20),
        ))
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.delete("/eval/datasets/{dataset_id}")
async def delete_dataset(dataset_id: str, service: EvalService = Depends(get_eval_service)):
    try:
        service.delete_dataset(dataset_id)
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)
    return Response(status_code=204)


# ==================== 评估运行 ====================

@router.post("/eval/runs")
async def create_run(body: EvalRunCreate, service: EvalService = Depends(get_eval_service)):
    payload = body.model_dump(exclude_none=True)
    if body.config is not None:
        payload["config"] = _config(body.config)
    try:
        return ok(service.create_run(payload), 202)
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.get("/eval/runs")
async def list_runs(request: Request, service: EvalService = Depends(get_eval_service)):
    return ok(service.list_runs(dict(request.query_params)))


@router.get("/eval/runs/{run_id}")
async def get_run(run_id: str, service: EvalService = Depends(get_eval_service)):
    try:
        return ok(service._run(run_id))
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.get("/eval/runs/{run_id}/status")
async def run_status(run_id: str, service: EvalService = Depends(get_eval_service)):
    try:
        return ok(service.run_status(run_id))
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.get("/eval/runs/{run_id}/cases")
async def run_cases(run_id: str, request: Request, service: EvalService = Depends(get_eval_service)):
    try:
        return ok(service.run_cases(run_id, dict(request.query_params)))
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.get("/eval/runs/{run_id}/cases/{case_index}")
async def run_case(run_id: str, case_index: int, service: EvalService = Depends(get_eval_service)):
    try:
        return ok(service.run_case(run_id, case_index))
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.get("/eval/runs/{run_id}/export")
async def export_run(run_id: str, service: EvalService = Depends(get_eval_service)):
    try:
        content = service.export_run(run_id)
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)
    return Response(
        content=content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="eval_{run_id}.csv"'},
    )


@router.post("/eval/runs/{run_id}/cancel")
async def cancel_run(run_id: str, service: EvalService = Depends(get_eval_service)):
    try:
        data = service.cancel_run(run_id)
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)
    return ok(data, 202 if data.get("status") == "canceling" else 200)


@router.delete("/eval/runs/{run_id}")
async def delete_run(run_id: str, service: EvalService = Depends(get_eval_service)):
    try:
        service.delete_run(run_id)
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)
    return Response(status_code=204)


# ==================== 看板 ====================

@router.get("/eval/compare")
async def compare(request: Request, service: EvalService = Depends(get_eval_service)):
    ids = [x for x in str(request.query_params.get("ids") or "").split(",") if x.strip()]
    try:
        return ok(service.compare(ids))
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.get("/eval/trend")
async def trend(request: Request, service: EvalService = Depends(get_eval_service)):
    return ok(service.trend(dict(request.query_params)))


# ==================== 扩展：追踪 / 成本 / 压测 ====================

@router.get("/eval/tasks/{run_id}")
async def eval_task(run_id: str, service: EvalService = Depends(get_eval_service)):
    data = service.task(run_id)
    if data is None:
        return fail(40431, "评估任务不存在", 404)
    return ok(data)


@router.get("/eval/tasks/{run_id}/trace")
async def eval_trace(run_id: str, service: EvalService = Depends(get_eval_service)):
    try:
        return ok(service.trace(run_id))
    except EvalServiceError as exc:
        return fail(exc.code, exc.message, exc.http_status)


@router.get("/eval/cost")
async def cost_summary(service: EvalService = Depends(get_eval_service)):
    return ok(service.cost_summary())


@router.post("/eval/pressure")
async def pressure(body: PressureRequest, service: EvalService = Depends(get_eval_service)):
    try:
        return ok(await service.pressure(body.model_dump(exclude_none=True)), 202)
    except Exception as exc:
        return fail(50331, f"压测失败：{exc}", 503)


@router.get("/eval/pressure/history")
async def pressure_history(request: Request, service: EvalService = Depends(get_eval_service)):
    limit = int(dict(request.query_params).get("limit") or 10)
    return ok(service.pressure_history(limit))


def register_eval_router(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(EvalServiceError)
    async def eval_error_handler(request: Request, exc: EvalServiceError) -> JSONResponse:
        return fail(exc.code, exc.message, exc.http_status, exc.data)
