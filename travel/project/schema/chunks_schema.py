"""Milvus 集合 schema：旅游 RAG 的 travel_chunks。

字段与 API 文档 `01_导入模块API.md` 的 ChunkPreview / 引用结构对齐：
chunk_id、doc_id、chunk_index、page_no、source_path、type(text/image)、text。
保留 content/title 等旧字段，便于历史数据与查询链路平滑迁移。
"""

from dataclasses import dataclass

from pymilvus import DataType, MilvusClient


@dataclass
class ChunksSchemaBase:
    """字段公共配置。"""

    dense_dim: int = 1024
    max_varchar_length: int = 65535

    def __post_init__(self) -> None:
        if self.dense_dim <= 0:
            raise ValueError("dense_dim 必须大于 0")


@dataclass
class ChunksSchemaCreate(ChunksSchemaBase):
    """建集合用的 schema 构造器。"""

    def build_schema(self, milvus_client: MilvusClient):
        schema = milvus_client.create_schema(auto_id=False, enable_dynamic_field=True)
        schema.add_field(
            field_name="chunk_id", datatype=DataType.VARCHAR,
            is_primary=True, max_length=512,
        )
        int_fields = ("chunk_index", "page_no")
        for name in int_fields:
            schema.add_field(field_name=name, datatype=DataType.INT64)

        text_fields = (
            "doc_id", "doc_name", "knowledge_group_id", "source_path",
            "type", "title", "parent_title", "file_title", "text",
            "content", "item_name", "doc_topic", "image_url",
            # 以景点为组织维度的新增字段
            "city", "spots", "section", "section_type",
        )
        for name in text_fields:
            max_len = 64 if name in {"doc_id", "knowledge_group_id"} else 2048
            if name in {"text", "content", "item_name", "doc_topic", "spots"}:
                max_len = self.max_varchar_length
            if name in {"city", "section_type"}:
                max_len = 64
            if name == "section":
                max_len = 512
            schema.add_field(field_name=name, datatype=DataType.VARCHAR, max_length=max_len)

        schema.add_field(field_name="dense_vector", datatype=DataType.FLOAT_VECTOR, dim=self.dense_dim)
        schema.add_field(field_name="sparse_vector", datatype=DataType.SPARSE_FLOAT_VECTOR)
        return schema

    def build_index_params(self, milvus_client: MilvusClient):
        index_params = milvus_client.prepare_index_params()
        index_params.add_index(
            field_name="dense_vector", index_name="dense_index",
            index_type="AUTOINDEX", metric_type="COSINE",
        )
        index_params.add_index(
            field_name="sparse_vector", index_name="sparse_index",
            index_type="SPARSE_INVERTED_INDEX", metric_type="IP",
        )
        return index_params
