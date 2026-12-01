"""文档导入服务层：上传校验、任务编排、状态查询、文档管理。

当前实现使用进程内存储 + 本地落盘，接口形状严格遵循旅游 RAG API 契约；
若要接 MongoDB / MinIO 作为正式存储，只需替换本文件的仓储读写部分，
导入节点与路由不需要改动。
"""

from __future__ import annotations

import hashlib
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import UploadFile

from core.paths import UPLOAD_DIR, WORK_DIR
from processor.import_process.config import get_config
from processor.import_process.main_graph import run_import
from processor.import_process.progress import get_progress_store
from processor.import_process.state import create_default_state

EXT_LIMIT = {
    ".pdf": 100 * 1024 * 1024,
    ".jpg": 20 * 1024 * 1024,
    ".jpeg": 20 * 1024 * 1024,
    ".png": 20 * 1024 * 1024,
    ".webp": 20 * 1024 * 1024,
    ".md": 10 * 1024 * 1024,
    ".markdown": 10 * 1024 * 1024,
}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_GROUP = {
    "id": "00000000000000000000000000000001",
    "knowledge_group_name": "默认知识组",
    "knowledge_group_desc": "未指定分组的内容默认归入此组",
    "is_default": True,
    "faq_num": 0,
    "ku_num": 0,
}


class ImportServiceError(Exception):
    """带业务码的导入服务异常。"""

    def __init__(self, code: int, http_status: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.message = message
        self.data = data


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


class FileImportService:
    """文档导入与管理的业务编排服务。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._documents: dict[str, dict[str, Any]] = {}
        self._states: dict[str, dict[str, Any]] = {}
        self._groups: dict[str, dict[str, Any]] = {DEFAULT_GROUP["id"]: dict(DEFAULT_GROUP)}
        self._progress = get_progress_store()

    # ---------------- 上传 ----------------

    async def upload(
        self,
        file: UploadFile,
        knowledge_group_id: str = "",
        doc_name: str = "",
        chunk_size: int = 0,
        chunk_overlap: int = 0,
        enable_vlm: bool = False,
    ) -> dict[str, Any]:
        raw_name = Path(file.filename or "upload").name
        suffix = Path(raw_name).suffix.lower()
        if suffix not in EXT_LIMIT:
            raise ImportServiceError(41511, 415, "不支持的文件类型，仅支持 PDF / 图片 / Markdown")
        content = await file.read()
        if not content:
            raise ImportServiceError(42200, 422, "文件为空")
        if len(content) > EXT_LIMIT[suffix]:
            raise ImportServiceError(41311, 413, "文件超过大小限制")
        if doc_name and not 1 <= len(doc_name) <= 200:
            raise ImportServiceError(42200, 422, "文档名称长度需在 1~200 字符之间")
        if knowledge_group_id and knowledge_group_id not in self._groups:
            raise ImportServiceError(40401, 404, "知识组不存在")
        if chunk_size and not 200 <= chunk_size <= 2000:
            raise ImportServiceError(42200, 422, "切块大小需在 200~2000 之间")
        if chunk_overlap and (chunk_overlap < 0 or (chunk_size and chunk_overlap >= chunk_size // 2)):
            raise ImportServiceError(42200, 422, "切块重叠参数不合法")

        file_hash = hashlib.sha256(content).hexdigest()
        with self._lock:
            for doc in self._documents.values():
                if (doc["knowledge_group_id"] == knowledge_group_id
                        and doc["file_hash"] == file_hash
                        and doc["status"] != "deleted"):
                    raise ImportServiceError(
                        40911, 409, "该文件已存在于当前知识组",
                        {"id": doc["id"], "doc_name": doc["doc_name"], "status": doc["status"]},
                    )

        state = create_default_state(
            doc_name=doc_name or raw_name,
            knowledge_group_id=knowledge_group_id or DEFAULT_GROUP["id"],
            knowledge_group_name=self._groups.get(knowledge_group_id, DEFAULT_GROUP)["knowledge_group_name"],
            chunk_size=chunk_size or 0,
            chunk_overlap=chunk_overlap or 0,
            enable_vlm=bool(enable_vlm),
        )
        doc_id, task_id = state["doc_id"], state["task_id"]
        upload_path = UPLOAD_DIR / doc_id / raw_name
        upload_path.parent.mkdir(parents=True, exist_ok=True)
        upload_path.write_bytes(content)
        work_dir = WORK_DIR / doc_id
        work_dir.mkdir(parents=True, exist_ok=True)

        state["import_file_path"] = str(upload_path)
        state["file_dir"] = str(work_dir)
        state["source_path"] = f"{get_config().raw_docs_bucket}/{doc_id}/{raw_name}"

        now = _now()
        with self._lock:
            self._documents[doc_id] = {
                "id": doc_id,
                "task_id": task_id,
                "doc_name": state["doc_name"],
                "doc_type": "image" if suffix in IMAGE_EXTS else "pdf" if suffix == ".pdf" else "md",
                "file_ext": suffix.lstrip("."),
                "file_size": len(content),
                "file_hash": file_hash,
                "knowledge_group_id": state["knowledge_group_id"],
                "knowledge_group_name": state["knowledge_group_name"],
                "status": "pending",
                "stage": "uploaded",
                "progress": 0,
                "chunk_count": 0,
                "image_count": 0,
                "page_count": 0,
                "city": "",
                "spots": [],
                "error_message": None,
                "created_at": now,
                "updated_at": now,
                "finished_at": None,
                "local_path": str(upload_path),
            }
            self._states[doc_id] = dict(state)
        self._progress.create(task_id, doc_id)
        return {"id": doc_id, "task_id": task_id, "status": "pending", "duplicated": False}

    # ---------------- 后台导入 ----------------

    def start_import(self, doc_id: str) -> None:
        """供 FastAPI BackgroundTasks 调用（同步函数在线程池执行）。"""
        with self._lock:
            state = dict(self._states.get(doc_id) or {})
        if not state:
            return
        self._upload_raw_file(state)
        try:
            final_state = run_import(state)
        except Exception as exc:
            with self._lock:
                doc = self._documents.get(doc_id)
                if doc:
                    doc.update(status="failed", error_message=str(exc),
                               updated_at=_now(), finished_at=_now())
            return
        with self._lock:
            doc = self._documents.get(doc_id)
            state_snapshot = dict(final_state)
            self._states[doc_id] = state_snapshot
            if doc:
                doc.update(
                    status="success",
                    stage="done",
                    progress=100,
                    chunk_count=len(final_state.get("indexed_chunk_ids") or []),
                    image_count=final_state.get("image_count", 0),
                    page_count=final_state.get("page_count", 0),
                    # 以景点为组织维度：把识别出的目的地与景点带到列表页
                    city=final_state.get("city", ""),
                    spots=list(final_state.get("doc_spots") or []),
                    updated_at=_now(),
                    finished_at=_now(),
                    error_message=None,
                )

    @staticmethod
    def _upload_raw_file(state: dict[str, Any]) -> None:
        """原始文件最佳努力写入 MinIO raw-docs，失败时保留本地副本。"""
        try:
            from utils.client.storage_clients import StorageClients

            client = StorageClients.get_minio_client()
            bucket = get_config().raw_docs_bucket
            if not client.bucket_exists(bucket):
                client.make_bucket(bucket)
            client.fput_object(
                bucket_name=bucket,
                object_name=state["source_path"].split("/", 1)[-1],
                file_path=state["import_file_path"],
            )
        except Exception as exc:
            # 没有 MinIO 时仍可使用本地文件完成导入链路
            print(f"[import] raw file stays local, MinIO unavailable: {exc}")

    # ---------------- 查询 ----------------

    def _doc(self, doc_id: str) -> dict[str, Any]:
        doc = self._documents.get(doc_id)
        if not doc or doc["status"] == "deleted":
            raise ImportServiceError(40411, 404, "文档不存在")
        return doc

    def status(self, doc_id: str) -> dict[str, Any]:
        doc = self._doc(doc_id)
        progress = self._progress.snapshot(doc["task_id"]) or {}
        return {
            "id": doc_id,
            "status": progress.get("status", doc["status"]),
            "stage": progress.get("stage", doc["stage"]),
            "progress": progress.get("progress", doc["progress"]),
            "task_id": doc["task_id"] if "task_id" in doc else self._task_id_of(doc_id),
            "chunk_count": progress.get("chunk_count", doc["chunk_count"]),
            "image_count": progress.get("image_count", doc["image_count"]),
            "page_count": progress.get("page_count", doc["page_count"]),
            "error_message": progress.get("error_message"),
            "updated_at": progress.get("updated_at"),
            "node_changes": progress.get("node_changes", []),
            "stage_durations": progress.get("stage_durations", {}),
        }

    def _task_id_of(self, doc_id: str) -> str:
        state = self._states.get(doc_id) or {}
        return state.get("task_id", "")

    def list_documents(self, params: dict[str, Any]) -> dict[str, Any]:
        keyword = (params.get("keyword") or "").strip()
        items = []
        for doc in self._documents.values():
            if doc["status"] == "deleted":
                continue
            if keyword and keyword not in doc["doc_name"]:
                continue
            if params.get("knowledge_group_id") and doc["knowledge_group_id"] != params["knowledge_group_id"]:
                continue
            if params.get("status") and doc["status"] != params["status"]:
                continue
            if params.get("doc_type") and doc["doc_type"] != params["doc_type"]:
                continue
            items.append(self._summary(doc))
        sort_field = params.get("sort", "created_at:desc")
        field, _, direction = sort_field.partition(":")
        items.sort(key=lambda item: item.get(field) or "", reverse=direction != "asc")
        page = max(1, int(params.get("page") or 1))
        page_size = min(100, max(1, int(params.get("page_size") or 10)))
        start = (page - 1) * page_size
        return {"total": len(items), "page": page, "page_size": page_size,
                "items": items[start:start + page_size]}

    @staticmethod
    def _summary(doc: dict[str, Any]) -> dict[str, Any]:
        return {key: _iso(value) if isinstance(value, datetime) else value
                for key, value in doc.items()
                if key in (
                    "id", "doc_name", "doc_type", "file_ext", "file_size", "file_hash",
                    "knowledge_group_id", "knowledge_group_name", "status", "stage",
                    "progress", "chunk_count", "image_count", "page_count",
                    "city", "spots",
                    "error_message", "created_at", "updated_at", "finished_at",
                )}

    def detail(self, doc_id: str) -> dict[str, Any]:
        doc = self._doc(doc_id)
        result = self._summary(doc)
        local_path = doc.get("local_path", "")
        result["source_url"] = Path(local_path).as_uri() if local_path else ""
        result["source_url_expires_at"] = None
        result["import_task"] = self._progress.snapshot(self._task_id_of(doc_id))
        return result

    def retry(self, doc_id: str) -> dict[str, Any]:
        doc = self._doc(doc_id)
        if doc["status"] in ("pending", "processing"):
            raise ImportServiceError(40912, 409, "文档正在处理中，不能重试")
        if doc["status"] != "failed":
            raise ImportServiceError(40913, 409, "仅失败文档可以重试")
        old_state = self._states.get(doc_id) or {}
        new_state = create_default_state(
            doc_id=doc_id,
            doc_name=doc["doc_name"],
            knowledge_group_id=doc["knowledge_group_id"],
            knowledge_group_name=doc["knowledge_group_name"],
            chunk_size=old_state.get("chunk_size", 0),
            chunk_overlap=old_state.get("chunk_overlap", 0),
            enable_vlm=old_state.get("enable_vlm", False),
            import_file_path=doc["local_path"],
            file_dir=str(WORK_DIR / doc_id),
            source_path=old_state.get("source_path", ""),
        )
        with self._lock:
            self._states[doc_id] = dict(new_state)
            doc.update(status="pending", stage="uploaded", progress=0,
                       error_message=None, updated_at=_now(), finished_at=None)
            doc["task_id"] = new_state["task_id"]
        self._progress.create(new_state["task_id"], doc_id)
        return {"id": doc_id, "task_id": new_state["task_id"], "status": "pending"}

    def delete(self, doc_id: str) -> dict[str, Any]:
        doc = self._doc(doc_id)
        task_id = uuid.uuid4().hex
        with self._lock:
            doc.update(status="deleted", updated_at=_now())
        self._purge_vectors(doc_id)
        self._progress.create(task_id, doc_id)
        return {"id": doc_id, "task_id": task_id, "status": "pending"}

    def _purge_vectors(self, doc_id: str) -> None:
        try:
            from utils.client.storage_clients import StorageClients

            client = StorageClients.get_milvus_client()
            collection = get_config().chunks_collection
            if client.has_collection(collection_name=collection):
                client.delete(collection_name=collection, filter=f'doc_id in ["{doc_id}"]')
        except Exception as exc:
            print(f"[import] purge vectors failed: {exc}")

    def chunks(self, doc_id: str, params: dict[str, Any]) -> dict[str, Any]:
        doc = self._doc(doc_id)
        state = self._states.get(doc_id) or {}
        rows = []
        for chunk in state.get("chunks") or []:
            chunk_type = chunk.get("type", "text")
            if params.get("type") and params["type"] != chunk_type:
                continue
            text = str(chunk.get("text") or chunk.get("content") or "")
            rows.append({
                "chunk_id": chunk.get("chunk_id", ""),
                "chunk_index": chunk.get("chunk_index", 0),
                "type": chunk_type,
                "page_no": chunk.get("page_no", 1),
                "text_preview": text[:200],
                "text_length": len(text),
                "image_url": chunk.get("image_url"),
            })
        rows.sort(key=lambda row: row["chunk_index"])
        page = max(1, int(params.get("page") or 1))
        page_size = min(100, max(1, int(params.get("page_size") or 10)))
        start = (page - 1) * page_size
        return {"total": len(rows), "page": page, "page_size": page_size,
                "items": rows[start:start + page_size]}

    def file_url(self, doc_id: str) -> dict[str, Any]:
        doc = self._doc(doc_id)
        path = Path(doc["local_path"])
        return {
            "url": path.as_uri() if path.exists() else "",
            "expires_at": None,
            "file_name": doc["doc_name"],
            "content_type": "application/pdf" if doc["file_ext"] == "pdf" else "text/markdown",
        }

    # ---------------- 任务与知识组 ----------------

    def tasks(self, params: dict[str, Any]) -> dict[str, Any]:
        items = []
        for snapshot in self._progress.list_snapshots():
            doc = self._documents.get(snapshot.get("doc_id", ""))
            if not doc:
                continue
            if params.get("doc_id") and doc["id"] != params["doc_id"]:
                continue
            if params.get("status") and snapshot["status"] != params["status"]:
                continue
            items.append({
                "task_id": snapshot["task_id"],
                "type": "ingest",
                "doc_id": doc["id"],
                "doc_name": doc["doc_name"],
                "status": snapshot["status"],
                "stage": snapshot["stage"],
                "progress": snapshot["progress"],
                "retry_count": 0,
                "error_message": snapshot.get("error_message"),
                "created_at": snapshot["created_at"],
                "started_at": snapshot.get("started_at"),
                "finished_at": snapshot.get("finished_at"),
            })
        page = max(1, int(params.get("page") or 1))
        page_size = min(100, max(1, int(params.get("page_size") or 10)))
        start = (page - 1) * page_size
        return {"total": len(items), "page": page, "page_size": page_size,
                "items": items[start:start + page_size]}

    def task(self, task_id: str) -> dict[str, Any]:
        for item in self.tasks({})["items"]:
            if item["task_id"] == task_id:
                return item
        raise ImportServiceError(40412, 404, "任务不存在")

    def groups(self) -> dict[str, Any]:
        items = list(self._groups.values())
        return {"total": len(items), "page": 1, "page_size": len(items), "items": items}

    def group(self, group_id: str) -> dict[str, Any]:
        group = self._groups.get(group_id)
        if not group:
            raise ImportServiceError(40401, 404, "知识组不存在")
        return group


_service: Optional[FileImportService] = None


def get_file_import_service() -> FileImportService:
    """全局服务实例（用于 FastAPI 依赖注入）。"""
    global _service
    if _service is None:
        _service = FileImportService()
    return _service
