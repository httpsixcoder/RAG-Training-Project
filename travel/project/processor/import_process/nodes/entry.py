"""入口节点：校验上传文件、归一化旅游 RAG 元数据、决定解析分支。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from processor.import_process.base import BaseNode, setup_logging
from processor.import_process.exceptions import FileProcessingError, ValidationError
from processor.import_process.state import ImportGraphState, create_default_state
from processor.import_process.progress import ImportStage

# 旅游 RAG 支持 PDF / 图片 / Markdown（前端允许上传 md）
ALLOWED_SUFFIXES = {".pdf", ".md", ".markdown", ".jpg", ".jpeg", ".png", ".webp"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


class EntryNode(BaseNode):
    """检测文件类型并设置处理标志，同时补全 doc_id / doc_name / source_path。"""

    name: str = "entry_node"

    def capture_before(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "import_file_path": state.get("import_file_path", ""),
            "doc_id": state.get("doc_id", ""),
            "doc_name": state.get("doc_name", ""),
            "knowledge_group_id": state.get("knowledge_group_id", ""),
            "file_ext": "",
            "flags": {},
        }

    def capture_after(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "import_file_path": state.get("import_file_path", ""),
            "doc_id": state.get("doc_id", ""),
            "doc_name": state.get("doc_name", ""),
            "knowledge_group_id": state.get("knowledge_group_id", ""),
            "file_ext": state.get("file_ext", ""),
            "source_path": state.get("source_path", ""),
            "flags": {
                "is_pdf_read_enabled": state.get("is_pdf_read_enabled", False),
                "is_md_read_enabled": state.get("is_md_read_enabled", False),
                "is_image_input": state.get("is_image_input", False),
            },
            "chunk_size": state.get("chunk_size", 0),
            "chunk_overlap": state.get("chunk_overlap", 0),
            "enable_vlm": state.get("enable_vlm", False),
        }

    def process(self, state: ImportGraphState) -> ImportGraphState:
        import_file_path = state.get("import_file_path")
        if not import_file_path:
            raise ValidationError(message="上传文件的路径为空", node_name=self.name)

        file_path = Path(import_file_path)
        if not file_path.exists():
            raise FileProcessingError(message=f"上传文件不存在：{import_file_path}", node_name=self.name)

        suffix = file_path.suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            raise ValidationError(
                message=f"不支持的文件类型 {suffix}，仅支持 PDF / 图片 / Markdown",
                node_name=self.name,
            )

        # 输出目录不存在时降级为原文件所在目录
        file_dir = state.get("file_dir") or str(file_path.parent)
        Path(file_dir).mkdir(parents=True, exist_ok=True)
        state["file_dir"] = file_dir

        # 旅游 RAG 元数据：ID 由 create_default_state 生成，这里只补充展示字段
        state["doc_id"] = state.get("doc_id") or ""
        if not state["doc_id"]:
            raise ValidationError(message="doc_id 未初始化", node_name=self.name)
        state["doc_name"] = state.get("doc_name") or file_path.name
        state["file_title"] = Path(state["doc_name"]).stem or file_path.stem
        state["file_ext"] = suffix.lstrip(".")
        state["source_path"] = state.get("source_path") or (
            f"{self.config.raw_docs_bucket}/{state['doc_id']}/{file_path.name}"
        )

        # 分支标志：PDF 走 MinerU；图片直接走图片分支；MD 直接切块
        state["is_pdf_read_enabled"] = suffix == ".pdf"
        state["is_md_read_enabled"] = suffix in {".md", ".markdown"}
        state["is_image_input"] = suffix in IMAGE_SUFFIXES
        if state["is_image_input"]:
            # 图片无需 MinerU，由 md_img 节点生成引用型 Markdown
            state["is_md_read_enabled"] = True

        state["pdf_path"] = str(file_path) if state["is_pdf_read_enabled"] else ""
        state["md_path"] = str(file_path) if state["is_md_read_enabled"] else ""

        # 切块/VLM 参数来自上传接口，缺省时取配置
        chunk_size = int(state.get("chunk_size") or 0)
        chunk_overlap = int(state.get("chunk_overlap") or 0)
        state["chunk_size"] = chunk_size if chunk_size > 0 else self.config.default_chunk_size
        state["chunk_overlap"] = (
            chunk_overlap if 0 <= chunk_overlap < state["chunk_size"] else self.config.default_chunk_overlap
        )
        state["enable_vlm"] = bool(state.get("enable_vlm", self.config.enable_vlm_default))

        state["stage"] = ImportStage.UPLOADED.value
        state["progress"] = 0
        self.report(state, 0, "文件类型校验完成，准备解析")
        return state


if __name__ == "__main__":
    setup_logging()
    test_state = create_default_state(
        import_file_path=r"G:\temp\travel_guide.pdf",
        file_dir=r"G:\temp\import_work",
    )
    result = EntryNode()(test_state)
    print(json.dumps(result, indent=4, ensure_ascii=False))
