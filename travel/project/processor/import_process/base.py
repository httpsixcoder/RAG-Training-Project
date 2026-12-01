"""导入流程节点基类。

在原有统一日志/异常处理基础上，增加：
- 节点阶段进度上报；
- 每个节点执行前后的摘要快照（用于生成「修改前 vs 修改后」对比）。
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, Optional, TypeVar

from processor.import_process.config import ImportConfig, get_config
from processor.import_process.exceptions import ImportProcessError
from processor.import_process.progress import NODE_STAGES, get_progress_store

T = TypeVar("T")


def _state_summary(state: Any) -> dict[str, Any]:
    """生成状态摘要，避免把大段正文写入进度记录。"""
    if not isinstance(state, dict):
        return {}
    summary: dict[str, Any] = {}
    for key in (
        "doc_id", "doc_name", "file_ext", "source_path", "md_path",
        "page_count", "image_count", "chunk_size", "chunk_overlap",
    ):
        value = state.get(key)
        if value not in (None, "", 0, False):
            summary[key] = value
    md_content = state.get("md_content")
    if md_content:
        summary["md_chars"] = len(md_content)
    chunks = state.get("chunks")
    if chunks is not None:
        summary["chunks"] = len(chunks)
    return summary


class BaseNode(ABC):
    """所有导入节点共用的基类。子类实现 ``process`` 即可。"""

    name: str = "base_node"

    def __init__(self, config: Optional[ImportConfig] = None):
        self.config = config or get_config()
        self.logger = logging.getLogger(f"import.{self.name}")

    # ---------------- 进度与对比钩子 ----------------

    def capture_before(self, state: T) -> dict[str, Any]:
        """节点执行前的摘要，子类可覆盖以记录更具体的字段。"""
        return _state_summary(state)

    def capture_after(self, state: T) -> dict[str, Any]:
        """节点执行后的摘要，子类可覆盖以记录更具体的字段。"""
        return _state_summary(state)

    def report(self, state: T, progress: int, message: str = "") -> None:
        """节点向任务进度存储上报进度。"""
        task_id = state.get("task_id") if isinstance(state, dict) else None
        if not task_id:
            return
        stage, _ = NODE_STAGES.get(self.name, (state.get("stage", "uploaded"), progress))
        get_progress_store().update_progress(task_id, progress, stage)
        if message:
            self.logger.info(message)

    def skip(self, state: T, reason: str = "") -> None:
        """标记当前节点被跳过（例如关闭 VLM / 主题识别）。"""
        if not isinstance(state, dict):
            return
        task_id = state.get("task_id")
        if task_id:
            get_progress_store().skip_node(task_id, self.name, reason)
        state["__node_skipped__"] = self.name

    # ---------------- 执行入口 ----------------

    def __call__(self, state: T) -> T:
        task_id = state.get("task_id") if isinstance(state, dict) else None
        store = get_progress_store()
        before = self.capture_before(state)
        if task_id:
            store.start_node(task_id, self.name, before)

        self.logger.info(f"--- {self.name} 开始 ---")
        try:
            result = self.process(state)
            self.logger.info(f"--- {self.name} 完成 ---")
        except Exception as exc:
            self.logger.error(f"{self.name} 执行失败: {exc}")
            if task_id:
                store.fail_node(task_id, self.name, str(exc))
            if isinstance(exc, ImportProcessError):
                raise
            raise ImportProcessError(message=str(exc), node_name=self.name, cause=exc) from exc

        if task_id and not (isinstance(result, dict) and result.get("__node_skipped__") == self.name):
            _, target_progress = NODE_STAGES.get(self.name, ("", None))
            store.finish_node(
                task_id,
                self.name,
                after=self.capture_after(result),
                progress=target_progress,
            )
        if isinstance(result, dict):
            result.pop("__node_skipped__", None)
            stage, target_progress = NODE_STAGES.get(self.name, (result.get("stage"), None))
            if target_progress is not None:
                result["stage"] = stage
                result["progress"] = target_progress
        return result

    @abstractmethod
    def process(self, state: T) -> T:
        """节点核心处理逻辑。"""
        raise NotImplementedError

    def log_step(self, step_name: str, message: str = "") -> None:
        """记录步骤日志。"""
        log_msg = f"[{step_name}]"
        if message:
            log_msg += f" {message}"
        self.logger.info(log_msg)


def setup_logging(level: int = logging.INFO) -> None:
    """配置导入流程日志。"""
    logging.basicConfig(
        level=level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
