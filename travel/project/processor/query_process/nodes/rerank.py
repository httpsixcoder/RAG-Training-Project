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
from utils.text_clean import clean_chunk_text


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
        """按配置的重排后端打分；返回与 candidates 同序的分数。

        打分前先剥掉 chunk 里重复的页眉/元数据模板：这段噪声每块都有，
        会把"真正回答问题的正文"稀释掉（实测同一段答案 0.50 → 0.55 以上）。
        """
        texts = [clean_chunk_text(str(c.get("text") or c.get("content") or "")) for c in candidates]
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
        gap_abs = float(
            self.config.rerank_gap_abs_api if backend == "api" else self.config.rerank_gap_abs
        )
        min_keep, max_keep = self._keep_range(state)
        # 1) 阈值做"软过滤"：过滤后不足 min_keep 时按高分补齐，保证最少条数
        passed = [c for c in candidates if c["score"] >= threshold]
        if len(passed) < min_keep:
            passed = candidates[:min_keep]

        # 2) 来源配额：本地语料保底，联网结果最多占 web_quota 条
        web_quota = self._web_quota(max_keep)
        if web_quota >= max_keep:
            # 配额关闭：沿用"动态断崖截断"
            candidates, cliff = self._cliff_cut(passed, min_keep, max_keep, gap_abs)
            quota_stats: dict[str, Any] = {"enabled": False}
        else:
            candidates, quota_stats = self._select_by_source(passed, min_keep, max_keep, web_quota)
            # 断崖仍作为可观测指标记录（不再直接决定条数，避免把唯一的本地命中切掉）
            _, cliff = self._cliff_cut(passed, min_keep, max_keep, gap_abs)

        for rank, item in enumerate(candidates, start=1):
            item["rank"] = rank

        stats["selected_count"] = len(candidates)
        stats["threshold"] = threshold
        stats["min_keep"] = min_keep
        stats["max_keep"] = max_keep
        stats["cliff"] = cliff
        stats["source_quota"] = quota_stats
        return {"reranked_docs": candidates, "rerank_stats": stats}

    def _web_quota(self, max_keep: int) -> int:
        """最终上下文允许的联网结果条数（>= max_keep 表示不启用配额）。"""
        try:
            quota = int(getattr(self.config, "web_max_in_context", 2))
        except (TypeError, ValueError):
            quota = 2
        return max(0, min(quota, max_keep))

    def _select_by_source(
        self, candidates: list[dict[str, Any]], min_keep: int, max_keep: int, web_quota: int
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """按来源配额挑选最终上下文。

        规则（云端 rerank 给网页 0.8+、给语料 0.5 左右，不配额时语料会被整条挤掉）：
        1. 本地语料先占 ``max_keep - web_quota`` 个名额，按分数取；
        2. 联网结果最多 ``web_quota`` 条，按分数取；
        3. 名额没满时用剩余高分项补齐，联网总数仍不超过配额；
        4. 本地全部低于 ``local_min_score_for_context`` 时不硬塞，退回纯联网结果。
        """
        floor = 0.0
        try:
            floor = float(getattr(self.config, "local_min_score_for_context", 0.25) or 0.0)
        except (TypeError, ValueError):
            floor = 0.0

        def is_web(item: dict[str, Any]) -> bool:
            return str(item.get("type") or "").lower() == "web"

        local = [c for c in candidates if not is_web(c)]
        web = [c for c in candidates if is_web(c)]
        local_ok = [c for c in local if float(c.get("score") or 0) >= floor]

        stats: dict[str, Any] = {
            "enabled": True, "web_quota": web_quota, "local_floor": floor,
            "local_available": len(local), "web_available": len(web),
        }

        if not local_ok:
            picked = web[:max_keep] or local[:max_keep]
            stats.update({"local_kept": 0, "web_kept": len(picked), "degraded": "no_local_above_floor"})
            return picked, stats

        local_slots = max(1, max_keep - web_quota)
        merged: list[dict[str, Any]] = local_ok[:local_slots]
        merged.extend(web[:web_quota])

        # 补齐：本地条数不足时用剩余候选填满，联网仍受配额约束；
        # 低于 local_floor 的候选只在"还没凑够 min_keep"时才允许补位，避免塞噪声。
        if len(merged) < max_keep:
            used = {id(item) for item in merged}
            web_used = sum(1 for item in merged if is_web(item))
            for item in candidates:
                if len(merged) >= max_keep:
                    break
                if id(item) in used:
                    continue
                if is_web(item) and web_used >= web_quota:
                    continue
                if float(item.get("score") or 0) < floor and len(merged) >= min_keep:
                    break
                merged.append(item)
                used.add(id(item))
                if is_web(item):
                    web_used += 1

        merged.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
        merged = merged[:max_keep]
        stats.update({
            "local_kept": sum(1 for item in merged if not is_web(item)),
            "web_kept": sum(1 for item in merged if is_web(item)),
        })
        return merged, stats

    def _keep_range(self, state: QueryGraphState) -> tuple[int, int]:
        """最终保留条数区间：最少 min_keep，最多 min(max_keep, max_top_k, 请求 top_n)。"""
        requested = int((state.get("options") or {}).get("top_n") or self.config.top_n)
        max_keep = min(
            int(self.config.rerank_max_keep),
            int(self.config.rerank_max_top_k),
            max(1, requested),
            20,
        )
        min_keep = max(1, min(int(self.config.rerank_min_keep), max_keep))
        return min_keep, max_keep

    def _cliff_cut(
        self, candidates: list[dict[str, Any]], min_keep: int, max_keep: int, gap_abs: float
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """按"第一断崖"截断。

        在分数降序的前 max_keep 条里自上而下扫，第一个同时满足
        ``落差 >= gap_abs`` 且 ``相对跌幅 >= gap_ratio`` 的位置即为断崖，
        断崖以上保留；结果再夹到 [min_keep, max_keep]。
        """
        window = candidates[:max_keep]
        count = len(window)
        if count <= min_keep:
            return window, {"cut": count, "reason": "too_few", "gap": None, "index": None}

        gap_ratio = float(self.config.rerank_gap_ratio)
        for index in range(count - 1):
            gap = float(window[index]["score"]) - float(window[index + 1]["score"])
            base = abs(float(window[index]["score"])) or 1e-6
            if gap >= gap_abs and gap / base >= gap_ratio:
                cut = max(min_keep, min(index + 1, max_keep))
                return window[:cut], {
                    "cut": cut,
                    "reason": "cliff",
                    "gap": round(gap, 4),
                    "index": index + 1,
                }
        return window, {"cut": count, "reason": "no_cliff", "gap": None, "index": None}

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
