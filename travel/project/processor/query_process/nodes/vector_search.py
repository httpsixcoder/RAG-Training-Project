"""Milvus 混合向量召回节点（旅游 RAG 版）。

- 不再按商品名过滤；改为可选 knowledge_group_id 过滤；
- 输出统一 Candidate 结构（含 doc_id/page_no/source_path/type）；
- 单路失败仅记录 error 并返回空结果，由服务层标记 degraded_routes。
"""

from __future__ import annotations

import time
from typing import Any

from processor.query_process.base import BaseNode
from processor.query_process.candidate import normalize_hit
from processor.query_process.state import QueryGraphState
from utils.client.ai_clients import AIClients
from utils.client.storage_clients import StorageClients
from utils.embedding_util import generate_bge_m3_hybrid_vectors
from utils.milvus_util import create_hybrid_search_requests, execute_hybrid_search_query


class VectorSearchNode(BaseNode):
    name = "search_embedding"

    def __init__(self, config=None, embedding_client: Any = None, milvus_client: Any = None):
        super().__init__(config)
        self._embedding_client = embedding_client
        self._milvus_client = milvus_client

    def process(self, state: QueryGraphState) -> dict[str, Any]:
        started = time.time()
        query = (state.get("rewritten_query") or state.get("original_query") or "").strip()
        opts = state.get("options") or {}
        # 混合检索（dense+sparse）每路固定取前 N 条，N 由配置硬上限兜住
        limit = max(1, min(
            int(opts.get("top_k") or self.config.embedding_search_limit),
            int(self.config.embedding_search_limit),
        ))
        stats: dict[str, Any] = {"enabled": True, "candidate_count": 0, "latency_ms": 0, "error": None}

        if not query:
            stats["error"] = "empty_query"
            return {"embedding_chunks": [], "vector_stats": stats}

        try:
            ef = self._embedding_client or state.get("_embedding_client") or AIClients.get_bge_m3_client()
            milvus = self._milvus_client or state.get("_milvus_client") or StorageClients.get_milvus_client()
            vectors = generate_bge_m3_hybrid_vectors(ef, [query], is_query=True)

            expr, expr_params = None, None
            group_id = state.get("knowledge_group_id")
            if group_id:
                expr, expr_params = "knowledge_group_id == {gid}", {"gid": str(group_id)}

            requests = create_hybrid_search_requests(
                dense_vector=vectors["dense"][0],
                sparse_vector=vectors["sparse"][0],
                expr=expr,
                expr_params=expr_params,
                limit=limit,
            )
            result = execute_hybrid_search_query(
                milvus_client=milvus,
                collection_name=self.config.chunks_collection,
                search_requests=requests,
                limit=limit,
                output_fields=[
                    "chunk_id", "doc_id", "doc_name", "page_no", "source_path",
                    "type", "text", "content", "title", "image_url", "knowledge_group_id",
                ],
            )
            groups = result if isinstance(result, list) else []
            hits = groups[0] if groups and isinstance(groups[0], list) else groups
            candidates = [normalize_hit(hit, "vector", rank) for rank, hit in enumerate(hits or [], start=1)]
            candidates = [c for c in candidates if c.get("text") or c.get("chunk_id")]
            stats["candidate_count"] = len(candidates)
            return {"embedding_chunks": candidates, "vector_stats": stats}
        except Exception as exc:
            stats["error"] = str(exc)
            self.logger.warning(f"向量检索失败，降级为空结果: {exc}")
            return {"embedding_chunks": [], "vector_stats": stats}
        finally:
            stats["latency_ms"] = int((time.time() - started) * 1000)
