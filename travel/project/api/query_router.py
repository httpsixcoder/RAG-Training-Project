"""旅游 RAG 对话检索 API（/api/v1）。

对齐 doc/3_开发文档/API接口文档/02_对话检索模块API.md：
非流式 /chat、SSE /chat/stream、检索调试 /retrieval/search、会话与消息接口。
响应统一 {code, message, data}；额外提供 /chat/tasks/{task_id} 查看节点级 before/after。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from schema.query_schema import (
    ChatRequest,
    RetrievalDebugRequest,
    SessionCreate,
    SessionRename,
)
from services.chat_service import ChatService, ChatServiceError, get_chat_service
from utils.sse_util import create_sse_queue, sse_generator

router = APIRouter(prefix="/api/v1", tags=["chat-query"])

# SSE 后台任务必须在响应流式返回期间持续运行，不能用 BackgroundTasks
# （它在响应结束后才执行，会与 sse_generator 形成死锁）。
_stream_tasks: set[asyncio.Task] = set()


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


def _options(body: Any) -> dict[str, Any] | None:
    if body.options is None:
        return None
    return body.options.model_dump(exclude_none=True)


@router.post("/chat")
async def chat(
    body: ChatRequest,
    service: ChatService = Depends(get_chat_service),
) -> JSONResponse:
    data = service.run_chat(
        question=body.question,
        session_id=body.session_id,
        knowledge_group_id=body.knowledge_group_id,
        options=_options(body),
        stream=False,
    )
    # task_id 为调试扩展字段：前端忽略，可用 /chat/tasks/{task_id} 查看节点级前后对比
    return ok(data)


@router.post("/chat/stream")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    service: ChatService = Depends(get_chat_service),
) -> StreamingResponse:
    if body.session_id:
        service.get_session(body.session_id)  # 流开始前校验，失败返回普通 JSON
    task_id = f"chat_{uuid.uuid4().hex}"

    def run() -> None:
        try:
            service.run_chat(
                question=body.question,
                session_id=body.session_id,
                knowledge_group_id=body.knowledge_group_id,
                options=_options(body),
                stream=True,
                task_id=task_id,
            )
        except ChatServiceError as exc:
            from utils.sse_util import push_sse_event

            push_sse_event(task_id, "error", {"code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001 - SSE 建流后错误通过事件下发
            from utils.sse_util import push_sse_event

            push_sse_event(task_id, "error", {"code": 50321, "message": str(exc)})

    create_sse_queue(task_id)
    background = asyncio.create_task(asyncio.to_thread(run))
    _stream_tasks.add(background)
    background.add_done_callback(_stream_tasks.discard)
    return StreamingResponse(
        sse_generator(task_id, request),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/chat/tasks/{task_id}")
async def chat_task(task_id: str, service: ChatService = Depends(get_chat_service)) -> JSONResponse:
    data = service.task(task_id)
    if data is None:
        return fail(40421, 404, "任务不存在")
    return ok(data)


@router.post("/retrieval/search")
async def retrieval_search(
    body: RetrievalDebugRequest,
    service: ChatService = Depends(get_chat_service),
) -> JSONResponse:
    return ok(service.debug_search(
        question=body.question,
        knowledge_group_id=body.knowledge_group_id,
        options=_options(body),
    ))


@router.post("/sessions")
async def create_session(
    body: SessionCreate,
    service: ChatService = Depends(get_chat_service),
) -> JSONResponse:
    return ok(service.create_session(body.title, body.knowledge_group_id), 201)


@router.get("/sessions")
async def list_sessions(
    request: Request,
    service: ChatService = Depends(get_chat_service),
) -> JSONResponse:
    return ok(service.list_sessions(dict(request.query_params)))


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    service: ChatService = Depends(get_chat_service),
) -> JSONResponse:
    return ok(service.get_session(session_id))


@router.patch("/sessions/{session_id}")
async def rename_session(
    session_id: str,
    body: SessionRename,
    service: ChatService = Depends(get_chat_service),
) -> JSONResponse:
    return ok(service.rename_session(session_id, body.title))


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    service: ChatService = Depends(get_chat_service),
) -> Response:
    service.delete_session(session_id)
    return Response(status_code=204)


@router.get("/sessions/{session_id}/messages")
async def list_messages(
    session_id: str,
    request: Request,
    service: ChatService = Depends(get_chat_service),
) -> JSONResponse:
    return ok(service.list_messages(session_id, dict(request.query_params)))


def register_query_router(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(ChatServiceError)
    async def chat_error_handler(request: Request, exc: ChatServiceError) -> JSONResponse:
        return fail(exc.code, exc.message, exc.http_status, exc.data)
