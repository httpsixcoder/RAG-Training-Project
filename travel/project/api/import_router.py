"""旅游 RAG 导入模块 API（/api/v1）。

响应统一为 {code, message, data}；上传立即返回 202，后台执行导入图，
前端通过 /documents/{id}/status 轮询阶段进度与节点变更对比。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.cors import CORSMiddleware

from core.paths import FRONT_DIR
from schema.upload_schema import (
    ChunkPreview,
    DocumentStatus,
    DocumentSummary,
    PageResult,
    RetryResult,
    UploadResult,
)
from services.file_import_service import FileImportService, ImportServiceError, get_file_import_service

router = APIRouter(prefix="/api/v1", tags=["document-import"])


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


@router.post("/documents/upload", response_model=None, status_code=202)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    knowledge_group_id: str = Form(""),
    doc_name: str = Form(""),
    chunk_size: int = Form(0),
    chunk_overlap: int = Form(0),
    enable_vlm: bool = Form(False),
    service: FileImportService = Depends(get_file_import_service),
) -> JSONResponse:
    """上传文档并创建导入任务。"""
    result = await service.upload(
        file,
        knowledge_group_id=knowledge_group_id,
        doc_name=doc_name,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        enable_vlm=enable_vlm,
    )
    background_tasks.add_task(service.start_import, result["id"])
    return ok(UploadResult(**result).model_dump(), status_code=202)


@router.get("/documents")
async def list_documents(
    keyword: str = Query(""),
    knowledge_group_id: str = Query(""),
    status: str = Query(""),
    doc_type: str = Query(""),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    sort: str = Query("created_at:desc"),
    service: FileImportService = Depends(get_file_import_service),
) -> JSONResponse:
    result = service.list_documents({
        "keyword": keyword, "knowledge_group_id": knowledge_group_id,
        "status": status, "doc_type": doc_type,
        "page": page, "page_size": page_size, "sort": sort,
    })
    result["items"] = [DocumentSummary(**item).model_dump(mode="json") for item in result["items"]]
    return ok(PageResult(**result).model_dump(mode="json"))


@router.get("/documents/{doc_id}")
async def get_document(doc_id: str, service: FileImportService = Depends(get_file_import_service)) -> JSONResponse:
    return ok(service.detail(doc_id))


@router.get("/documents/{doc_id}/status")
async def get_status(doc_id: str, service: FileImportService = Depends(get_file_import_service)) -> JSONResponse:
    return ok(DocumentStatus(**service.status(doc_id)).model_dump())


@router.post("/documents/{doc_id}/retry", status_code=202)
async def retry_document(
    doc_id: str, background_tasks: BackgroundTasks,
    service: FileImportService = Depends(get_file_import_service),
) -> JSONResponse:
    result = service.retry(doc_id)
    background_tasks.add_task(service.start_import, doc_id)
    return ok(RetryResult(**result).model_dump(), status_code=202)


@router.delete("/documents/{doc_id}", status_code=202)
async def delete_document(doc_id: str, service: FileImportService = Depends(get_file_import_service)) -> JSONResponse:
    return ok(service.delete(doc_id), status_code=202)


@router.get("/documents/{doc_id}/chunks")
async def preview_chunks(
    doc_id: str,
    type: str = Query(""),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    service: FileImportService = Depends(get_file_import_service),
) -> JSONResponse:
    result = service.chunks(doc_id, {"type": type, "page": page, "page_size": page_size})
    result["items"] = [ChunkPreview(**item).model_dump(mode="json") for item in result["items"]]
    return ok(PageResult(**result).model_dump(mode="json"))


@router.get("/documents/{doc_id}/file")
async def get_file_url(doc_id: str, service: FileImportService = Depends(get_file_import_service)) -> JSONResponse:
    return ok(service.file_url(doc_id))


@router.get("/import-tasks")
async def list_tasks(
    doc_id: str = Query(""), status: str = Query(""),
    page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
    service: FileImportService = Depends(get_file_import_service),
) -> JSONResponse:
    return ok(service.tasks({
        "doc_id": doc_id, "status": status, "page": page, "page_size": page_size,
    }))


@router.get("/import-tasks/{task_id}")
async def get_task(task_id: str, service: FileImportService = Depends(get_file_import_service)) -> JSONResponse:
    return ok(service.task(task_id))


@router.get("/knowledge-groups")
async def list_groups(service: FileImportService = Depends(get_file_import_service)) -> JSONResponse:
    """前端连接探测与上传分组下拉使用。"""
    return ok(service.groups())


@router.get("/knowledge-groups/{group_id}")
async def get_group(group_id: str, service: FileImportService = Depends(get_file_import_service)) -> JSONResponse:
    return ok(service.group(group_id))


def register_router(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(ImportServiceError)
    async def service_error_handler(request: Request, exc: ImportServiceError) -> JSONResponse:
        return fail(exc.code, exc.message, exc.http_status, exc.data)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return fail(42200, f"参数校验失败：{exc.errors()[:2]}", 422)

    @app.exception_handler(Exception)
    async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
        return fail(50000, f"服务端异常：{exc}", 500)


def create_app() -> FastAPI:
    app = FastAPI(title="旅游 RAG 知识库", description="文档导入模块", version="v1.0.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        allow_credentials=False,
    )
    register_router(app)
    # 查询检索路由（延迟导入避免模块初始化时的循环依赖）
    from api.query_router import register_query_router

    register_query_router(app)
    # 评估模块路由（M7）
    from api.eval_router import register_eval_router

    register_eval_router(app)
    # 离线评估结果路由：只读 EvaluationAndOptimization/results 下的 CSV
    from api.eval_local_router import register_eval_local_router

    register_eval_local_router(app)
    if FRONT_DIR.exists():
        app.mount("/front", StaticFiles(directory=str(FRONT_DIR), html=True), name="front")
    return app
