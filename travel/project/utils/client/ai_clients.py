import logging
import os
import threading
from typing import Any, Optional, Sequence

import requests
from langchain_openai import ChatOpenAI
from openai import OpenAI
from pymilvus.model.hybrid import BGEM3EmbeddingFunction
#pip install flagembedding
from FlagEmbedding import FlagReranker
from utils.client.base import BaseClientManager, logger
import logging
from typing import Optional


class LockedEmbedding:
    """BGE-M3 串行包装。

    FlagEmbedding / torch 的模型实例不是线程安全的：查询链路里 vector 与 hyde
    两路检索并发调用同一个实例时，Windows + CUDA 下会直接触发进程级崩溃
    （没有 Python 异常，前端只能看到“生成失败”）。这里统一串行化。
    """

    def __init__(self, inner: Any, lock: threading.Lock):
        self._inner = inner
        self._lock = lock

    def encode_queries(self, *args, **kwargs):
        with self._lock:
            return self._inner.encode_queries(*args, **kwargs)

    def encode_documents(self, *args, **kwargs):
        with self._lock:
            return self._inner.encode_documents(*args, **kwargs)

    def __getattr__(self, item):
        return getattr(self._inner, item)


class CloudRerankClient:
    """DashScope gte-rerank 云端重排。

    本地 BGE-Reranker-large 与 BGE-M3 同时驻留显存，6G 卡上极易 OOM 并让
    整个进程崩溃；默认改用云端重排，接口不可用时由调用方降级为 RRF 排序。
    """

    DEFAULT_URL = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"

    def __init__(self, api_key: str, model: str = "gte-rerank-v2",
                 url: str | None = None, timeout: float = 20.0, batch_size: int = 20):
        if not api_key:
            raise ValueError("缺少 DASHSCOPE_API_KEY，无法调用云端重排")
        self.api_key = api_key
        self.model = model
        self.url = url or self.DEFAULT_URL
        self.timeout = timeout
        self.batch_size = max(1, batch_size)

    def compute_score(self, sentence_pairs: Sequence[tuple[str, str]],
                      normalize: bool = True, **_: Any) -> list[float]:
        """兼容 FlagReranker.compute_score 的签名，返回与输入同序的分数。"""
        if not sentence_pairs:
            return []
        query = sentence_pairs[0][0]
        documents = [pair[1] for pair in sentence_pairs]
        return self.rank(query, documents)

    def rank(self, query: str, documents: Sequence[str]) -> list[float]:
        scores: list[float] = [0.0] * len(documents)
        for start in range(0, len(documents), self.batch_size):
            chunk = list(documents[start:start + self.batch_size])
            payload = {
                "model": self.model,
                "input": {"query": query, "documents": chunk},
                "parameters": {"return_documents": False, "top_n": len(chunk)},
            }
            resp = requests.post(
                self.url,
                headers={"Authorization": f"Bearer {self.api_key}",
                         "Content-Type": "application/json"},
                json=payload,
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"云端重排 HTTP {resp.status_code}: {resp.text[:200]}")
            results = ((resp.json() or {}).get("output") or {}).get("results") or []
            for item in results:
                index = item.get("index")
                if isinstance(index, int) and 0 <= index < len(chunk):
                    scores[start + index] = float(item.get("relevance_score") or 0.0)
        return scores


class AIClients(BaseClientManager):
    """
    AI 模型类客户端： OpenAI(VLM)
    """
    _openai_client: Optional[OpenAI] = None
    _openai_lock = threading.Lock()

    @classmethod
    def get_openai(cls) -> OpenAI:
        return cls._get_or_create("_openai_client", cls._openai_lock, cls._create_openai)

    @classmethod
    def _create_openai(cls) -> OpenAI:
        try:
            api_key = cls._require_env("DASHSCOPE_API_KEY")
            base_url = cls._require_env("OPENAI_API_BASE")
            client = OpenAI(
                api_key=api_key,
                base_url=base_url
            )
            logger.info(f"OpenAI API 创建成功:{base_url}")
            return client
        except EnvironmentError:
            raise
        except Exception as e:
            logger.error(f"OpenAI API 创建失败:{e}")
            raise ConnectionError(f"OpenAI连接失败:{e}") from e

    """
    LLM客户端：
    """
    _openai_llm_text_client: Optional[ChatOpenAI] = None
    _openai_llm_text_lock = threading.Lock()

    _openai_llm_json_client: Optional[ChatOpenAI] = None
    _openai_llm_json_lock = threading.Lock()

    @classmethod
    def get_llm_openai(cls, response_format: bool=True) -> ChatOpenAI:
        if response_format:
            #_create_llm_openai(response_format) 加了 () 立即执行，应改为 lambda: 延迟执行
            return cls._get_or_create("_openai_llm_json_client", cls._openai_llm_json_lock, lambda: cls._create_llm_openai(response_format))
        else:
            return cls._get_or_create("_openai_llm_text_client", cls._openai_llm_text_lock, lambda: cls._create_llm_openai(response_format))
    @classmethod
    def _create_llm_openai(cls, response_format) -> ChatOpenAI:
        try:
            api_key = cls._require_env("DASHSCOPE_API_KEY")
            base_url = cls._require_env("OPENAI_API_BASE")
            model_name = cls._require_env("LLM_DEFAULT_MODEL")

            model_kwargs = {}
            if response_format:
                model_kwargs['response_format'] = {"type": "json_object"}

            # 文本生成默认 0.1（可控但保留表达力）；JSON 结构化输出保持 0，保证字段稳定
            env_name = "LLM_JSON_TEMPERATURE" if response_format else "LLM_DEFAULT_TEMPERATURE"
            try:
                temperature = float(os.getenv(env_name, "0" if response_format else "0.1"))
            except (TypeError, ValueError):
                temperature = 0.0 if response_format else 0.1

            client = ChatOpenAI(
                model_name=model_name,
                openai_api_key=api_key,
                openai_api_base=base_url,
                temperature=temperature,
                model_kwargs=model_kwargs
            )
            logger.info(f"ChatOpenAI LLM 客户端初始化成功（temperature={temperature}）")
            return client
        except EnvironmentError:
            raise
        except Exception as e:
            logger.error(f"ChatOpenAI LLM 客户端初始化失败:{e}")
            raise ConnectionError(f"ChatOpenAI LLM 连接失败:{e}") from e

    """
    BGE-M3客户端：
    """
    _bge_m3_client: Optional[BGEM3EmbeddingFunction] = None
    _bge_m3_lock = threading.Lock()
    _bge_m3_encode_lock = threading.Lock()
    _cloud_rerank_client: Optional["CloudRerankClient"] = None
    _cloud_rerank_lock = threading.Lock()

    @classmethod
    def get_bge_m3_client(cls) -> BGEM3EmbeddingFunction:
        inner = cls._get_or_create("_bge_m3_client", cls._bge_m3_lock, cls._create_bge_m3_client)
        return LockedEmbedding(inner, cls._bge_m3_encode_lock)

    @classmethod
    def get_cloud_rerank_client(cls) -> "CloudRerankClient":
        """云端重排客户端（默认重排后端）。"""
        return cls._get_or_create(
            "_cloud_rerank_client", cls._cloud_rerank_lock, cls._create_cloud_rerank_client
        )

    @classmethod
    def _create_cloud_rerank_client(cls) -> "CloudRerankClient":
        api_key = os.getenv("DASHSCOPE_API_KEY") or os.getenv("OPENAI_API_KEY", "")
        try:
            client = CloudRerankClient(
                api_key=api_key,
                model=os.getenv("CLOUD_RERANK_MODEL", "gte-rerank-v2"),
                url=os.getenv("CLOUD_RERANK_URL") or None,
                timeout=float(os.getenv("CLOUD_RERANK_TIMEOUT", "20")),
            )
            logger.info(f"云端重排客户端初始化成功：{client.model}")
            return client
        except Exception as exc:
            logger.error(f"云端重排客户端初始化失败：{exc}")
            raise ConnectionError(f"云端重排客户端创建失败：{exc}") from exc

    @classmethod
    def _create_bge_m3_client(cls) -> BGEM3EmbeddingFunction:
        try:
            model_name = cls._require_env("BGE_M3_PATH")
            device = cls._require_env("BGE_DEVICE")
            fp16 = cls._require_env("BGE_FP16")

            bge_m3_ef = BGEM3EmbeddingFunction(
                model_name=model_name,
                device=device,
                use_fp16=fp16,
            )
            logger.info(f"bge_m3客户端初始化成功")
            return bge_m3_ef
        except EnvironmentError:
            raise
        except Exception as e:
            logger.error(f"bge_m3客户端初始化失败:{e}")
            raise ConnectionError(f"bge_m3客户端创建失败:{e}") from e


    """
    BGE-M3重排序模型客户端：
    """
    _bge_m3_rerank_client: Optional[FlagReranker] = None
    _bge_m3_rerank_lock = threading.Lock()

    @classmethod
    def get_bge_m3_rerank_client(cls) -> FlagReranker:
        return cls._get_or_create("_bge_m3_rerank_client", cls._bge_m3_rerank_lock, cls._create_bge_m3_rerank_client)

    @classmethod
    def _create_bge_m3_rerank_client(cls) -> FlagReranker:
        try:
            model_name_or_path = cls._require_env("BGE_RERANKER_LARGE")
            device = cls._require_env("BGE_DEVICE")
            fp16_str = cls._require_env("BGE_FP16")
            fp16 = fp16_str.lower() in ("true","1")

            reranker = FlagReranker( # 交叉编码器
                model_name_or_path=model_name_or_path,
                #model_name_or_path="D:\\ai_models\\modelscope_cache\\models\\BAAI\\BAAI\\bge-reranker-large",
                device=device,  # GPU 加速
                use_fp16=fp16  # 半精度推理
            )
            logger.info(f"bge_m3_rerank客户端初始化成功")
            return reranker
        except EnvironmentError:
            raise
        except Exception as e:
            logger.error(f"bge_m3_rerank客户端初始化失败:{e}")
            raise ConnectionError(f"bge_m3_rerank客户端创建失败:{e}") from e


if __name__ == "__main__":
    print(AIClients.get_bge_m3_rerank_client())