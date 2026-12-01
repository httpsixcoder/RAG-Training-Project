"""查询流程配置（旅游 RAG 版）。

所有可变参数集中在 Settings，支持环境变量覆盖；字段名兼容旧版商品场景配置。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class QueryConfig:
    """查询配置。"""

    # ==================== 检索参数（对齐 API RetrievalOptions） ====================
    # top_k 是每路检索的召回条数（混合检索/向量路与 HyDE 路共用），也是硬上限
    top_k: int = field(default_factory=lambda: _env_int("QUERY_TOP_K", 5))
    top_n: int = field(default_factory=lambda: _env_int("QUERY_TOP_N", 5))
    rrf_k: int = field(default_factory=lambda: _env_int("RRF_K", 60))
    rrf_max_results: int = field(default_factory=lambda: _env_int("RRF_MAX_RESULTS", 5))
    enable_hyde: bool = field(default_factory=lambda: _env_bool("ENABLE_HYDE", True))
    enable_mcp: bool = field(default_factory=lambda: _env_bool("ENABLE_MCP", True))
    enable_spot_recognition: bool = field(
        default_factory=lambda: _env_bool("ENABLE_SPOT_RECOGNITION", True)
    )
    # 提问完整性校验：识别不出景点/城市（含只打招呼、只问"推荐一下"）时，
    # 不检索、不生成，直接回澄清话术让用户补充地点
    enable_clarify_guard: bool = field(
        default_factory=lambda: _env_bool("ENABLE_CLARIFY_GUARD", True)
    )

    # ==================== 文本与历史 ====================
    max_context_chars: int = field(
        default_factory=lambda: _env_int("MAX_CONTEXT_CHARS", 12000)
    )
    history_limit: int = field(default_factory=lambda: _env_int("HISTORY_LIMIT", 6))
    # 答案长度硬上限：不限制时模型会把 5 条上下文里的优惠价、套票、周边店全写进来，
    # 答案越长，Answer Correctness 的"多余断言"越多（实测 0.35~0.52）。
    answer_max_tokens: int = field(
        default_factory=lambda: _env_int("ANSWER_MAX_TOKENS", 600)
    )

    # ==================== Rerank / 兜底 ====================
    # 最终保留条数由"断崖截断 + [min_keep, max_keep] 夹取"决定
    rerank_min_keep: int = field(default_factory=lambda: _env_int("RERANK_MIN_KEEP", 3))
    rerank_max_keep: int = field(default_factory=lambda: _env_int("RERANK_MAX_KEEP", 5))
    rerank_max_top_k: int = field(default_factory=lambda: _env_int("RERANK_MAX_TOP_K", 5))
    # 断崖判定：相邻分数落差 >= gap_abs 且 相对跌幅 >= gap_ratio，才算一次"断崖"
    rerank_gap_abs: float = field(default_factory=lambda: _env_float("RERANK_GAP_ABS", 0.15))
    rerank_gap_abs_api: float = field(
        default_factory=lambda: _env_float("RERANK_GAP_ABS_API", 0.05)
    )
    rerank_gap_ratio: float = field(default_factory=lambda: _env_float("RERANK_GAP_RATIO", 0.25))
    min_rerank_score: float = field(
        default_factory=lambda: _env_float("MIN_RERANK_SCORE", 0.20)
    )
    # 最终上下文里的"联网结果"配额：网页长文关键词密集，云端 rerank 天然给高分，
    # 不设上限会把本地语料（权威、可引用、无版权风险）整条挤出去。
    # 实测：同一问题网页 0.82~0.88，语料 0.50~0.55 → 不配额时 5 条上下文全是网页。
    # 默认 1：只让 1 条网页进入上下文（实测 2 条时仍会出现"上岛时间 vs 开放时间"的混用）。
    # 设为 >= rerank_max_keep 即退回"纯断崖截断"的旧行为。
    web_max_in_context: int = field(
        default_factory=lambda: _env_int("WEB_MAX_IN_CONTEXT", 1)
    )
    # 本地语料进入上下文的分数下限：低于该值的本地块让位给联网结果，
    # 避免"为了保本地"塞进不相关的内容。
    # 注意：云端 rerank 对长语料块的打分整体偏低（实测同一批问题 0.14~0.20），
    # 绝对阈值会把"整批本地块"判死（Q9 曾因此 5 条上下文全是网页）。
    # 实际生效的下限 = min(本值, 本地最高分 × local_rel_floor)，见 rerank._select_by_source。
    local_min_score_for_context: float = field(
        default_factory=lambda: _env_float("LOCAL_MIN_SCORE_FOR_CONTEXT", 0.25)
    )
    local_rel_floor: float = field(
        default_factory=lambda: _env_float("LOCAL_REL_FLOOR", 0.6)
    )
    # 本地保底条数：只要本地有候选，上下文里至少留这么多条，
    # 不再允许"本地全被判低分 → 整段换成网页"的退化。
    min_local_in_context: int = field(
        default_factory=lambda: _env_int("MIN_LOCAL_IN_CONTEXT", 2)
    )
    # 知识库优先：本地首条重排分达到该阈值即认为"语料已覆盖"，
    # 本次不再让网页进入上下文（网页只用于语料真的没有的时候）。
    # 实测 1 条 1000 字网页软文足以把答案带偏：Q1 开放时间 8:30→8:00、
    # Q5 人均 80~120→71 元、Q7 束河→大研古城。
    web_gate_local_score: float = field(
        default_factory=lambda: _env_float("WEB_GATE_LOCAL_SCORE", 0.30)
    )
    # 邻块扩散：命中块的同一文档前后邻居一起进上下文（小片检索、大片阅读）。
    # 住宿/线路这类"表格 + 说明"文档被标题切开后，答案常落在邻块里：
    # Q7 的"带老人小孩：束河优先"在命中块的下一块，Q9 的"D5 玉龙雪山"在下下一块。
    neighbor_expand: bool = field(
        default_factory=lambda: _env_bool("NEIGHBOR_EXPAND", True)
    )
    neighbor_expand_max: int = field(
        default_factory=lambda: _env_int("NEIGHBOR_EXPAND_MAX", 2)
    )
    # 结构锚点加分：问题里出现"D5 / 第五天 / 三日"这类日程锚点时，
    # 命中同样锚点的本地块加权，避免"线路总览"压过"逐日说明"。
    anchor_boost: float = field(
        default_factory=lambda: _env_float("ANCHOR_BOOST", 0.08)
    )
    # 重排后端：api=云端 gte-rerank（默认，不占显存）；local=本地 BGE-Reranker；
    # off=不重排，直接按 RRF/向量分排序。
    rerank_backend: str = field(
        default_factory=lambda: (os.getenv("RERANK_BACKEND", "api") or "api").strip().lower()
    )
    rerank_timeout: float = field(
        default_factory=lambda: _env_float("RERANK_TIMEOUT", 20.0)
    )
    # 云端分数分布普遍偏低（0.1~0.5），单独给阈值，避免被本地阈值全部过滤
    min_rerank_score_api: float = field(
        default_factory=lambda: _env_float("MIN_RERANK_SCORE_API", 0.05)
    )

    # ==================== 检索 / 向量 ====================
    embedding_search_limit: int = field(
        default_factory=lambda: _env_int("EMBEDDING_SEARCH_LIMIT", 5)
    )
    hyde_search_limit: int = field(default_factory=lambda: _env_int("HYDE_SEARCH_LIMIT", 5))
    web_search_limit: int = field(default_factory=lambda: _env_int("WEB_SEARCH_LIMIT", 5))
    query_embedding_dim: int = field(
        default_factory=lambda: _env_int("QUERY_EMBEDDING_DIM", 1024)
    )
    route_timeout_seconds: int = field(default_factory=lambda: _env_int("ROUTE_TIMEOUT_SECONDS", 15))

    # ============ 景点收敛（以景点为组织维度） ============
    # 开启后，查询先按识别到的目的地（city）在 Milvus 里收敛范围，
    # 避免「问丽江的住宿却召回三亚的攻略」这类跨目的地噪声。
    enable_spot_filter: bool = field(
        default_factory=lambda: _env_bool("ENABLE_SPOT_FILTER", True)
    )
    # 单路命中低于该条数时，认为城市收敛过窄（可能是识别偏差），自动退回全库重试
    spot_filter_min_hits: int = field(
        default_factory=lambda: _env_int("SPOT_FILTER_MIN_HITS", 3)
    )

    # ==================== 旧版商品配置（保留兼容） ====================
    item_name_high_confidence: float = field(
        default_factory=lambda: _env_float("ITEM_NAME_HIGH_CONFIDENCE", 0.7)
    )
    item_name_mid_confidence: float = field(
        default_factory=lambda: _env_float("ITEM_NAME_MID_CONFIDENCE", 0.6)
    )
    item_name_max_options: int = field(default_factory=lambda: _env_int("ITEM_NAME_MAX_OPTIONS", 5))
    item_name_dense_weight: float = field(default_factory=lambda: _env_float("ITEM_NAME_DENSE_WEIGHT", 0.5))
    item_name_sparse_weight: float = field(default_factory=lambda: _env_float("ITEM_NAME_SPARSE_WEIGHT", 0.5))

    # ==================== LLM / Milvus / MCP ====================
    openai_api_base: str = field(default_factory=lambda: os.getenv("OPENAI_API_BASE", ""))
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    default_model: str = field(default_factory=lambda: os.getenv("LLM_DEFAULT_MODEL", "qwen-flash"))
    item_model: str = field(default_factory=lambda: os.getenv("ITEM_MODEL", "qwen-flash"))
    milvus_url: str = field(default_factory=lambda: os.getenv("MILVUS_URL", ""))
    chunks_collection: str = field(
        default_factory=lambda: os.getenv("CHUNKS_COLLECTION", "trainRAG_chunks")
    )
    item_name_collection: str = field(
        default_factory=lambda: os.getenv("ITEM_NAME_COLLECTION", "trainRAG_item_names")
    )
    mcp_dashscope_base_url: str = field(
        default_factory=lambda: os.getenv("MCP_DASHSCOPE_BASE_URL", "")
    )
    mcp_dashscope_api_key: str = field(default_factory=lambda: os.getenv("DASHSCOPE_API_KEY", ""))

    @classmethod
    def from_env(cls) -> "QueryConfig":
        return cls()

    def options(self, overrides: Optional[dict] = None) -> dict[str, Any]:
        """合并请求级 options 与服务级配置，并做上下限裁剪。"""
        opts: dict[str, Any] = {
            "top_k": self.top_k,
            "top_n": self.top_n,
            "rrf_k": self.rrf_k,
            "enable_hyde": self.enable_hyde,
            "enable_mcp": self.enable_mcp,
        }
        for key in opts:
            if overrides and key in overrides and overrides[key] is not None:
                opts[key] = overrides[key]
        opts["top_k"] = max(1, min(100, int(opts["top_k"])))
        opts["top_n"] = max(1, min(20, int(opts["top_n"])))
        opts["top_n"] = min(opts["top_n"], opts["top_k"])
        opts["rrf_k"] = max(1, min(1000, int(opts["rrf_k"])))
        opts["enable_hyde"] = bool(opts["enable_hyde"])
        opts["enable_mcp"] = bool(opts["enable_mcp"])
        return opts


_config: Optional[QueryConfig] = None


def get_config() -> QueryConfig:
    global _config
    if _config is None:
        _config = QueryConfig.from_env()
    return _config


def set_config(config: Optional[QueryConfig]) -> None:
    """便于测试/服务端覆盖配置。"""
    global _config
    _config = config or QueryConfig.from_env()
