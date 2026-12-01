"""导入模块 API 出入参模型（对齐 doc/3_开发文档/API接口文档/01_导入模块API.md）。"""

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class UploadResult(BaseModel):
    id: str
    task_id: str
    status: str = "pending"
    duplicated: bool = False


class UploadResultWithName(BaseModel):
    id: str
    doc_name: str
    status: str


class RetryResult(BaseModel):
    id: str
    task_id: str
    status: str = "pending"


class DocumentSummary(BaseModel):
    id: str
    doc_name: str
    doc_type: str = "pdf"
    file_ext: str
    file_size: int = 0
    file_hash: str = ""
    knowledge_group_id: str = ""
    knowledge_group_name: str = "默认知识组"
    status: str = "pending"
    stage: str = "uploaded"
    progress: int = 0
    chunk_count: int = 0
    image_count: int = 0
    page_count: int = 0
    error_message: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class DocumentStatus(BaseModel):
    id: str
    status: str
    stage: str
    progress: int
    task_id: str
    chunk_count: int = 0
    image_count: int = 0
    page_count: int = 0
    error_message: Optional[str] = None
    updated_at: Optional[str] = None
    # 节点级前后对比，前端可按需展示
    node_changes: list[dict[str, Any]] = Field(default_factory=list)
    stage_durations: dict[str, int] = Field(default_factory=dict)


class ChunkPreview(BaseModel):
    chunk_id: str
    chunk_index: int
    type: str
    page_no: int
    text_preview: str
    text_length: int
    image_url: Optional[str] = None


class PageResult(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[Any]
