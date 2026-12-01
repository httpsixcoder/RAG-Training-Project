"""评估模块配置（环境变量驱动，可被 API config 快照覆盖）。

对齐 03_评估模块API.md 2.4 EvalConfig，并新增：
- Langfuse 链路追踪开关/凭据；
- token 单价（用于金额监控）；
- RAGAS / 压测参数。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from typing import Any, Optional


def _env_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass
class EvalConfig:
    """评估配置。字段与前端 readConfig / EvalConfig 契约一致。"""

    # ---- 检索参数快照（对齐 API 2.4）----
    top_k: int = field(default_factory=lambda: _env_int("EVAL_TOP_K", 20))
    top_n: int = field(default_factory=lambda: _env_int("EVAL_TOP_N", 5))
    rrf_k: int = field(default_factory=lambda: _env_int("EVAL_RRF_K", 60))
    enable_hyde: bool = field(default_factory=lambda: _env_bool("EVAL_ENABLE_HYDE", True))
    enable_mcp: bool = field(default_factory=lambda: _env_bool("EVAL_ENABLE_MCP", True))
    llm_model: str = field(default_factory=lambda: os.getenv("EVAL_LLM_MODEL", "qwen-flash"))
    embedding_model: str = field(default_factory=lambda: os.getenv("EVAL_EMBEDDING_MODEL", "bge-m3"))
    chunk_size: Optional[int] = None
    chunk_overlap: Optional[int] = None

    # ---- RAGAS ----
    ragas_enabled: bool = field(default_factory=lambda: _env_bool("RAGAS_ENABLED", True))
    ragas_timeout: int = field(default_factory=lambda: _env_int("RAGAS_TIMEOUT", 300))
    ragas_max_retries: int = field(default_factory=lambda: _env_int("RAGAS_MAX_RETRIES", 2))
    ragas_max_workers: int = field(default_factory=lambda: _env_int("RAGAS_MAX_WORKERS", 2))
    ragas_batch_size: int = field(default_factory=lambda: _env_int("RAGAS_BATCH_SIZE", 10))

    # ---- 数据集自动生成 ----
    dataset_generate_max_cases: int = field(default_factory=lambda: _env_int("EVAL_DATASET_MAX_CASES", 200))

    # ---- Langfuse 链路追踪 ----
    langfuse_enabled: bool = field(default_factory=lambda: _env_bool("LANGFUSE_ENABLED", False))
    langfuse_public_key: str = field(default_factory=lambda: os.getenv("LANGFUSE_PUBLIC_KEY", ""))
    langfuse_secret_key: str = field(default_factory=lambda: os.getenv("LANGFUSE_SECRET_KEY", ""))
    langfuse_host: str = field(default_factory=lambda: os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com"))
    langfuse_sample_rate: float = field(default_factory=lambda: _env_float("LANGFUSE_SAMPLE_RATE", 1.0))

    # ---- token 单价（元 / 1M tokens），用于金额监控 ----
    # 默认按通义千问 qwen-flash 公开价：输入 0.3 / 输出 0.6（可 .env 覆盖）
    price_input_per_m: float = field(default_factory=lambda: _env_float("LLM_PRICE_INPUT_PER_M", 0.3))
    price_output_per_m: float = field(default_factory=lambda: _env_float("LLM_PRICE_OUTPUT_PER_M", 0.6))
    currency: str = field(default_factory=lambda: os.getenv("EVAL_CURRENCY", "CNY"))

    @classmethod
    def from_env(cls) -> "EvalConfig":
        return cls()

    def contract_dict(self) -> dict[str, Any]:
        """仅输出 API 契约中的参数快照字段。"""
        return {
            "top_k": self.top_k,
            "top_n": self.top_n,
            "rrf_k": self.rrf_k,
            "enable_hyde": self.enable_hyde,
            "enable_mcp": self.enable_mcp,
            "llm_model": self.llm_model,
            "embedding_model": self.embedding_model,
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
        }

    @staticmethod
    def normalize_config(raw: Optional[dict[str, Any]], base: Optional["EvalConfig"] = None) -> dict[str, Any]:
        """校验并裁剪前端提交的 config，返回完整快照。

        约束（API 2.4）：
        - top_k 1~100；top_n 1~20 且 <= top_k；rrf_k 1~1000
        - chunk_size null 或 200~2000；chunk_overlap null 或 >=0
        """
        from processor.eval_process.exceptions import ConfigurationError

        cfg = base or get_config()
        data = cfg.contract_dict()
        for key in list(data.keys()):
            if raw and key in raw and raw[key] is not None:
                data[key] = raw[key]

        def as_int(name: str, lo: int, hi: int) -> int:
            try:
                value = int(data[name])
            except (TypeError, ValueError):
                raise ConfigurationError(f"{name} 必须为整数")
            if not lo <= value <= hi:
                raise ConfigurationError(f"{name} 需在 {lo}~{hi} 之间")
            return value

        data["top_k"] = as_int("top_k", 1, 100)
        data["top_n"] = as_int("top_n", 1, 20)
        data["rrf_k"] = as_int("rrf_k", 1, 1000)
        if data["top_n"] > data["top_k"]:
            raise ConfigurationError("top_n 不能大于 top_k")
        for key in ("enable_hyde", "enable_mcp"):
            data[key] = bool(data[key])
        if data["chunk_size"] is not None:
            try:
                size = int(data["chunk_size"])
            except (TypeError, ValueError):
                raise ConfigurationError("chunk_size 必须为整数或 null")
            if not 200 <= size <= 2000:
                raise ConfigurationError("chunk_size 需在 200~2000 之间或为 null")
            data["chunk_size"] = size
        if data["chunk_overlap"] is not None:
            try:
                overlap = int(data["chunk_overlap"])
            except (TypeError, ValueError):
                raise ConfigurationError("chunk_overlap 必须为整数或 null")
            if overlap < 0:
                raise ConfigurationError("chunk_overlap 需 >=0 或为 null")
            data["chunk_overlap"] = overlap
        if not str(data.get("llm_model") or "").strip():
            data["llm_model"] = cfg.llm_model
        if not str(data.get("embedding_model") or "").strip():
            data["embedding_model"] = cfg.embedding_model
        return data


_default = EvalConfig()


def get_config() -> EvalConfig:
    return _default


def set_config(config: EvalConfig) -> None:
    global _default
    if config is None:
        raise ValueError("EvalConfig 不能为 None")
    _default = config


def reset_config() -> EvalConfig:
    global _default
    _default = EvalConfig.from_env()
    return _default


def all_field_names() -> list[str]:
    return [f.name for f in fields(EvalConfig)]
