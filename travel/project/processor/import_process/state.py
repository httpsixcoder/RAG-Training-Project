"""导入流程状态类型定义。

对齐旅游 RAG 的接口契约：文档 ID、知识组、切块参数、阶段进度与
每个节点的处理前后摘要都随状态在节点之间传递。
"""

from __future__ import annotations

import copy
import uuid
from typing import Any, TypedDict


class ImportGraphState(TypedDict, total=False):
    """导入流程图状态（在 LangGraph 节点之间传递）。"""

    # ============ 任务 / 文档标识 ============
    task_id: str                 # 任务 ID，供前端轮询进度
    doc_id: str                  # 文档 ID，chunk 与对象存储的主键
    doc_name: str                # 文档展示名称
    knowledge_group_id: str      # 知识组 ID（空表示默认组）
    knowledge_group_name: str

    # ============ 输入与上传参数 ============
    import_file_path: str        # 本地落盘的原始文件路径
    file_dir: str                # 中间文件 / 备份目录
    file_ext: str                # pdf / md / jpg / ...
    source_path: str             # 原始文件在对象存储中的路径
    chunk_size: int              # 上传接口传入的切块大小
    chunk_overlap: int           # 上传接口传入的切块重叠
    enable_vlm: bool             # 是否调用 VLM 生成图片描述

    # ============ 分支控制 ============
    is_md_read_enabled: bool
    is_pdf_read_enabled: bool
    is_image_input: bool

    # ============ 解析路径 ============
    pdf_path: str
    md_path: str
    md_images_dir: str

    # ============ 内容数据 ============
    file_title: str
    md_content: str
    chunks: list[dict[str, Any]]
    image_meta: dict[str, dict[str, Any]]  # 图片名 -> {page_no, url, summary}
    doc_topic: str               # 文档主题/景点识别结果（原商品名节点复用）

    # ============ 统计与进度 ============
    page_count: int
    image_count: int
    pdf_parse_engine: str  # pypdf / mineru，便于排查解析链路
    stage: str
    progress: int
    error_message: str | None
    indexed_chunk_ids: list[str]


GRAPH_DEFAULT_STATE: ImportGraphState = {
    "task_id": "",
    "doc_id": "",
    "doc_name": "",
    "knowledge_group_id": "",
    "knowledge_group_name": "",
    "import_file_path": "",
    "file_dir": "",
    "file_ext": "",
    "source_path": "",
    "chunk_size": 0,
    "chunk_overlap": 0,
    "enable_vlm": False,
    "is_md_read_enabled": False,
    "is_pdf_read_enabled": False,
    "is_image_input": False,
    "pdf_path": "",
    "md_path": "",
    "md_images_dir": "",
    "file_title": "",
    "md_content": "",
    "chunks": [],
    "image_meta": {},
    "doc_topic": "",
    "page_count": 0,
    "image_count": 0,
    "stage": "uploaded",
    "progress": 0,
    "error_message": None,
    "indexed_chunk_ids": [],
}


def create_default_state(**overrides: Any) -> ImportGraphState:
    """创建默认状态，自动生成 ID 并支持覆盖。

    Examples:
        >>> state = create_default_state(import_file_path="doc.pdf")
        >>> bool(state["doc_id"]) and bool(state["task_id"])
        True
    """
    state: ImportGraphState = copy.deepcopy(GRAPH_DEFAULT_STATE)
    state["task_id"] = overrides.pop("task_id", None) or uuid.uuid4().hex
    state["doc_id"] = overrides.pop("doc_id", None) or uuid.uuid4().hex
    state.update(overrides)
    return state


def get_default_state() -> ImportGraphState:
    """获取默认状态副本（避免全局状态污染）。"""
    return create_default_state()
