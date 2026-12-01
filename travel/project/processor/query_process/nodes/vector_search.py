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
from utils.spot_meta import build_city_expr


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

            base_expr, expr_params = None, None
            group_id = state.get("knowledge_group_id")
            if group_id:
                base_expr, expr_params = "knowledge_group_id == {gid}", {"gid": str(group_id)}

            # 以景点为组织维度：先用识别出的目的地收敛范围，避免跨城市噪声
            cities = list(state.get("filter_cities") or [])
            city_expr = build_city_expr(cities) if (
                cities and getattr(self.config, "enable_spot_filter", True)
            ) else ""
            min_hits = int(getattr(self.config, "spot_filter_min_hits", 3))

            def _search(use_city_filter: bool) -> list[dict[str, Any]]:
                expr = base_expr
                if use_city_filter and city_expr:
                    expr = f"({expr}) and {city_expr}" if expr else city_expr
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
                        "city", "spots", "section", "section_type",
                    ],
                )
                groups = result if isinstance(result, list) else []
                hits = groups[0] if groups and isinstance(groups[0], list) else groups
                items = [
                    normalize_hit(hit, "vector", rank)
                    for rank, hit in enumerate(hits or [], start=1)
                ]
                return [c for c in items if c.get("text") or c.get("chunk_id")]

            filtered = bool(city_expr)
            candidates = _search(filtered)
            stats["spot_filter"] = {"applied": filtered, "degraded": False, "cities": cities}

            # 收敛过窄（识别偏差 / 该目的地语料不足）时退回全库，宁可放宽也不能空手
            if filtered and len(candidates) < min_hits:
                fallback = _search(False)
                seen = {c.get("chunk_id") for c in candidates}
                candidates += [c for c in fallback if c.get("chunk_id") not in seen]
                candidates = candidates[:limit]
                for idx, item in enumerate(candidates, start=1):
                    item["rank"] = idx
                stats["spot_filter"].update({
                    "degraded": True,
                    "reason": "too_few_hits",
                    "filtered_hits": len(seen),
                })
                self.logger.info(
                    f"城市收敛命中仅 {len(seen)} 条（<{min_hits}），已退回全库检索: cities={cities}"
                )

            stats["candidate_count"] = len(candidates)
            return {"embedding_chunks": candidates, "vector_stats": stats}
        except Exception as exc:
            stats["error"] = str(exc)
            self.logger.warning(f"向量检索失败，降级为空结果: {exc}")
            return {"embedding_chunks": [], "vector_stats": stats}
        finally:
            stats["latency_ms"] = int((time.time() - started) * 1000)
