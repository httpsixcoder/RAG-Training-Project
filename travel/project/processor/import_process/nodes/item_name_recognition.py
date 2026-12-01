"""景点识别节点（沿用旧节点名 item_name_recognition_node）。

不再按「景点攻略 / 交通指南 / 美食推荐 / 酒店信息 / 线路推荐」五个分类组织，
改为**以景点（目的地）为组织维度**：

1. 解析文档元数据行（城市/区域 + 主题）得到 city 与文档级 spots；
2. 元数据缺失时用同名 LLM 识别兜底；
3. 每个 chunk 按「所在小节 + 正文提到的景点」打 spots 标签并回填 city，
   查询侧就能先按 city 收敛、再按景点加权。

LLM 兜底默认关闭（ENABLE_TOPIC_RECOGNITION），纯规则解析即可覆盖现有语料。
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
from utils.spot_meta import (
    classify_section,
    is_spot_name,
    parse_doc_meta,
    spots_to_text,
)


class ItemNameRecognitionNode(BaseNode):
    """识别文档目的地与景点，回填 chunk 元数据。"""

    name: str = "item_name_recognition_node"

    def capture_before(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "doc_name": state.get("doc_name", ""),
            "city": state.get("city", ""),
            "spots": len(state.get("doc_spots") or []),
            "chunks": len(state.get("chunks") or []),
            "enable_topic_recognition": self.config.enable_topic_recognition,
        }

    def capture_after(self, state: ImportGraphState) -> dict[str, Any]:
        chunks = state.get("chunks") or []
        return {
            "doc_name": state.get("doc_name", ""),
            "city": state.get("city", ""),
            "spots": len(state.get("doc_spots") or []),
            "chunks": len(chunks),
            "chunks_with_spot": sum(1 for c in chunks if c.get("spots")),
        }

    def process(self, state: ImportGraphState) -> ImportGraphState:
        chunks = state.get("chunks") or []
        if not chunks:
            raise StateFieldError(node_name=self.name, field_name="chunks", message="切片内容为空")
        doc_name = state.get("doc_name") or state.get("file_title", "")
        if not doc_name:
            raise StateFieldError(node_name=self.name, field_name="doc_name", message="文档名称为空")

        meta = parse_doc_meta(state.get("md_content") or "", doc_name)
        city = meta.get("city") or ""
        doc_spots = list(meta.get("spots") or [])

        # 规则解析不出城市时才动用 LLM，避免每篇文档多一次调用
        if not city and self.config.enable_topic_recognition:
            guessed = self._discern_topic(doc_name, chunks)
            fallback = parse_doc_meta(guessed, doc_name)
            city = fallback.get("city") or ""
            if not doc_spots:
                doc_spots = list(fallback.get("spots") or [])
            self.logger.info(f"元数据缺失，LLM 兜底识别出 city={city!r} spots={doc_spots}")

        if not doc_spots and city:
            doc_spots = [city]

        state["city"] = city
        state["doc_spots"] = doc_spots
        state["doc_type"] = meta.get("doc_type") or ""
        # 保留旧字段：下游/历史数据仍按 doc_topic 展示
        state["doc_topic"] = city or doc_name

        for chunk in chunks:
            tags = self._chunk_spots(chunk, city, doc_spots)
            chunk["city"] = city
            chunk["spots"] = spots_to_text(tags)
            chunk["item_name"] = chunk["spots"]
            chunk["doc_topic"] = city or doc_name
            if not chunk.get("section"):
                chunk["section"] = chunk.get("title") or ""
                chunk["section_type"] = classify_section(chunk["section"])

        self._backup_chunks(state, chunks)
        self.report(state, 55, f"景点元数据回填完成：{city or '未识别'} / {len(doc_spots)} 个景点")
        return state

    @staticmethod
    def _chunk_spots(chunk: dict[str, Any], city: str, doc_spots: list[str]) -> list[str]:
        """chunk 级景点标签：城市 + 本节景点 + 本节正文真正提到的景点。"""
        tags: list[str] = []
        if city:
            tags.append(city)

        section = chunk.get("section") or chunk.get("title") or ""
        if section and is_spot_name(section) and classify_section(section) == "spot":
            if section not in tags:
                tags.append(section)

        text = str(chunk.get("text") or chunk.get("content") or "")
        for spot in doc_spots:
            if spot not in tags and spot in text:
                tags.append(spot)
        return tags[:10]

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
