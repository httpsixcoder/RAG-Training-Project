"""文档主题识别节点（沿用旧节点名 item_name_recognition_node）。

旧项目在这里识别「商品名称」并写入独立的 item_name 集合；旅游 RAG 不再有
商品概念，改造为识别「旅游主题」，并把主题回填到 chunk 元数据中，供
向量化和引用展示使用。LLM 调用默认关闭，可通过 ENABLE_TOPIC_RECOGNITION 开启。
"""

from __future__ import annotations

import json
import os
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from processor.import_process.base import BaseNode, setup_logging
from processor.import_process.exceptions import StateFieldError
from processor.import_process.state import ImportGraphState
from prompt.import_prompt import DOC_TOPIC_SYSTEM_PROMPT, DOC_TOPIC_USER_PROMPT_TEMPLATE
from utils.client.ai_clients import AIClients


class ItemNameRecognitionNode(BaseNode):
    """识别文档主题并回填 chunk 元数据。"""

    name: str = "item_name_recognition_node"

    def capture_before(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "doc_name": state.get("doc_name", ""),
            "doc_topic": state.get("doc_topic", ""),
            "chunks": len(state.get("chunks") or []),
            "enable_topic_recognition": self.config.enable_topic_recognition,
        }

    def capture_after(self, state: ImportGraphState) -> dict[str, Any]:
        chunks = state.get("chunks") or []
        return {
            "doc_name": state.get("doc_name", ""),
            "doc_topic": state.get("doc_topic", ""),
            "chunks": len(chunks),
            "chunks_with_topic": sum(1 for c in chunks if c.get("doc_topic")),
        }

    def process(self, state: ImportGraphState) -> ImportGraphState:
        chunks = state.get("chunks") or []
        if not chunks:
            raise StateFieldError(node_name=self.name, field_name="chunks", message="切片内容为空")
        doc_name = state.get("doc_name") or state.get("file_title", "")
        if not doc_name:
            raise StateFieldError(node_name=self.name, field_name="doc_name", message="文档名称为空")

        if self.config.enable_topic_recognition:
            topic = self._discern_topic(doc_name, chunks)
        else:
            topic = doc_name
            self.logger.info("未开启主题识别 LLM，使用文档名作为 doc_topic")

        state["doc_topic"] = topic
        for chunk in chunks:
            chunk["doc_topic"] = topic
            # 兼容旧查询链路中的商品名字段
            chunk["item_name"] = topic

        self._backup_chunks(state, chunks)
        self.report(state, 55, f"主题元数据回填完成：{topic}")
        return state

    def _discern_topic(self, doc_name: str, chunks: list[dict[str, Any]]) -> str:
        try:
            context = self._build_context(chunks)
            prompt = DOC_TOPIC_USER_PROMPT_TEMPLATE.format(doc_name=doc_name, context=context)
            client = AIClients.get_llm_openai()
            response = client.invoke([
                SystemMessage(content=DOC_TOPIC_SYSTEM_PROMPT),
                HumanMessage(content=prompt),
            ])
            content = response.content
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            result = json.loads(str(content).strip())["doc_topic"]
            return doc_name if not result or result == "UNKNOWN" else str(result)
        except Exception as exc:
            self.logger.warning(f"主题识别失败，使用文档名：{exc}")
            return doc_name

    @staticmethod
    def _build_context(chunks: list[dict[str, Any]]) -> str:
        pieces: list[str] = []
        total = 0
        for chunk in chunks[:3]:
            text = str(chunk.get("content") or "")
            if total + len(text) > 2500:
                text = text[:max(0, 2500 - total)]
            if text:
                pieces.append(text)
                total += len(text)
            if total >= 2500:
                break
        return "\n".join(pieces)

    def _backup_chunks(self, state: ImportGraphState, chunks: list[dict[str, Any]]) -> None:
        local_dir = state.get("file_dir", "")
        if not local_dir:
            return
        try:
            os.makedirs(local_dir, exist_ok=True)
            with open(os.path.join(local_dir, "chunks_topic.json"), "w", encoding="utf-8") as fp:
                json.dump(chunks, fp, ensure_ascii=False, indent=4)
        except Exception as exc:
            self.logger.warning(f"备份失败：{exc}")


if __name__ == "__main__":
    setup_logging()
    state = {
        "doc_name": "云南景点推荐.md",
        "chunks": [{"content": "丽江古城是大理旅游的重要景点。"}],
    }
    result = ItemNameRecognitionNode()(state)
    print(json.dumps(result, ensure_ascii=False, indent=2))
