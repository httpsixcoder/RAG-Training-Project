"""BGE-M3 重排节点（旅游 RAG 版）。

- 融合 RRF 本地结果与 MCP 联网结果后统一重排；
- 重排不可用时退化为按 RRF/向量分排序，不抛异常阻断问答；
- 输出统一 Candidate（含 Citation 所需字段），按 top_n 截断。
"""

from __future__ import annotations

from typing import Any

from processor.query_process.base import BaseNode
from processor.query_process.candidate import dedupe, finalize_scores
from processor.query_process.state import QueryGraphState
from utils.client.ai_clients import AIClients


class RerankNode(BaseNode):
    name = "rerank"

    def __init__(self, config=None, rerank_client: Any = None):
        super().__init__(config)
        self._rerank_client = rerank_client

    def _backend(self) -> str:
        backend = str(getattr(self.config, "rerank_backend", "api") or "api").strip().lower()
        return backend if backend in ("api", "local", "off") else "api"

    def _score(self, query: str, candidates: list[dict[str, Any]],
               state: QueryGraphState) -> list[float]:
        """按配置的重排后端打分；返回与 candidates 同序的分数。"""
        texts = [str(c.get("text") or c.get("content") or "") for c in candidates]
        pairs = [(query, text) for text in texts]
        injected = state.get("_rerank_fn") or self._rerank_client
        backend = self._backend()

        if injected is not None:
            raw = injected(pairs) if callable(injected) else injected.compute_score(
                sentence_pairs=pairs, normalize=True
            )
        elif backend == "api":
            raw = AIClients.get_cloud_rerank_client().rank(query, texts)
        else:
            reranker = AIClients.get_bge_m3_rerank_client()
            raw = reranker.compute_score(sentence_pairs=pairs, normalize=True)

        if isinstance(raw, (float, int)):
            raw = [raw]
        scores = [float(score) for score in raw]
        if len(scores) != len(candidates):
            raise ValueError(f"rerank 分数数量 {len(scores)} 与候选数 {len(candidates)} 不一致")
        return scores

    def process(self, state: QueryGraphState) -> dict[str, Any]:
        query = (state.get("rewritten_query") or state.get("original_query") or "").strip()
        local = state.get("rrf_chunks") or []
        web = state.get("web_search_docs") or []
        candidates = dedupe([*local, *web])
        candidates = [c for c in candidates if (c.get("text") or c.get("content") or "").strip()]
        backend = self._backend()

        stats: dict[str, Any] = {
            "local_count": len(local), "web_count": len(web),
            "backend": backend, "rerank_used": False, "error": None,
        }
        if not candidates:
            stats["selected_count"] = 0
            return {"reranked_docs": [], "rerank_stats": stats}

        if backend == "off":
            stats["error"] = "rerank_backend=off"
            candidates = self._fallback_order(candidates)
        else:
            try:
                scores = self._score(query, candidates, state)
                candidates = finalize_scores(candidates, scores)
                stats["rerank_used"] = True
            except Exception as exc:
                stats["error"] = str(exc)
                self.logger.warning(f"重排不可用，按召回分排序: {exc}")
                candidates = self._fallback_order(candidates)

        threshold = float(
            self.config.min_rerank_score_api if backend == "api" else self.config.min_rerank_score
        )
        candidates = [c for c in candidates if c["score"] >= threshold]
        top_n = int((state.get("options") or {}).get("top_n") or self.config.top_n)
        top_n = max(1, min(top_n, int(self.config.rerank_max_top_k), 20))
        candidates = candidates[:top_n]
        for rank, item in enumerate(candidates, start=1):
            item["rank"] = rank

        stats["selected_count"] = len(candidates)
        stats["threshold"] = threshold
        stats["top_n"] = top_n
        return {"reranked_docs": candidates, "rerank_stats": stats}

    @staticmethod
    def _fallback_order(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """重排不可用时按召回分排序，并归一化到 0~1。"""
        for item in candidates:
            item["score"] = float(
                item.get("rrf_score") or item.get("vector_score") or item.get("score") or 0.0
            )
        # RRF 原始分通常远小于 1，归一化后避免被阈值全部过滤
        max_score = max((c["score"] for c in candidates), default=0.0)
        if max_score > 0:
            for item in candidates:
                item["score"] = item["score"] / max_score
        return finalize_scores(candidates, [c["score"] for c in candidates])
