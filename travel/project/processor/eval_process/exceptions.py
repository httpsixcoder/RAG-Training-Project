"""评估模块异常定义。"""

from __future__ import annotations

from typing import Any


class EvalProcessError(Exception):
    """评估流程基础异常。"""

    def __init__(self, message: str, node_name: str = "", cause: Any = None):
        self.message = message
        self.node_name = node_name
        self.cause = cause
        super().__init__(message if not node_name else f"[{node_name}] {message}")


class StateFieldError(EvalProcessError):
    pass


class ConfigurationError(EvalProcessError):
    pass


class DatasetError(EvalProcessError):
    pass


class RAGError(EvalProcessError):
    pass


class MetricsError(EvalProcessError):
    pass


class TracingError(EvalProcessError):
    pass
