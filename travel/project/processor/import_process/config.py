"""导入流程配置管理。

所有可变参数从环境变量读取；旅游 RAG 新增参数都有安全默认值，
保证旧环境缺少配置时链路仍可运行。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional, Set

from dotenv import load_dotenv

load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class ImportConfig:
    """导入流程配置。"""

    # ============ 文档切分 ============
    max_content_length: int = field(default_factory=lambda: int(os.getenv("CHUNK_SIZE", "1000")))
    min_content_length: int = 200
    max_title_length: int = 50
    overlap_sentences: int = 1
    image_extensions: Set[str] = field(
        default_factory=lambda: {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}
    )

    # ============ 旅游 RAG 新增：切块 / 元数据 ============
    default_chunk_size: int = field(default_factory=lambda: int(os.getenv("CHUNK_SIZE", "1000")))
    default_chunk_overlap: int = field(default_factory=lambda: int(os.getenv("CHUNK_OVERLAP", "100")))
    chunks_collection: str = field(
        default_factory=lambda: os.getenv("CHUNKS_COLLECTION") or "trainRAG_chunks"
    )
    raw_docs_bucket: str = field(
        default_factory=lambda: os.getenv("RAW_DOCS_BUCKET", "trainrag-raw-docs")
    )
    extracted_images_bucket: str = field(
        default_factory=lambda: os.getenv("EXTRACTED_IMAGES_BUCKET", "trainrag-extracted-images")
    )
    source_url_prefix: str = field(default_factory=lambda: os.getenv("SOURCE_URL_PREFIX", ""))
    enable_vlm_default: bool = field(default_factory=lambda: _env_bool("ENABLE_VLM", False))
    enable_topic_recognition: bool = field(
        default_factory=lambda: _env_bool("ENABLE_TOPIC_RECOGNITION", False)
    )

    # ============ 商品/主题识别（旧节点兼容） ============
    item_name_chunk_k: int = 3
    item_name_chunk_size: int = 2500

    # ============ 图片上下文 ============
    img_content_length: int = 200

    # ============ LLM / VLM ============
    openai_api_base: str = field(default_factory=lambda: os.getenv("OPENAI_API_BASE", ""))
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    vl_model: str = field(default_factory=lambda: os.getenv("VL_MODEL", ""))
    item_model: str = field(default_factory=lambda: os.getenv("ITEM_MODEL", ""))
    default_model: str = field(default_factory=lambda: os.getenv("LLM_DEFAULT_MODEL", ""))

    # ============ MinerU ============
    mineru_backend: str = field(default_factory=lambda: os.getenv("MINERU_BACKEND", "pipeline"))
    mineru_timeout_seconds: int = field(
        default_factory=lambda: int(os.getenv("MINERU_TIMEOUT_SECONDS", "1800"))
    )
    # MinerU 设备：小显存卡上跑 pipeline 布局模型容易 CUDA OOM，默认回退 CPU；
    # 需要 GPU 加速时设 MINERU_DEVICE_MODE=cuda
    mineru_device_mode: str = field(
        default_factory=lambda: (os.getenv("MINERU_DEVICE_MODE", "cpu") or "cpu").strip().lower()
    )
    # 文本型 PDF 先用 pypdf 直读文本层（秒级、不占显存），失败或文本过少再走 MinerU
    pdf_fast_text_extract: bool = field(
        default_factory=lambda: _env_bool("PDF_FAST_TEXT_EXTRACT", True)
    )
    # 每页平均有效字符数低于该值时，视为扫描件，交给 MinerU
    pdf_text_min_chars: int = field(
        default_factory=lambda: int(os.getenv("PDF_TEXT_MIN_CHARS", "60"))
    )

    # ============ Milvus ============
    milvus_url: str = field(default_factory=lambda: os.getenv("MILVUS_URL", ""))
    item_name_collection: str = field(default_factory=lambda: os.getenv("ITEM_NAME_COLLECTION", ""))
    entity_name_collection: str = field(default_factory=lambda: os.getenv("ENTITY_NAME_COLLECTION", ""))

    # ============ MinIO ============
    minio_endpoint: str = field(default_factory=lambda: os.getenv("MINIO_ENDPOINT", ""))
    minio_access_key: str = field(default_factory=lambda: os.getenv("MINIO_ACCESS_KEY", ""))
    minio_secret_key: str = field(default_factory=lambda: os.getenv("MINIO_SECRET_KEY", ""))
    minio_bucket: str = field(default_factory=lambda: os.getenv("MINIO_BUCKET_NAME", ""))
    minio_secure: bool = field(default_factory=lambda: _env_bool("MINIO_SECURE", False))

    # ============ 向量 ============
    embedding_dim: int = field(default_factory=lambda: int(os.getenv("EMBEDDING_DIM", "1024")))
    # 导入链路固定使用本地 BGE-M3（稠密 1024 维）；与 OpenAI text-embedding-v4
    # 的 EMBEDDING_DIM=1536 区分，避免建集合时维度不匹配。
    import_embedding_dim: int = field(
        default_factory=lambda: int(os.getenv("IMPORT_EMBEDDING_DIM", "1024"))
    )
    embedding_batch_size: int = field(
        default_factory=lambda: max(1, int(os.getenv("EMBEDDING_BATCH_SIZE", "8")))
    )

    # ============ 图片摘要限流 ============
    requests_per_minute: int = 15

    @classmethod
    def from_env(cls) -> "ImportConfig":
        """从环境变量加载配置。"""
        return cls()

    def get_minio_base_url(self) -> str:
        """返回可用于拼接访问地址的 MinIO 基础 URL。"""
        protocol = "https://" if self.minio_secure else "http://"
        return f"{protocol}{self.minio_endpoint}".rstrip("/")

    def get_source_url(self, object_path: str) -> str:
        """把对象存储路径转换为可访问 URL；未配置 MinIO 时返回原路径。

        注意：object_path 是「桶内对象名」，拼接时必须带上桶名，否则会被 MinIO
        当成桶名解析（返回 403 / NoSuchBucket）。SOURCE_URL_PREFIX 用于显式指定
        完整前缀（例如反代到 https://img.example.com/extracted-images）。
        """
        if not object_path:
            return ""
        if object_path.startswith(("http://", "https://")):
            return object_path
        if not self.minio_endpoint:
            return object_path
        if self.source_url_prefix:
            prefix = self.source_url_prefix.rstrip("/")
            return f"{prefix}/{object_path.lstrip('/')}"
        bucket = self.extracted_images_bucket.strip("/")
        return f"{self.get_minio_base_url()}/{bucket}/{object_path.lstrip('/')}"


_config: Optional[ImportConfig] = None


def get_config() -> ImportConfig:
    """获取配置单例。"""
    global _config
    if _config is None:
        _config = ImportConfig.from_env()
    return _config


def reset_config() -> None:
    """重置配置单例（测试用）。"""
    global _config
    _config = None
