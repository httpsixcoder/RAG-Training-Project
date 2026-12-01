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
from utils.client.storage_clients import StorageClients
from utils.context_guard import (
    anchor_hit,
    day_anchors,
    has_amount_near,
    is_price_query,
    local_covers,
    missing_names,
    needs_wide_context,
    price_gaps,
    relevance_hits,
)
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

        # 结构锚点加权："第五天"这类问题里，含 D5 的块要压过只讲总览的块
        candidates, stats["anchor"] = self._anchor_boost(candidates, query)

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

        # 2) 知识库优先：本地语料已覆盖该问题时，本次不再让网页进上下文
        passed, local_covered, stats["web_gate"] = self._web_gate(passed, query, state)

        # 3) 来源配额：本地语料保底，联网结果最多占 web_quota 条
        web_quota = self._web_quota(max_keep)
        if web_quota >= max_keep:
            # 配额关闭：沿用"动态断崖截断"
            candidates, cliff = self._cliff_cut(passed, min_keep, max_keep, gap_abs)
            quota_stats: dict[str, Any] = {"enabled": False}
        else:
            candidates, quota_stats = self._select_by_source(passed, min_keep, max_keep, web_quota)
            # 断崖仍作为可观测指标记录（不再直接决定条数，避免把唯一的本地命中切掉）
            _, cliff = self._cliff_cut(passed, min_keep, max_keep, gap_abs)

        # 4) 邻块扩散：命中块的前后邻居一起进上下文（小片检索、大片阅读）
        candidates, stats["neighbor"] = self._expand_neighbors(candidates, query, state)

        for rank, item in enumerate(candidates, start=1):
            item["rank"] = rank

        stats["selected_count"] = len(candidates)
        stats["threshold"] = threshold
        stats["min_keep"] = min_keep
        stats["max_keep"] = max_keep
        stats["cliff"] = cliff
        stats["source_quota"] = quota_stats
        stats["local_covered"] = local_covered
        return {"reranked_docs": candidates, "rerank_stats": stats}

    # ==================== 新增：锚点 / 网页准入 / 邻块扩散 ====================

    def _web_gate(self, candidates: list[dict[str, Any]], query: str,
                  state: QueryGraphState) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
        """本地已覆盖时剔除网页候选。

        云端 rerank 天然给网页高分（0.8+）而给语料 0.2 上下，只靠分数排序永远
        轮不到语料；但实测 1 条网页软文就足以把答案的数字带偏，所以这里用
        "本地首条是否对题"来准入网页，而不是用分数比大小。
        """
        web = [c for c in candidates if str(c.get("type") or "").lower() == "web"]
        if not web:
            return candidates, False, {"dropped": 0, "reason": "no_web"}
        try:
            gate = float(getattr(self.config, "web_gate_local_score", 0.30))
        except (TypeError, ValueError):
            gate = 0.30
        local = [c for c in candidates if str(c.get("type") or "").lower() != "web"]
        covered, why = local_covers(
            local, list(state.get("spots") or []), query, gate,
            list(state.get("filter_cities") or []),
        )
        if not covered:
            return candidates, False, {"dropped": 0, "reason": why}
        self.logger.info(f"本地语料已覆盖（{why}），本次丢弃 {len(web)} 条网页结果")
        return local, True, {"dropped": len(web), "reason": why}

    def _anchor_boost(self, candidates: list[dict[str, Any]],
                      query: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """命中同日程锚点的本地块加权，权重不改变来源结构。"""
        anchors = day_anchors(query)
        if not anchors:
            return candidates, {"anchors": [], "boosted": 0}
        try:
            boost = float(getattr(self.config, "anchor_boost", 0.08))
        except (TypeError, ValueError):
            boost = 0.08
        boosted = 0
        for item in candidates:
            if str(item.get("type") or "").lower() == "web":
                continue
            text = clean_chunk_text(str(item.get("text") or item.get("content") or ""))
            if anchor_hit(text, anchors):
                item["score"] = round(float(item.get("score") or 0.0) + boost, 6)
                item["anchor_hit"] = True
                boosted += 1
        candidates.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
        return candidates, {"anchors": sorted(anchors), "boosted": boosted}

    def _expand_neighbors(self, candidates: list[dict[str, Any]], query: str,
                          state: QueryGraphState) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """把命中块所在文档的**其它相关小节**补进上下文（兄弟块扩散）。

        旅游语料的答案天然分散：一张表在"特色菜"节、季节提示在"提示"节、
        电瓶车价格在"交通"节。只取命中的那一块，Context Recall 会稳定掉在
        0.6~0.8（实测 Q2 漏"电瓶车 10 到 40 元"、Q6 漏"索道预算 200 到 300 元"）。

        规则：
        1. 只有"需要宽上下文"的问题才扩（多子问 / 带日程锚点 / 非纯事实题），
           单点事实题（某景点门票多少）命中块本身就是完整答案，扩了只会稀释精确率；
        2. 只在**同一文档**内扩，不跨文档；
        3. 按问题关键词命中数排序，优先补真正相关的兄弟节；一块都不相关就不补。
        """
        stats: dict[str, Any] = {"enabled": False, "added": 0, "ids": []}
        if not bool(getattr(self.config, "neighbor_expand", True)):
            stats["reason"] = "disabled"
            return candidates, stats
        if not needs_wide_context(query):
            stats["reason"] = "narrow_query"
            return candidates, stats

        anchors = day_anchors(query)
        anchor_doc = next(
            (c for c in candidates
             if str(c.get("type") or "").lower() != "web" and ":" in str(c.get("chunk_id") or "")),
            None,
        )
        if anchor_doc is None:
            stats["reason"] = "no_local_anchor"
            return candidates, stats

        stats["enabled"] = True
        max_add = max(0, int(getattr(self.config, "neighbor_expand_max", 2) or 0))
        if max_add == 0:
            stats["reason"] = "max_zero"
            return candidates, stats

        chunk_id = str(anchor_doc.get("chunk_id"))
        doc_id, _, index_text = chunk_id.rpartition(":")
        if not index_text.isdigit():
            stats["reason"] = "bad_chunk_id"
            return candidates, stats
        index = int(index_text)

        try:
            client = state.get("_milvus_client") or StorageClients.get_milvus_client()
            rows = client.query(
                collection_name=self.config.chunks_collection,
                filter=f'doc_id == "{doc_id}"',
                output_fields=[
                    "chunk_id", "doc_id", "doc_name", "page_no", "source_path", "type",
                    "text", "content", "title", "image_url", "knowledge_group_id",
                    "city", "spots", "section", "section_type",
                ],
                limit=30,
            )
        except Exception as exc:
            stats["reason"] = f"query_error: {exc}"
            self.logger.warning(f"兄弟块扩散失败，跳过: {exc}")
            return candidates, stats

        existed = {str(c.get("chunk_id") or "") for c in candidates}
        scored_rows: list[dict[str, Any]] = []
        for row in rows or []:
            cid = str(row.get("chunk_id") or "")
            if not cid or cid in existed:
                continue
            text = clean_chunk_text(str(row.get("text") or row.get("content") or ""))
            if not text.strip():
                continue
            scored_rows.append({
                "chunk_id": cid,
                "doc_id": str(row.get("doc_id") or ""),
                "doc_name": str(row.get("doc_name") or "未命名文档"),
                "page_no": row.get("page_no"),
                "type": str(row.get("type") or "text"),
                "text": str(row.get("text") or row.get("content") or ""),
                "content": str(row.get("content") or row.get("text") or ""),
                "title": str(row.get("title") or ""),
                "source_path": str(row.get("source_path") or ""),
                "url": str(row.get("image_url") or ""),
                "image_url": row.get("image_url") or None,
                "knowledge_group_id": row.get("knowledge_group_id"),
                "city": str(row.get("city") or ""),
                "spots": str(row.get("spots") or ""),
                "section": str(row.get("section") or ""),
                "section_type": str(row.get("section_type") or ""),
                "route": anchor_doc.get("route") or "vector",
                "vector_score": 0.0,
                "rrf_score": 0.0,
                "rerank_score": None,
                "score": 0.0,
                "rank": 0,
                "expanded": True,
            })
        if not scored_rows:
            stats["reason"] = "no_sibling"
            return candidates, stats

        # 先判断"到底缺不缺信息"，再决定补哪一块。
        # 只按"这条是不是相关"去补，会把同文档的无关小节一起带进来（实测灵隐预约题被塞
        # "收费点位一览""一日路线建议"，丽江交通题被塞"走廊规划"），Context Precision 白掉。
        # 真正的判据是**信息缺口**：
        # - 问价格时，看"名字在但金额不在"（Q6 上下文里有"坐环保车到百龙天梯"却没有票价，
        #   按"实体是否存在"会误判成信息完备，模型只能答"不需要另外花钱"）；
        # - 其余问题看"问题点名的实体在不在上下文里"。
        anchor_score = float(anchor_doc.get("score") or 0.0)
        selected_text = " ".join(
            clean_chunk_text(str(c.get("text") or c.get("content") or "")) for c in candidates
        )
        sibling_text = " ".join(clean_chunk_text(item["text"]) for item in scored_rows)
        price_mode = is_price_query(query)
        gaps = (price_gaps(query, selected_text, sibling_text) if price_mode
                else missing_names(query, selected_text, sibling_text))
        anchor_gap = bool(anchors) and not any(
            anchor_hit(clean_chunk_text(str(c.get("text") or c.get("content") or "")), anchors)
            for c in candidates
        )
        stats["gaps"] = gaps[:6]
        stats["gap_mode"] = "price" if price_mode else "entity"
        if not gaps and not anchor_gap:
            stats["reason"] = "info_complete"
            return candidates, stats

        def _fills_gap(text: str) -> bool:
            """这一块是不是真的填上了缺口（问价格时还要求带金额）。"""
            if price_mode:
                return any(has_amount_near(text, gap) for gap in gaps)
            return any(gap in text for gap in gaps)

        picked = [
            item for item in scored_rows
            if _fills_gap(clean_chunk_text(item["text"]))
            or (anchor_gap and anchor_hit(clean_chunk_text(item["text"]), anchors))
        ]
        if not picked:
            stats["reason"] = "sibling_irrelevant"
            return candidates, stats

        # 排序仍用语义分（补进来的块谁更贴题），重排不可用时退回词面命中
        try:
            scores = self._score(query, picked, state)
            picked = finalize_scores(picked, scores)
            stats["mode"] = "gap_rerank"
        except Exception as exc:
            stats["mode"] = f"gap_hits({type(exc).__name__})"
            picked.sort(key=lambda x: relevance_hits(clean_chunk_text(x["text"]), query),
                        reverse=True)

        # 同分时相邻块优先（原文里接着命中块）
        def _order(item: dict[str, Any]) -> tuple[float, int]:
            _, _, idx = str(item["chunk_id"]).rpartition(":")
            distance = abs(int(idx) - index) if idx.isdigit() else 99
            return (-float(item.get("score") or 0), distance)

        picked.sort(key=_order)
        picked = picked[:max_add]

        # 兄弟块排在锚点之后，但比尾部候选更靠前
        for offset, item in enumerate(picked, start=1):
            item["score"] = round(anchor_score * (0.97 - 0.02 * offset), 6)
            item["rank"] = int(anchor_doc.get("rank") or 1) + offset

        merged = [*candidates, *picked]
        merged.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
        stats.update({"added": len(picked), "ids": [c["chunk_id"] for c in picked],
                      "anchor": chunk_id})
        self.logger.info(f"兄弟块扩散补充 {len(picked)} 条: {stats['ids']}")
        return merged, stats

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
        # 云端 rerank 对长语料块整体给低分（0.14~0.20 很常见），固定 0.25 的绝对下限
        # 会把"整批本地块"判死，上下文退化成纯网页。这里改成相对下限：
        # 有效下限 = min(绝对下限, 本地最高分 × 相对系数)。
        best_local = max((float(c.get("score") or 0) for c in local), default=0.0)
        try:
            rel = float(getattr(self.config, "local_rel_floor", 0.6))
        except (TypeError, ValueError):
            rel = 0.6
        effective_floor = min(floor, best_local * max(0.0, rel)) if local else floor
        local_ok = [c for c in local if float(c.get("score") or 0) >= effective_floor]

        stats: dict[str, Any] = {
            "enabled": True, "web_quota": web_quota, "local_floor": round(effective_floor, 4),
            "abs_floor": floor, "best_local": round(best_local, 4),
            "local_available": len(local), "web_available": len(web),
        }

        # 本地保底：只要本地有候选，就不允许被"全部低于下限"整段替换成网页
        try:
            min_local = int(getattr(self.config, "min_local_in_context", 2) or 0)
        except (TypeError, ValueError):
            min_local = 0
        if local and len(local_ok) < min(min_local, len(local)):
            for item in local:
                if item in local_ok:
                    continue
                local_ok.append(item)
                if len(local_ok) >= min(min_local, len(local)):
                    break
            local_ok.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
            stats["local_floor_relaxed"] = True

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
                if float(item.get("score") or 0) < effective_floor and len(merged) >= min_keep:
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
