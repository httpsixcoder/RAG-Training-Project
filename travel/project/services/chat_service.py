"""对话检索服务层。

职责：
1. 会话/消息仓储（MongoDB 持久化，见 services/history_store.py，不可用时内存兜底）；
2. 组装 QueryGraphState 并调用查询图；
3. 补全引用 URL、落消息、按前端契约推送 SSE 事件；
4. 记录每个节点的 before/after 快照，供调试与任务接口查询。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import uuid
from typing import Any, Optional

from processor.query_process.config import get_config
from processor.query_process.exceptions import QueryProcessError
from processor.query_process.main_graph import create_query_grapy
from processor.query_process.nodes.hyde_search import HyDeSearchNode
from processor.query_process.nodes.item_name_confirm import ItemNameConfirmNode
from processor.query_process.nodes.rerank import RerankNode
from processor.query_process.nodes.rrf import RrfNode
from processor.query_process.nodes.vector_search import VectorSearchNode
from processor.query_process.nodes.web_search_mcp import WebSearchMcpNode
from processor.query_process.query_progress import get_query_progress_store
from processor.query_process.state import create_default_state
from utils.sse_util import SSEEvent, push_sse_event
from services.history_store import ChatHistoryStore


class ChatServiceError(Exception):
    def __init__(self, code: int, http_status: int, message: str, data: Any = None):
        self.code, self.http_status, self.message, self.data = code, http_status, message, data
        super().__init__(message)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime] = None) -> str:
    return (value or _now()).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


class ChatService:
    def __init__(self) -> None:
        self._history_store = ChatHistoryStore()
        self._graph = create_query_grapy()
        self._store = get_query_progress_store()

    # ------------------------------ 会话 ------------------------------
    def create_session(self, title: Optional[str] = None,
                       knowledge_group_id: Optional[str] = None) -> dict[str, Any]:
        session_id = _uid("sess")
        now = _iso()
        session = {
            "id": session_id,
            "title": (title or "新会话").strip()[:100] or "新会话",
            "knowledge_group_id": knowledge_group_id or None,
            "knowledge_group_name": None,
            "created_at": now,
            "updated_at": now,
        }
        return self._history_store.create_session(session)

    def _session(self, session_id: str) -> dict[str, Any]:
        session = self._history_store.get_session(session_id)
        if session is None:
            raise ChatServiceError(40421, 404, "会话不存在或不属于当前用户")
        return session

    def get_session(self, session_id: str) -> dict[str, Any]:
        session = dict(self._session(session_id))
        msgs = self._history_store.list_messages(session_id)
        session["message_count"] = len(msgs)
        session["last_message_preview"] = (
            str(msgs[-1].get("content") or "")[:50] if msgs else None
        )
        session["last_message_at"] = msgs[-1].get("created_at") if msgs else None
        return session

    def list_sessions(self, params: dict[str, Any]) -> dict[str, Any]:
        keyword = str(params.get("keyword") or "").strip()
        group_id = params.get("knowledge_group_id")
        page = max(1, int(params.get("page") or 1))
        page_size = max(1, min(100, int(params.get("page_size") or 20)))
        sort = str(params.get("sort") or "updated_at:desc")
        reverse = sort.endswith("desc")
        field = "created_at" if sort.startswith("created_at") else "updated_at"
        items = [self.get_session(s["id"]) for s in self._history_store.list_sessions()]
        if keyword:
            items = [s for s in items if keyword in s["title"]]
        if group_id:
            items = [s for s in items if s.get("knowledge_group_id") == group_id]
        items.sort(key=lambda s: s.get(field) or "", reverse=reverse)
        total = len(items)
        return {
            "total": total, "page": page, "page_size": page_size,
            "items": items[(page - 1) * page_size: page * page_size],
        }

    def rename_session(self, session_id: str, title: str) -> dict[str, Any]:
        title = (title or "").strip()[:100]
        if not title:
            raise ChatServiceError(42200, 422, "会话标题不能为空")
        session = self._session(session_id)
        session["title"] = title
        session["updated_at"] = _iso()
        self._history_store.update_session(
            session_id, {"title": session["title"], "updated_at": session["updated_at"]}
        )
        return dict(session)

    def delete_session(self, session_id: str) -> None:
        self._session(session_id)
        self._history_store.delete_session(session_id)

    # ------------------------------ 消息 ------------------------------
    def _add_message(self, session_id: str, role: str, content: str = "",
                     citations: Optional[list] = None, status: str = "completed",
                     latency_ms: Optional[int] = None, **extra: Any) -> str:
        message_id = _uid("msg")
        now = datetime.now(timezone.utc)
        message = {
            "id": message_id,
            "session_id": session_id,
            "role": role,
            "content": content,
            "citations": citations or [],
            "status": status,
            "latency_ms": latency_ms,
            "created_at": _iso(now),
            "ts": now.timestamp(),
            **extra,
        }
        return self._history_store.add_message(message)

    def _update_message(self, session_id: str, message_id: str, **fields: Any) -> None:
        self._history_store.update_message(session_id, message_id, fields)

    def list_messages(self, session_id: str, params: dict[str, Any]) -> dict[str, Any]:
        self._session(session_id)
        page = max(1, int(params.get("page") or 1))
        page_size = max(1, min(100, int(params.get("page_size") or 20)))
        order = str(params.get("order") or "asc").lower()
        items = self._history_store.list_messages(session_id)
        items.sort(key=lambda m: (m["created_at"], m["id"]), reverse=(order == "desc"))
        total = len(items)
        return {
            "total": total, "page": page, "page_size": page_size,
            "items": items[(page - 1) * page_size: page * page_size],
        }

    def _history(self, session_id: str, limit: int) -> list[dict[str, Any]]:
        msgs = self._history_store.list_messages(session_id)
        usable = {m["id"] for m in msgs if m["status"] in {"completed", "fallback"}}
        pairs: list[dict[str, Any]] = []
        for index, msg in enumerate(msgs):
            if msg["role"] != "user" or msg["id"] not in usable:
                continue
            following = msgs[index + 1] if index + 1 < len(msgs) else None
            if following and following["role"] == "assistant" and following["id"] in usable:
                pairs.append({
                    "role": "user", "content": msg.get("content") or "",
                })
                pairs.append({
                    "role": "assistant", "content": following.get("content") or "",
                })
        return pairs[-limit * 2:] if limit > 0 else []

    # ------------------------------ 问答 ------------------------------
    def _presign_url(self, source_path: str) -> str:
        if not source_path:
            return ""
        try:
            from utils.client.storage_clients import StorageClients

            client = StorageClients.get_minio_client()
            bucket = os.getenv("BUCKET_NAME", "trainrag-raw-docs")
            key = source_path
            prefix = bucket + "/"
            if key.startswith(prefix):
                key = key[len(prefix):]
            return client.presigned_get_object(
                bucket, key, expires=timedelta(hours=1)
            )
        except Exception:
            return source_path

    def _enrich_citations(self, citations: list[dict[str, Any]],
                          docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_id = {str(d.get("chunk_id")): d for d in docs if d.get("chunk_id")}
        result = []
        for citation in citations:
            item = dict(citation)
            doc = by_id.get(str(item.get("chunk_id")), {})
            source_path = doc.get("source_path") or ""
            if source_path and not str(item.get("url", "")).startswith("http"):
                item["url"] = self._presign_url(source_path)
            if item.get("type") == "image":
                item["image_url"] = item.get("image_url") or item.get("url")
            result.append(item)
        return self._attach_doc_images(result)

    def _attach_doc_images(self, citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """把同一文档的图片切片挂到文本引用上，让回答能带图。

        图片切片（type=image）文本很短，通常排不进 top-k，所以按 doc_id 反查补齐，
        每条引用最多附 2 张，避免把引用面板撑爆。
        """
        doc_ids = sorted({str(c.get("doc_id")) for c in citations
                          if c.get("doc_id") and c.get("type") != "image"})
        if not doc_ids:
            return citations
        try:
            from utils.client.storage_clients import StorageClients

            client = StorageClients.get_milvus_client()
            collection = get_config().chunks_collection
            if not client.has_collection(collection_name=collection):
                return citations
            expr = "doc_id in [" + ", ".join(f'"{d}"' for d in doc_ids) + '] and type == "image"'
            rows = client.query(collection_name=collection, filter=expr,
                                output_fields=["doc_id", "image_url", "title"], limit=40)
        except Exception:
            return citations

        by_doc: dict[str, list[dict[str, str]]] = {}
        for row in rows or []:
            url = str(row.get("image_url") or "")
            if not url.startswith(("http://", "https://")):
                continue
            by_doc.setdefault(str(row.get("doc_id")), []).append(
                {"url": url, "title": str(row.get("title") or "")}
            )
        for citation in citations:
            if citation.get("type") == "image":
                continue
            images = by_doc.get(str(citation.get("doc_id") or ""))
            if images:
                citation["images"] = images[:2]
        return citations

    def _retrieval_from_state(self, final: dict[str, Any]) -> dict[str, Any]:
        answer_node = final.get("route_stats") or {}
        enabled, degraded = [], []
        for key, label in (("vector_stats", "vector"), ("hyde_stats", "hyde"), ("mcp_stats", "mcp")):
            stat = answer_node.get(key) or {}
            if stat.get("enabled"):
                enabled.append(label)
            if stat.get("error"):
                degraded.append(label)
        from utils.task_util import get_node_durations

        durations = get_node_durations(final.get("task_id") or "") or {}
        route_times = [
            {"route": label, "ms": int(durations.get(node, 0))}
            for node, label in (
                ("search_embedding", "vector"), ("search_embedding_hyde", "hyde"),
                ("web_search_mcp", "mcp"), ("rrf", "rrf"), ("rerank", "rerank"),
            )
            if durations.get(node) is not None
        ]
        return {
            "routes": enabled,
            "degraded_routes": degraded,
            "route_times": route_times,
            "candidate_count": int(final.get("candidate_count") or 0),
            "reranked_count": int(final.get("reranked_count") or len(final.get("reranked_docs") or [])),
        }

    def run_chat(
        self,
        question: str,
        session_id: Optional[str] = None,
        knowledge_group_id: Optional[str] = None,
        options: Optional[dict[str, Any]] = None,
        stream: bool = False,
        task_id: Optional[str] = None,
        **injections: Any,
    ) -> dict[str, Any]:
        question = (question or "").strip()
        if not question or len(question) > 1000:
            raise ChatServiceError(42221, 422, "问题不能为空且不能超过 1000 字符")

        if session_id:
            session = self._session(session_id)
        else:
            session = self.create_session(title=question[:30])
            session_id = session["id"]
        group_id = knowledge_group_id or session.get("knowledge_group_id")
        task_id = task_id or _uid("chat")
        opts = get_config().options(options)

        user_id = self._add_message(session_id, "user", question)
        assistant_id = self._add_message(
            session_id, "assistant", "", status="processing"
        )
        self._store.start(task_id, session_id, question)
        self._store.update_task(
            task_id,
            session_id=session_id,
            user_message_id=user_id,
            assistant_message_id=assistant_id,
        )

        state = create_default_state(
            session_id=session_id,
            task_id=task_id,
            message_id=assistant_id,
            user_message_id=user_id,
            assistant_message_id=assistant_id,
            original_query=question,
            knowledge_group_id=group_id,
            options=opts,
            history=self._history(session_id, get_config().history_limit),
            is_stream=stream,
        )
        for key in ("embedding_client", "milvus_client", "llm_client", "rerank_fn"):
            if key in injections and injections[key] is not None:
                state["_rerank_fn" if key == "rerank_fn" else "_" + key] = injections[key]

        started = datetime.now()
        try:
            final = dict(self._graph.invoke(state))
        except Exception as exc:
            reason = exc.node_name if isinstance(exc, QueryProcessError) else "graph"
            self._store.fail(task_id, str(exc))
            self._update_message(
                session_id, assistant_id,
                content="", status="error",
                fallback=True, fallback_reason="retrieval_error",
            )
            if stream:
                push_sse_event(task_id, "error", {
                    "code": 50321, "message": f"查询流程失败（{reason}）：{exc}",
                })
            raise ChatServiceError(50321, 503, f"查询流程失败：{exc}") from exc

        need_clarify = bool(final.get("need_clarify"))
        docs = [] if need_clarify else (final.get("reranked_docs") or [])
        citations = self._enrich_citations(final.get("citations") or [], docs)
        retrieval = self._retrieval_from_state(final)
        answer = final.get("answer") or ""
        fallback = bool(final.get("fallback"))
        fallback_reason = final.get("fallback_reason")
        latency_ms = int((datetime.now() - started).total_seconds() * 1000)

        self._update_message(
            session_id, assistant_id,
            content=answer, citations=citations,
            status="fallback" if fallback else "completed",
            latency_ms=latency_ms,
            fallback=fallback, fallback_reason=fallback_reason,
        )
        if stream:
            push_sse_event(task_id, "citations", {"citations": citations})
            self._store.set_stage(task_id, "citations")
            push_sse_event(task_id, "done", {
                "session_id": session_id,
                "user_message_id": user_id,
                "assistant_message_id": assistant_id,
                "fallback": fallback,
                "fallback_reason": fallback_reason,
                "usage": final.get("usage") or {},
                "latency_ms": latency_ms,
            })

        self._store.update_task(
            task_id,
            status="success", stage="done", answer=answer, citations=citations,
            retrieval=retrieval, usage=final.get("usage") or {},
            fallback=fallback, fallback_reason=fallback_reason, latency_ms=latency_ms,
        )
        self._store.succeed(task_id)

        return {
            "session_id": session_id,
            "user_message_id": user_id,
            "assistant_message_id": assistant_id,
            "question": question,
            "answer": answer,
            "citations": citations,
            "fallback": fallback,
            "fallback_reason": fallback_reason,
            "need_clarify": need_clarify,
            "clarify_reason": final.get("clarify_reason"),
            "retrieval": retrieval,
            "usage": final.get("usage") or {},
            "latency_ms": latency_ms,
            "created_at": _iso(),
            "task_id": task_id,
        }

    # ------------------------------ 检索调试 ------------------------------
    def debug_search(self, question: str, knowledge_group_id: Optional[str] = None,
                     options: Optional[dict[str, Any]] = None,
                     **injections: Any) -> dict[str, Any]:
        question = (question or "").strip()
        if not question or len(question) > 1000:
            raise ChatServiceError(42221, 422, "问题不能为空且不能超过 1000 字符")
        opts = get_config().options(options)
        state = create_default_state(
            original_query=question, knowledge_group_id=knowledge_group_id,
            options=opts, is_stream=False,
        )
        for key in ("embedding_client", "milvus_client", "llm_client", "rerank_fn"):
            if key in injections and injections[key] is not None:
                state["_rerank_fn" if key == "rerank_fn" else "_" + key] = injections[key]

        # 只跑到重排，不生成回答、不写会话
        state.update(ItemNameConfirmNode()(state))
        if state.get("need_clarify"):
            # 认不出景点：三路检索直接跳过，省掉无意义的召回与重排
            skipped = {"enabled": False, "skipped": True, "reason": "need_clarify"}
            return {
                "question": question,
                "rewritten_question": state.get("rewritten_query") or question,
                "spots": state.get("spots") or [],
                "need_clarify": True,
                "clarify_reason": state.get("clarify_reason"),
                "options_used": opts,
                "routes": {"vector": dict(skipped), "hyde": dict(skipped), "mcp": dict(skipped)},
                "candidates": [],
                "latency_ms": 0,
            }
        vector: dict[str, Any] = {"embedding_chunks": [], "vector_stats": {"enabled": True, "error": "disabled"}}
        hyde: dict[str, Any] = {"hyde_embedding_chunks": [], "hyde_stats": {"enabled": opts["enable_hyde"], "error": "disabled"}}
        web: dict[str, Any] = {"web_search_docs": [], "mcp_stats": {"enabled": opts["enable_mcp"], "error": "disabled"}}
        try:
            state.update(VectorSearchNode()(state))
            vector = {k: state.get(k) for k in ("embedding_chunks", "vector_stats")}
        except Exception as exc:
            vector["vector_stats"] = {"enabled": True, "error": str(exc)}
        if opts["enable_hyde"]:
            try:
                state.update(HyDeSearchNode()(state))
                hyde = {k: state.get(k) for k in ("hyde_embedding_chunks", "hyde_stats")}
            except Exception as exc:
                hyde["hyde_stats"] = {"enabled": True, "error": str(exc)}
        if opts["enable_mcp"]:
            try:
                state.update(WebSearchMcpNode()(state))
                web = {k: state.get(k) for k in ("web_search_docs", "mcp_stats")}
            except Exception as exc:
                web["mcp_stats"] = {"enabled": True, "error": str(exc)}
        state.update(rrf_result := RrfNode()(state))
        state.update(RerankNode()(state))

        candidates = []
        for doc in state.get("reranked_docs") or []:
            item = dict(doc)
            item["vector_score"] = item.get("vector_score", 0.0)
            item["rerank_score"] = item.get("rerank_score")
            candidates.append(item)
        return {
            "question": question,
            "rewritten_question": state.get("rewritten_query") or question,
            "spots": state.get("spots") or [],
            "options_used": opts,
            "routes": {
                "vector": vector.get("vector_stats") or {},
                "hyde": hyde.get("hyde_stats") or {},
                "mcp": web.get("mcp_stats") or {},
            },
            "candidates": candidates,
            "latency_ms": 0,
        }

    def task(self, task_id: str) -> Optional[dict[str, Any]]:
        return self._store.snapshot(task_id)


_service: Optional[ChatService] = None


def get_chat_service() -> ChatService:
    global _service
    if _service is None:
        _service = ChatService()
    return _service
