"""RRF 融合节点（旅游 RAG 版）。

把向量路与 HyDE 路的 Candidate 按 RRF 融合，保留 doc_id/page_no/source_path
等引用元数据；MCP 结果不参与 RRF，单独进入重排。
"""

from __future__ import annotations

from typing import Any

from processor.query_process.base import BaseNode
from processor.query_process.candidate import rrf_merge
from processor.query_process.state import QueryGraphState


class RrfNode(BaseNode):
    name = "rrf"

    def process(self, state: QueryGraphState) -> dict[str, Any]:
        vector_chunks = state.get("embedding_chunks") or []
        hyde_chunks = state.get("hyde_embedding_chunks") or []
        rrf_k = int((state.get("options") or {}).get("rrf_k") or self.config.rrf_k)
        if rrf_k <= 0:
            rrf_k = self.config.rrf_k

        merged = rrf_merge(vector_chunks, hyde_chunks, rrf_k)
        # RRF 融合后只保留前 N 条进入重排
        max_results = max(1, min(
            int((state.get("options") or {}).get("top_k") or self.config.rrf_max_results),
            int(self.config.rrf_max_results),
        ))
        merged = merged[:max_results]
        return {
            "rrf_chunks": merged,
            "rrf_stats": {
                "vector_count": len(vector_chunks),
                "hyde_count": len(hyde_chunks),
                "merged_count": len(merged),
                "rrf_k": rrf_k,
            },
        }
