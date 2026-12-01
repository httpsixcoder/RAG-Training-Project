"""会话与消息的持久化仓储。

设计要点：
1. 默认落 MongoDB（``trainRAG_chat_sessions`` / ``trainRAG_chat_messages``），
   库名沿用 ``MONGO_DB_NAME``，集合名可用环境变量覆盖；
2. MongoDB 不可用时自动退回进程内内存，保证问答链路不被存储问题阻断；
3. 对外结构与原内存版完全一致（id / role / content / citations / created_at ...），
   上层 ChatService 只换存储、不改契约。
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Optional

logger = logging.getLogger(__name__)

_MAX_PAGE = 100


def _env(name: str, default: str) -> str:
    value = (os.getenv(name) or "").strip()
    return value or default


class ChatHistoryStore:
    """会话/消息仓储（MongoDB 优先，内存兜底）。"""

    def __init__(self, db: Any = None) -> None:
        self._db = db
        self._degraded = False
        self._index_ready = False
        self._lock = threading.RLock()
        self._mem_sessions: dict[str, dict[str, Any]] = {}
        self._mem_messages: dict[str, list[dict[str, Any]]] = {}
        self._session_collection = _env("MONGO_SESSION_COLLECTION", "trainRAG_chat_sessions")
        self._message_collection = _env("MONGO_MESSAGE_COLLECTION", "trainRAG_chat_messages")

    # ------------------------------ 连接 ------------------------------
    @property
    def mongo_db(self) -> Any:
        if self._db is None and not self._degraded:
            try:
                from utils.client.storage_clients import StorageClients

                self._db = StorageClients.get_mongo_db()
                logger.info(
                    "会话历史存储：MongoDB %s/%s、%s",
                    self._db.name, self._session_collection, self._message_collection,
                )
            except Exception as exc:  # 没有 Mongo 也要能问答
                self._degraded = True
                logger.error("MongoDB 不可用，会话历史退回内存存储：%s", exc)
        return self._db

    @property
    def _sessions(self):
        db = self.mongo_db
        return None if db is None else db[self._session_collection]

    @property
    def _messages(self):
        db = self.mongo_db
        return None if db is None else db[self._message_collection]

    def _ensure_indexes(self) -> None:
        if self._index_ready:
            return
        sessions, messages = self._sessions, self._messages
        if sessions is None or messages is None:
            return
        try:
            sessions.create_index("id", unique=True)
            sessions.create_index([("updated_at", -1)])
            messages.create_index("id", unique=True)
            messages.create_index([("session_id", 1), ("created_at", 1)])
            messages.create_index([("session_id", 1), ("ts", -1)])
            self._index_ready = True
            logger.info("会话历史集合索引已就绪")
        except Exception as exc:
            logger.warning("创建会话历史索引失败（忽略）：%s", exc)

    # ------------------------------ 会话 ------------------------------
    def create_session(self, session: dict[str, Any]) -> dict[str, Any]:
        doc = dict(session)
        doc.setdefault("message_count", 0)
        doc.setdefault("last_message_preview", None)
        doc.setdefault("last_message_at", None)
        with self._lock:
            if self._sessions is not None:
                self._ensure_indexes()
                try:
                    self._sessions.insert_one(dict(doc))
                except Exception as exc:
                    logger.error("写入会话失败，退回内存：%s", exc)
                    self._mem_sessions[doc["id"]] = doc
            else:
                self._mem_sessions[doc["id"]] = doc
        return dict(doc)

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        if self._sessions is not None:
            try:
                doc = self._sessions.find_one({"id": session_id}, {"_id": 0})
                if doc is not None:
                    return doc
            except Exception as exc:
                logger.error("查询会话失败：%s", exc)
        with self._lock:
            session = self._mem_sessions.get(session_id)
            return dict(session) if session else None

    def list_sessions(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if self._sessions is not None:
            try:
                items = list(self._sessions.find({}, {"_id": 0}))
            except Exception as exc:
                logger.error("列出会话失败：%s", exc)
        if not items:
            with self._lock:
                items = [dict(s) for s in self._mem_sessions.values()]
        return items

    def update_session(self, session_id: str, fields: dict[str, Any]) -> None:
        if self._sessions is not None:
            try:
                self._sessions.update_one({"id": session_id}, {"$set": dict(fields)})
            except Exception as exc:
                logger.error("更新会话失败：%s", exc)
        with self._lock:
            session = self._mem_sessions.get(session_id)
            if session:
                session.update(fields)

    def delete_session(self, session_id: str) -> int:
        deleted = 0
        if self._sessions is not None:
            try:
                self._sessions.delete_one({"id": session_id})
                deleted = int(self._messages.delete_many({"session_id": session_id}).deleted_count)
            except Exception as exc:
                logger.error("删除会话失败：%s", exc)
        with self._lock:
            self._mem_sessions.pop(session_id, None)
            self._mem_messages.pop(session_id, None)
        return deleted

    # ------------------------------ 消息 ------------------------------
    def add_message(self, message: dict[str, Any]) -> str:
        doc = dict(message)
        doc.setdefault("ts", 0)
        session_id = str(doc.get("session_id") or "")
        if self._messages is not None:
            self._ensure_indexes()
            try:
                self._messages.insert_one(dict(doc))
            except Exception as exc:
                logger.error("写入消息失败，退回内存：%s", exc)
                with self._lock:
                    self._mem_messages.setdefault(session_id, []).append(doc)
        else:
            with self._lock:
                self._mem_messages.setdefault(session_id, []).append(doc)
        # 会话摘要随消息同步更新
        preview = str(doc.get("content") or "")[:50] or None
        self.bump_session(session_id, doc.get("created_at"), preview)
        return str(doc.get("id"))

    def bump_session(self, session_id: str, updated_at: Any, preview: Any = None) -> None:
        """更新会话的最后活跃时间、消息数与摘要。"""
        fields: dict[str, Any] = {"updated_at": updated_at}
        if preview is not None:
            fields["last_message_preview"] = preview
            fields["last_message_at"] = updated_at
        if self._sessions is not None:
            try:
                self._sessions.update_one(
                    {"id": session_id},
                    {"$set": fields, "$inc": {"message_count": 1 if preview is not None else 0}},
                )
                return
            except Exception as exc:
                logger.error("更新会话摘要失败：%s", exc)
        with self._lock:
            session = self._mem_sessions.get(session_id)
            if session:
                session.update(fields)
                if preview is not None:
                    session["message_count"] = int(session.get("message_count") or 0) + 1

    def update_message(self, session_id: str, message_id: str, fields: dict[str, Any]) -> None:
        if self._messages is not None:
            try:
                self._messages.update_one(
                    {"id": message_id, "session_id": session_id}, {"$set": dict(fields)}
                )
            except Exception as exc:
                logger.error("更新消息失败：%s", exc)
        with self._lock:
            for message in self._mem_messages.get(session_id, []):
                if message.get("id") == message_id:
                    message.update(fields)
                    break

    def list_messages(self, session_id: str) -> list[dict[str, Any]]:
        """按时间升序返回某会话的全部消息。"""
        items: list[dict[str, Any]] = []
        if self._messages is not None:
            try:
                items = list(
                    self._messages.find({"session_id": session_id}, {"_id": 0})
                    .sort("created_at", 1)
                )
            except Exception as exc:
                logger.error("查询消息失败：%s", exc)
        if not items:
            with self._lock:
                items = [dict(m) for m in self._mem_messages.get(session_id, [])]
        items.sort(key=lambda m: (m.get("created_at") or "", m.get("id") or ""))
        return items

    def clear_session_payload(self, session_id: str) -> int:
        """只清消息，保留会话本身（接口预留）。"""
        deleted = 0
        if self._messages is not None:
            try:
                deleted = int(self._messages.delete_many({"session_id": session_id}).deleted_count)
            except Exception as exc:
                logger.error("清空消息失败：%s", exc)
        with self._lock:
            self._mem_messages.pop(session_id, None)
        return deleted

    def stats(self) -> dict[str, Any]:
        """健康检查用：返回存储后端与集合规模。"""
        pending: dict[str, Any] = {
            "backend": "memory" if self._sessions is None else "mongodb",
            "session_collection": self._session_collection,
            "message_collection": self._message_collection,
        }
        if self._sessions is not None:
            try:
                pending["sessions"] = int(self._sessions.count_documents({}))
                pending["messages"] = int(self._messages.count_documents({}))
            except Exception as exc:
                pending["error"] = str(exc)
        else:
            pending["sessions"] = len(self._mem_sessions)
            pending["messages"] = sum(len(v) for v in self._mem_messages.values())
        return pending
