"""旅游 RAG 查询流程图。

    start → spot_recognition ─┬→ (认不出景点) ──────────────→ answer(澄清话术) → end
                              └→ multi_search ┬→ vector ─┐
                                              ├→ hyde ───┼→ join → rrf → rerank → answer → end
                                              └→ mcp ────┘

三路检索可独立开关、独立降级；任何一路失败都不阻断主链路。
识别不出景点/城市时短路到答案节点，只回澄清话术，不做检索与生成。
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph

from processor.query_process.config import get_config
from processor.query_process.nodes.answer_output import AnswerOutputNode
from processor.query_process.nodes.hyde_search import HyDeSearchNode
from processor.query_process.nodes.item_name_confirm import ItemNameConfirmNode
from processor.query_process.nodes.rerank import RerankNode
from processor.query_process.nodes.rrf import RrfNode
from processor.query_process.nodes.vector_search import VectorSearchNode
from processor.query_process.nodes.web_search_mcp import WebSearchMcpNode
from processor.query_process.state import QueryGraphState


def router(state: QueryGraphState) -> str:
    """识别节点只在显式短路时直达答案节点；正常走三路检索。"""
    if state.get("short_circuit"):
        return "answer_output"
    return "multi_search"


def search_routes(state: QueryGraphState) -> list[str]:
    """按本次请求 options 决定启用哪几路检索（至少保留向量路）。"""
    opts: dict[str, Any] = state.get("options") or {}
    config = get_config()
    routes = ["search_embedding"]
    if opts.get("enable_hyde", config.enable_hyde):
        routes.append("search_embedding_hyde")
    if opts.get("enable_mcp", config.enable_mcp):
        routes.append("web_search_mcp")
    return routes


def create_query_grapy() -> CompiledStateGraph:
    """创建查询图（保留旧函数名以兼容调用方）。"""
    graph = StateGraph(QueryGraphState)
    nodes = {
        "item_name_confirm": ItemNameConfirmNode(),
        "multi_search": lambda x: x,
        "search_embedding": VectorSearchNode(),
        "search_embedding_hyde": HyDeSearchNode(),
        "web_search_mcp": WebSearchMcpNode(),
        "join": lambda x: {},
        "rrf": RrfNode(),
        "rerank": RerankNode(),
        "answer_output": AnswerOutputNode(),
    }
    for name, node in nodes.items():
        graph.add_node(name, node)

    graph.set_entry_point("item_name_confirm")
    graph.add_conditional_edges("item_name_confirm", router, {
        "answer_output": "answer_output",
        "multi_search": "multi_search",
    })
    graph.add_conditional_edges("multi_search", search_routes, {
        "search_embedding": "search_embedding",
        "search_embedding_hyde": "search_embedding_hyde",
        "web_search_mcp": "web_search_mcp",
    })
    for name in ("search_embedding", "search_embedding_hyde", "web_search_mcp"):
        graph.add_edge(name, "join")
    graph.add_edge("join", "rrf")
    graph.add_edge("rrf", "rerank")
    graph.add_edge("rerank", "answer_output")
    graph.add_edge("answer_output", END)
    return graph.compile()


# 兼容旧变量名
create_query_graph = create_query_grapy
query_app = create_query_grapy()
