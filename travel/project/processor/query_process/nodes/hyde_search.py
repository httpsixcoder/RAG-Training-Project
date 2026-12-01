"""HyDE 假设答案检索节点（旅游 RAG 版）。

- Prompt 从技术文档改为旅游攻略片段；
- 生成失败时退化为直接用改写后问题检索，不阻断主链路；
- 输出统一 Candidate 结构并记录本路统计。
"""

from __future__ import annotations

import time
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from processor.query_process.base import BaseNode
from processor.query_process.candidate import normalize_hit
from processor.query_process.state import QueryGraphState
from prompt.query_prompt import HYDE_SYSTEM_PROMPT, HYDE_USER_PROMPT_TEMPLATE
from utils.client.ai_clients import AIClients
from utils.client.storage_clients import StorageClients
from utils.embedding_util import generate_bge_m3_hybrid_vectors
from utils.milvus_util import create_hybrid_search_requests, execute_hybrid_search_query
from utils.spot_meta import build_city_expr


class HyDeSearchNode(BaseNode):
    name = "search_embedding_hyde"

    def __init__(self, config=None, llm_client: Any = None,
                 embedding_client: Any = None, milvus_client: Any = None):
        super().__init__(config)
        self._llm_client = llm_client
        self._embedding_client = embedding_client
        self._milvus_client = milvus_client

    def _hypothetical_answer(self, rewritten: str, spots: list[str], state: QueryGraphState) -> tuple[str, str | None]:
        if self.config.enable_spot_recognition:
            try:
                llm = self._llm_client or state.get("_llm_client") or AIClients.get_llm_openai(response_format=False)
                prompt = HYDE_USER_PROMPT_TEMPLATE.format(
                    spots="、".join(spots) or "未指定", rewritten_query=rewritten,
                )
                answer = str(getattr(llm, "invoke")([
                    SystemMessage(content=HYDE_SYSTEM_PROMPT),
                    HumanMessage(content=prompt),
                ]).content or "").strip()
                if answer:
                    return answer, None
            except Exception as exc:
                self.logger.warning(f"HyDE 生成失败，使用原问题检索: {exc}")
                return rewritten, str(exc)
        return rewritten, None

    def process(self, state: QueryGraphState) -> dict[str, Any]:
        started = time.time()
        rewritten = (state.get("rewritten_query") or state.get("original_query") or "").strip()
        stats: dict[str, Any] = {"enabled": True, "candidate_count": 0, "latency_ms": 0, "error": None}

        if not rewritten:
            stats["error"] = "empty_query"
            return {"hyde_embedding_chunks": [], "hyde_stats": stats}

        try:
            hyde_answer, llm_error = self._hypothetical_answer(rewritten, state.get("spots") or [], state)
            if llm_error and len(hyde_answer) == len(rewritten):
                stats["degraded_reason"] = "hyde_llm_failed"
            content = f"{rewritten}\n{hyde_answer}"[:2000]

            ef = self._embedding_client or state.get("_embedding_client") or AIClients.get_bge_m3_client()
            milvus = self._milvus_client or state.get("_milvus_client") or StorageClients.get_milvus_client()
            vectors = generate_bge_m3_hybrid_vectors(ef, [content], is_query=True)

            base_expr, expr_params = None, None
            if state.get("knowledge_group_id"):
                base_expr, expr_params = "knowledge_group_id == {gid}", {"gid": str(state["knowledge_group_id"])}

            # HyDE 路同样固定取前 N 条，与混合检索保持同口径
            limit = max(1, min(
                int((state.get("options") or {}).get("top_k") or self.config.hyde_search_limit),
                int(self.config.hyde_search_limit),
            ))

            # 与向量路共用同一套景点收敛口径，避免两路范围不一致导致 RRF 打架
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
                    normalize_hit(hit, "hyde", rank)
                    for rank, hit in enumerate(hits or [], start=1)
                ]
                return [c for c in items if c.get("text") or c.get("chunk_id")]

            filtered = bool(city_expr)
            candidates = _search(filtered)
            stats["spot_filter"] = {"applied": filtered, "degraded": False, "cities": cities}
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

            stats["candidate_count"] = len(candidates)
            stats["hyde_answer_preview"] = hyde_answer[:120]
            return {"hyde_embedding_chunks": candidates, "hyde_stats": stats}
        except Exception as exc:
            stats["error"] = str(exc)
            self.logger.warning(f"HyDE 检索失败，降级为空结果: {exc}")
            return {"hyde_embedding_chunks": [], "hyde_stats": stats}
        finally:
            stats["latency_ms"] = int((time.time() - started) * 1000)
