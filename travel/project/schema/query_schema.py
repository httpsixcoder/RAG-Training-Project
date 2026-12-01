"""对话检索模块请求/响应模型（对齐 doc/02_对话检索模块API.md）。"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class RetrievalOptions(BaseModel):
    top_k: Optional[int] = Field(default=None, ge=1, le=100)
    top_n: Optional[int] = Field(default=None, ge=1, le=20)
    rrf_k: Optional[int] = Field(default=None, ge=1, le=1000)
    enable_hyde: Optional[bool] = None
    enable_mcp: Optional[bool] = None


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    session_id: Optional[str] = None
    knowledge_group_id: Optional[str] = None
    options: Optional[RetrievalOptions] = None


class RetrievalDebugRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    knowledge_group_id: Optional[str] = None
    options: Optional[RetrievalOptions] = None


class CitationItem(BaseModel):
    chunk_id: Optional[str] = None
    doc_id: Optional[str] = None
    doc_name: str = ""
    page_no: Optional[int] = None
    type: str = "text"
    score: float = 0.0
    rank: int = 1
    snippet: str = ""
    url: str = ""
    image_url: Optional[str] = None
    images: list[dict[str, Any]] = Field(default_factory=list)


class RetrievalInfo(BaseModel):
    routes: list[str] = Field(default_factory=list)
    degraded_routes: list[str] = Field(default_factory=list)
    route_times: list[dict[str, Any]] = Field(default_factory=list)
    candidate_count: int = 0
    reranked_count: int = 0


class ChatData(BaseModel):
    session_id: str
    user_message_id: str = ""
    assistant_message_id: str = ""
    question: str = ""
    answer: str = ""
    citations: list[CitationItem] = Field(default_factory=list)
    fallback: bool = False
    fallback_reason: Optional[str] = None
    need_clarify: bool = False
    clarify_reason: Optional[str] = None
    retrieval: RetrievalInfo = Field(default_factory=RetrievalInfo)
    usage: dict[str, int] = Field(default_factory=dict)
    latency_ms: int = 0
    created_at: str = ""


class SessionInfo(BaseModel):
    id: str
    title: str = "新会话"
    knowledge_group_id: Optional[str] = None
    knowledge_group_name: Optional[str] = None
    message_count: int = 0
    last_message_preview: Optional[str] = None
    last_message_at: Optional[str] = None
    created_at: str = ""
    updated_at: str = ""


class MessageInfo(BaseModel):
    id: str
    session_id: str
    role: str
    content: str = ""
    citations: list[CitationItem] = Field(default_factory=list)
    status: str = "completed"
    latency_ms: Optional[int] = None
    created_at: str = ""


class SessionCreate(BaseModel):
    title: Optional[str] = None
    knowledge_group_id: Optional[str] = None


class SessionRename(BaseModel):
    title: str = Field(min_length=1, max_length=100)
