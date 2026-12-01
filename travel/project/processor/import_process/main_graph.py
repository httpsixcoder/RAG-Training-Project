"""导入流程主图（LangGraph）。

节点链路：
    entry → (pdf_to_md | md_img) → document_split
          → item_name_recognition → bge_embedding → import_milvus → END

对外提供 ``run_import`` 供服务层/后台任务调用，自动维护任务状态与进度。
"""

from __future__ import annotations

from typing import Any

from langgraph.constants import END
from langgraph.graph.state import CompiledStateGraph, StateGraph

from processor.import_process.nodes.bge_embedding import BgeEmbeddingNode
from processor.import_process.nodes.document_split import DocumentSplitNode
from processor.import_process.nodes.entry import EntryNode
from processor.import_process.nodes.import_milvus import ImportMilvusNode
from processor.import_process.nodes.item_name_recognition import ItemNameRecognitionNode
from processor.import_process.nodes.md_img import MdImgNode
from processor.import_process.nodes.pdf_to_md import PdfToMdNode
from processor.import_process.progress import get_progress_store
from processor.import_process.state import ImportGraphState, create_default_state


def import_router(state: ImportGraphState) -> str:
    """入口节点后的路由：所有输入统一先进入解析节点归一化 md_content。

    PDF 在解析节点内调用 MinerU；MD 直接读取；图片构造引用型 Markdown。
    """
    if state.get("is_md_read_enabled") or state.get("is_pdf_read_enabled"):
        return "pdf_to_md_node"
    return END


def create_import_graph() -> CompiledStateGraph:
    """编译导入图。"""
    graph = StateGraph(ImportGraphState)

    nodes = {
        "entry_node": EntryNode(),
        "pdf_to_md_node": PdfToMdNode(),
        "md_img_node": MdImgNode(),
        "document_split_node": DocumentSplitNode(),
        "item_name_recognition_node": ItemNameRecognitionNode(),
        "bge_embedding_node": BgeEmbeddingNode(),
        "import_milvus_node": ImportMilvusNode(),
    }
    for name, node in nodes.items():
        graph.add_node(name, node)

    graph.set_entry_point("entry_node")
    graph.add_conditional_edges("entry_node", import_router, {
        "pdf_to_md_node": "pdf_to_md_node",
        END: END,
    })
    graph.add_edge("pdf_to_md_node", "md_img_node")
    graph.add_edge("md_img_node", "document_split_node")
    graph.add_edge("document_split_node", "item_name_recognition_node")
    graph.add_edge("item_name_recognition_node", "bge_embedding_node")
    graph.add_edge("bge_embedding_node", "import_milvus_node")
    graph.add_edge("import_milvus_node", END)
    return graph.compile()


# 全局图实例（节点为无状态配置对象，可复用）
kb_import_graph = graph_compiled = create_import_graph()


def run_import(state: ImportGraphState, graph: CompiledStateGraph | None = None) -> ImportGraphState:
    """执行完整导入链路，并维护任务状态。

    Args:
        state: 由 create_default_state 生成、含 task_id 的状态。
        graph: 可注入的图实例，便于测试。

    Returns:
        最终状态（含 chunks / indexed_chunk_ids / 统计信息）。

    Raises:
        节点异常原样抛出，调用方（后台任务）负责记录失败。
    """
    store = get_progress_store()
    task_id = state.get("task_id", "")
    store.start(task_id, state.get("doc_id", ""))

    final_state: ImportGraphState = state
    try:
        for snapshot in (graph or kb_import_graph).stream(state, stream_mode="values"):
            final_state = snapshot
        store.update_counts(
            task_id,
            chunk_count=len(final_state.get("indexed_chunk_ids") or []),
            image_count=final_state.get("image_count", 0),
            page_count=final_state.get("page_count", 0),
        )
        final_state["stage"] = "done"
        final_state["progress"] = 100
        store.succeed(task_id)
        return final_state
    except Exception as exc:
        store.fail(task_id, str(exc))
        raise


def import_result(state: ImportGraphState) -> dict[str, Any]:
    """把最终状态压缩为服务层需要的导入结果。"""
    return {
        "doc_id": state.get("doc_id", ""),
        "doc_name": state.get("doc_name", ""),
        "chunk_count": len(state.get("indexed_chunk_ids") or []),
        "image_count": state.get("image_count", 0),
        "page_count": state.get("page_count", 0),
        "stage": state.get("stage", "done"),
        "progress": state.get("progress", 100),
    }


if __name__ == "__main__":
    kb_import_graph.get_graph().print_ascii()
