"""查询流程状态定义（旅游 RAG 版）。

保留旧字段名以便历史代码兼容；新增旅游 RAG 契约需要的字段：
景点识别、检索统计、引用、兜底、使用量、SSE 所需 ID 等。
"""

from __future__ import annotations

import copy
from typing import Any, TypedDict


class QueryGraphState(TypedDict):
    # 会话与任务
    session_id: str
    task_id: str
    message_id: str
    user_message_id: str
    assistant_message_id: str

    # 输入与改写
    original_query: str
    rewritten_query: str
    history: list
    knowledge_group_id: str | None
    options: dict[str, Any]

    # 检索各路结果（统一 Candidate 结构，字段见 candidate.py）
    embedding_chunks: list
    hyde_embedding_chunks: list
    web_search_docs: list
    rrf_chunks: list
    reranked_docs: list

    # 生成与输出
    prompt: str
    answer: str
    citations: list
    fallback: bool
    fallback_reason: str | None
    usage: dict[str, int]
    latency_ms: int

    # 检索诊断
    route_stats: dict[str, Any]
    recognition_stats: dict[str, Any]
    vector_stats: dict[str, Any]
    hyde_stats: dict[str, Any]
    mcp_stats: dict[str, Any]
    rrf_stats: dict[str, Any]
    rerank_stats: dict[str, Any]
    candidate_count: int
    reranked_count: int
    short_circuit: bool
    # 提问信息不足（认不出景点/城市）：短路到答案节点，只回澄清话术，不检索不生成
    need_clarify: bool
    clarify_reason: str | None
    _rerank_fn: Any
    _embedding_client: Any
    _milvus_client: Any
    _llm_client: Any
    _search_fn: Any

    # 兼容旧字段：语义变为「识别出的旅游主题/景点」
    item_names: list
    spots: list
    # spots 折叠出的目的地（city），用于在 Milvus 里按景点收敛检索范围
    filter_cities: list

    is_stream: bool


DEFAULT_STATE: QueryGraphState = {
    "session_id": "",
    "task_id": "",
    "message_id": "",
    "user_message_id": "",
    "assistant_message_id": "",
    "original_query": "",
    "rewritten_query": "",
    "history": [],
    "knowledge_group_id": None,
    "options": {},
    "embedding_chunks": [],
    "hyde_embedding_chunks": [],
    "web_search_docs": [],
    "rrf_chunks": [],
    "reranked_docs": [],
    "prompt": "",
    "answer": "",
    "citations": [],
    "fallback": False,
    "fallback_reason": None,
    "usage": {},
    "latency_ms": 0,
    "route_stats": {},
    "recognition_stats": {},
    "vector_stats": {},
    "hyde_stats": {},
    "mcp_stats": {},
    "rrf_stats": {},
    "rerank_stats": {},
    "candidate_count": 0,
    "reranked_count": 0,
    "item_names": [],
    "spots": [],
    "filter_cities": [],
    "short_circuit": False,
    "need_clarify": False,
    "clarify_reason": None,
    "_rerank_fn": None,
    "_embedding_client": None,
    "_milvus_client": None,
    "_llm_client": None,
    "_search_fn": None,
    "is_stream": False,
}


def create_default_state(**overrides: Any) -> QueryGraphState:
    state: dict[str, Any] = copy.deepcopy(DEFAULT_STATE)
    state.update(overrides)
    # 历史别名同步
    if "spots" in overrides and "item_names" not in overrides:
        state["item_names"] = list(overrides["spots"] or [])
    if "item_names" in overrides and "spots" not in overrides:
        state["spots"] = list(overrides["item_names"] or [])
    return state  # type: ignore[return-value]


def get_default_state() -> QueryGraphState:
    return copy.deepcopy(DEFAULT_STATE)


graph_default_state = DEFAULT_STATE
