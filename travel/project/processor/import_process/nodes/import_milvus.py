"""入库节点：把带向量的 chunk 写入 Milvus travel_chunks。

改造要点（相对旧节点）：
- 不再 drop_collection（旧实现会清空整库，旅游多文档场景不可用）；
- 改为先按 doc_id 删除旧向量，再插入本次 chunk，支持失败重试幂等；
- 写入新契约字段：doc_id / chunk_index / page_no / source_path / type；
- 记录入库前后对比（删除数、插入数、集合名）。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

from pymilvus import DataType, MilvusClient

from processor.import_process.base import BaseNode, setup_logging
from processor.import_process.exceptions import MilvusError, StateFieldError
from processor.import_process.state import ImportGraphState
from schema.chunks_schema import ChunksSchemaCreate
from utils.client.storage_clients import StorageClients

# 与 ChunksSchemaCreate 中定义的字段保持一致
SCHEMA_FIELDS = (
    "chunk_id", "chunk_index", "page_no", "doc_id", "doc_name",
    "knowledge_group_id", "source_path", "type", "title", "parent_title",
    "file_title", "text", "content", "item_name", "doc_topic", "image_url",
    "city", "spots", "section", "section_type",
    "dense_vector", "sparse_vector",
)


class ImportMilvusNode(BaseNode):
    """按 doc_id 幂等写入向量集合。"""

    name: str = "import_milvus_node"

    def capture_before(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "collection": self.config.chunks_collection,
            "doc_id": state.get("doc_id", ""),
            "chunks": len(state.get("chunks") or []),
            "indexed_ids": len(state.get("indexed_chunk_ids") or []),
        }

    def capture_after(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "collection": self.config.chunks_collection,
            "doc_id": state.get("doc_id", ""),
            "chunks": len(state.get("chunks") or []),
            "indexed_ids": len(state.get("indexed_chunk_ids") or []),
            "sample_ids": list(state.get("indexed_chunk_ids") or [])[:3],
        }

    def process(self, state: ImportGraphState) -> ImportGraphState:
        chunks, collection = self._validation_data(state)
        client = self._milvus_client()
        self._create_collection(client, collection)

        doc_id = state.get("doc_id", "")
        deleted = self._purge_doc_chunks(client, collection, doc_id)
        rows = self._build_rows(chunks)
        try:
            client.insert(collection_name=collection, data=rows)
        except Exception as exc:
            raise MilvusError(message=f"向量写入失败：{exc}", node_name=self.name) from exc

        indexed_ids = [chunk["chunk_id"] for chunk in chunks]
        state["indexed_chunk_ids"] = indexed_ids
        self._backup_data(state, deleted)
        self.report(state, 100, f"入库完成：清理旧向量 {deleted}，写入 {len(rows)}")
        return state

    def _validation_data(self, state: ImportGraphState) -> tuple[list[dict[str, Any]], str]:
        raw_chunks = state.get("chunks") or []
        chunks = [
            chunk for chunk in raw_chunks
            if chunk.get("dense_vector") and chunk.get("sparse_vector") is not None
        ]
        if not chunks:
            raise StateFieldError(node_name=self.name, message="没有可用的向量化切片")
        collection = state.get("chunks_collection") or self.config.chunks_collection
        if not collection:
            raise StateFieldError(node_name=self.name, message="Milvus 集合名为空")
        return chunks, collection

    @staticmethod
    def _milvus_client() -> MilvusClient:
        try:
            return StorageClients.get_milvus_client()
        except Exception as exc:
            raise MilvusError(message=f"Milvus 客户端初始化失败：{exc}") from exc

    # 当前 schema 必须具备的字段；任一缺失即说明是旧版集合，不能直接写入
    REQUIRED_FIELDS = (
        "chunk_id", "chunk_index", "page_no", "doc_id", "doc_name",
        "knowledge_group_id", "source_path", "type", "text", "content",
        "city", "spots", "section", "section_type",
        "dense_vector", "sparse_vector",
    )

    def _create_collection(self, client: MilvusClient, collection: str) -> None:
        if client.has_collection(collection_name=collection):
            problems = self._schema_problems(client, collection)
            if not problems:
                return
            # 旧版集合（例如 chunk_id 为自增 INT64、缺少 doc_id）写入必然报 DataNotMatchException，
            # 先改名备份再按新 schema 重建，既不丢历史数据也能继续导入。
            self.logger.warning(
                f"集合 {collection} 的 schema 与本模块不兼容（{'；'.join(problems)}），"
                f"将备份旧集合并按新 schema 重建"
            )
            self._retire_collection(client, collection)
        builder = ChunksSchemaCreate(dense_dim=self.config.import_embedding_dim)
        client.create_collection(
            collection_name=collection,
            schema=builder.build_schema(client),
            index_params=builder.build_index_params(client),
        )
        self.logger.info(f"创建集合 {collection}（dense_dim={self.config.import_embedding_dim}）")

    def _schema_problems(self, client: MilvusClient, collection: str) -> list[str]:
        """对比现有集合 schema 与当前写入契约，返回不兼容项（空列表表示可直接写入）。"""
        try:
            desc = client.describe_collection(collection_name=collection)
        except Exception as exc:
            return [f"无法读取集合描述：{exc}"]

        fields = {field["name"]: field for field in desc.get("fields") or []}
        problems: list[str] = []

        missing = [name for name in self.REQUIRED_FIELDS if name not in fields]
        if missing:
            problems.append(f"缺少字段 {missing}")

        pk = fields.get("chunk_id")
        if pk is not None:
            if pk.get("type") != DataType.VARCHAR:
                problems.append(f"chunk_id 类型为 {pk.get('type')}，应为 VARCHAR(21)")
            if pk.get("auto_id") or desc.get("auto_id"):
                problems.append("chunk_id 为自增主键（auto_id=true），应为外部传入")

        dense = fields.get("dense_vector")
        if dense is not None:
            dim = (dense.get("params") or {}).get("dim")
            if dim and int(dim) != int(self.config.import_embedding_dim):
                problems.append(
                    f"dense_vector 维度 {dim}，配置为 {self.config.import_embedding_dim}"
                )
        return problems

    def _retire_collection(self, client: MilvusClient, collection: str) -> None:
        """把不兼容的旧集合改名留档；改名失败时保留集合并抛出明确错误，避免误删数据。"""
        backup = f"{collection}_legacy_{time.strftime('%Y%m%d%H%M%S')}"
        try:
            client.rename_collection(old_name=collection, new_name=backup)
            self.logger.warning(f"旧集合已改名备份为 {backup}，如需回滚可改回原名")
        except Exception as exc:
            raise MilvusError(
                message=(
                    f"集合 {collection} 的 schema 不兼容且改名备份失败（{exc}）；"
                    f"请手动删除或改名该集合后重试导入"
                ),
                node_name=self.name,
            ) from exc

    def _purge_doc_chunks(self, client: MilvusClient, collection: str, doc_id: str) -> int:
        """按 doc_id 清理旧向量，使重试/重传幂等。"""
        if not doc_id:
            return 0
        safe_doc_id = doc_id.replace('"', "")
        try:
            result = client.delete(
                collection_name=collection,
                filter=f'doc_id in ["{safe_doc_id}"]',
            )
            count = int(result.get("delete_count", 0)) if isinstance(result, dict) else 0
            if count:
                self.logger.info(f"已清理 doc_id={doc_id} 的旧向量 {count} 条")
            return count
        except Exception as exc:
            # 首次导入时集合为空或字段尚未建立，删除失败不阻断写入
            self.logger.warning(f"清理旧向量失败（不阻断本次入库）：{exc}")
            return 0

    @staticmethod
    def _build_rows(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for chunk in chunks:
            row = {field: chunk.get(field, "") for field in SCHEMA_FIELDS if field not in
                   ("chunk_index", "page_no", "dense_vector", "sparse_vector")}
            row["chunk_index"] = int(chunk.get("chunk_index", 0))
            row["page_no"] = int(chunk.get("page_no", 1) or 1)
            row["dense_vector"] = chunk["dense_vector"]
            row["sparse_vector"] = chunk["sparse_vector"]
            row["text"] = chunk.get("text") or chunk.get("content") or ""
            row["content"] = row["text"]
            row["type"] = chunk.get("type") or "text"
            rows.append(row)
        return rows

    def _backup_data(self, state: ImportGraphState, deleted: int) -> None:
        local_dir = state.get("file_dir", "")
        if not local_dir:
            return
        try:
            os.makedirs(local_dir, exist_ok=True)
            payload = {
                "doc_id": state.get("doc_id"),
                "task_id": state.get("task_id"),
                "collection": self.config.chunks_collection,
                "deleted_old_vectors": deleted,
                "indexed_chunk_ids": state.get("indexed_chunk_ids", []),
            }
            with open(os.path.join(local_dir, "milvus_import_result.json"), "w", encoding="utf-8") as fp:
                json.dump(payload, fp, ensure_ascii=False, indent=4)
        except Exception as exc:
            self.logger.warning(f"入库结果备份失败：{exc}")


if __name__ == "__main__":
    setup_logging()
    state = {
        "doc_id": "demo", "chunks": [{
            "chunk_id": "demo:0", "chunk_index": 0, "page_no": 1, "doc_id": "demo",
            "type": "text", "text": "丽江古城", "dense_vector": [0.1] * 1024,
            "sparse_vector": {1: 0.5},
        }],
        "file_dir": r"G:\temp",
    }
    result = ImportMilvusNode()(state)
    print(json.dumps(result, ensure_ascii=False, indent=2)[:1000])
