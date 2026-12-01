"""向量化节点：使用本地 BGE-M3 为文本/图片 chunk 生成稠密 + 稀疏向量。

改造要点：
- 不再在向量化阶段创建/删除 Milvus 集合，职责收敛到入库节点；
- 输入前缀改为「文档主题 + 正文」（原为商品名），契合旅游资料；
- 向量化失败的 chunk 明确丢弃并记录，不再静默入库；
- 按批次上报 embedding 阶段进度 55 → 85。
"""

from __future__ import annotations

import json
import os
from typing import Any

from pymilvus.model.hybrid import BGEM3EmbeddingFunction

from processor.import_process.base import BaseNode, setup_logging
from processor.import_process.exceptions import EmbeddingError, ValidationError
from processor.import_process.state import ImportGraphState
from utils.client.ai_clients import AIClients


class BgeEmbeddingNode(BaseNode):
    """BGE-M3 批量向量化。"""

    name: str = "bge_embedding_node"

    def capture_before(self, state: ImportGraphState) -> dict[str, Any]:
        chunks = state.get("chunks") or []
        return {
            "chunks": len(chunks),
            "with_vectors": sum(1 for c in chunks if c.get("dense_vector")),
            "batch_size": self.config.embedding_batch_size,
        }

    def capture_after(self, state: ImportGraphState) -> dict[str, Any]:
        chunks = state.get("chunks") or []
        dims = {len(c["dense_vector"]) for c in chunks if c.get("dense_vector")}
        return {
            "chunks": len(chunks),
            "with_vectors": sum(1 for c in chunks if c.get("dense_vector")),
            "dense_dim": list(dims)[0] if len(dims) == 1 else sorted(dims),
            "batch_size": self.config.embedding_batch_size,
        }

    def process(self, state: ImportGraphState) -> ImportGraphState:
        chunks, batch_size = self._validation_data(state)
        client = self._get_bge_client()
        final_chunks, failed = self._batch_data(state, chunks, batch_size, client)
        if not final_chunks:
            raise EmbeddingError(message="所有切片向量化均失败", node_name=self.name)
        state["chunks"] = final_chunks
        self._backup_data(state)
        self.report(
            state, 85,
            f"向量化完成：成功 {len(final_chunks)}，失败 {failed}",
        )
        return state

    def _validation_data(self, state: ImportGraphState) -> tuple[list[dict[str, Any]], int]:
        chunks = list(state.get("chunks") or [])
        if not chunks:
            raise ValidationError(message="切片内容为空，无法向量化", node_name=self.name)
        batch_size = self.config.embedding_batch_size
        if batch_size <= 0:
            raise ValidationError(message="向量化批次大小非法", node_name=self.name)
        return chunks, batch_size

    def _get_bge_client(self) -> BGEM3EmbeddingFunction:
        try:
            return AIClients.get_bge_m3_client()
        except Exception as exc:
            self.logger.error(f"BGE-M3 客户端初始化失败：{exc}")
            raise EmbeddingError(message=f"BGE-M3 初始化失败：{exc}", node_name=self.name) from exc

    def _batch_data(self, state: ImportGraphState, chunks: list[dict[str, Any]], batch_size: int,
                    client: BGEM3EmbeddingFunction) -> tuple[list[dict[str, Any]], int]:
        final_chunks: list[dict[str, Any]] = []
        failed = 0
        total = len(chunks)
        prefix = state.get("doc_topic") or state.get("doc_name") or ""
        for start in range(0, total, batch_size):
            batch = chunks[start:start + batch_size]
            try:
                embedded = self.embed_temp_chunks(batch, client, prefix)
            except Exception as exc:
                self.logger.warning(f"批次 {start // batch_size} 向量化失败，丢弃该批：{exc}")
                failed += len(batch)
            else:
                final_chunks.extend(embedded)
                failed += len(batch) - len(embedded)
            self.report(state, 55 + int(30 * min(1, (start + len(batch)) / total)),
                        f"向量化进度 {min(start + batch_size, total)}/{total}")
        return final_chunks, failed

    def embed_temp_chunks(self, chunks: list[dict[str, Any]], client: BGEM3EmbeddingFunction,
                          prefix: str = "") -> list[dict[str, Any]]:
        """对单个批次编码，返回携带向量的 chunk 副本。"""
        contents = [f"{prefix}\n{chunk.get('content') or ''}".strip() for chunk in chunks]
        vector_result = client.encode_documents(contents)
        csr = vector_result["sparse"]
        dense_list = vector_result["dense"]

        result: list[dict[str, Any]] = []
        for index, chunk in enumerate(chunks):
            try:
                sparse_vector = {
                    int(token_id): float(weight)
                    for token_id, weight in zip(
                        csr.indices[csr.indptr[index]:csr.indptr[index + 1]],
                        csr.data[csr.indptr[index]:csr.indptr[index + 1]],
                    )
                }
                result.append({
                    **chunk,
                    "dense_vector": dense_list[index].tolist(),
                    "sparse_vector": sparse_vector,
                })
            except Exception as exc:
                self.logger.warning(f"chunk {chunk.get('chunk_id', index)} 向量解析失败：{exc}")
        return result

    def _backup_data(self, state: ImportGraphState) -> None:
        local_dir = state.get("file_dir", "")
        if not local_dir:
            return
        try:
            os.makedirs(local_dir, exist_ok=True)
            with open(os.path.join(local_dir, "chunks_embedded.json"), "w", encoding="utf-8") as fp:
                json.dump(state.get("chunks"), fp, ensure_ascii=False, indent=4)
        except Exception as exc:
            self.logger.warning(f"备份失败：{exc}")


if __name__ == "__main__":
    setup_logging()
    state = {
        "doc_name": "云南景点推荐.md",
        "chunks": [{"chunk_id": "demo:0", "content": "丽江古城位于云南丽江。"}],
    }
    result = BgeEmbeddingNode()(state)
    print(json.dumps(result, ensure_ascii=False, indent=2)[:1000])
