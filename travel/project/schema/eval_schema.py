"""评估模块请求模型（对齐 03_评估模块API.md）。"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class DatasetGenerateRequest(BaseModel):
    name: Optional[str] = None
    description: str = ""
    knowledge_group_id: Optional[str] = None
    case_count: int = Field(default=20, ge=1, le=200)


class EvalConfigSchema(BaseModel):
    top_k: Optional[int] = Field(default=None, ge=1, le=100)
    top_n: Optional[int] = Field(default=None, ge=1, le=20)
    rrf_k: Optional[int] = Field(default=None, ge=1, le=1000)
    enable_hyde: Optional[bool] = None
    enable_mcp: Optional[bool] = None
    llm_model: Optional[str] = None
    embedding_model: Optional[str] = None
    chunk_size: Optional[int] = Field(default=None, ge=200, le=2000)
    chunk_overlap: Optional[int] = Field(default=None, ge=0)


class EvalRunCreate(BaseModel):
    name: Optional[str] = None
    dataset_id: str
    knowledge_group_id: Optional[str] = None
    config: Optional[EvalConfigSchema] = None


class PressureRequest(BaseModel):
    """压测请求（前端 5 并发流式问答）。"""

    concurrency: int = Field(default=5, ge=1, le=50)
    rounds: int = Field(default=1, ge=1, le=20)
    questions: Optional[list[str]] = None
    knowledge_group_id: Optional[str] = None


class DatasetGenerateInternal(BaseModel):
    """自动生成测试集的内部任务输入。"""

    dataset_id: str
    name: str
    description: str = ""
    knowledge_group_id: Optional[str] = None
    case_count: int = 20


def model_dump_exclude_none(model: Optional[BaseModel]) -> Optional[dict[str, Any]]:
    if model is None:
        return None
    return model.model_dump(exclude_none=True)
