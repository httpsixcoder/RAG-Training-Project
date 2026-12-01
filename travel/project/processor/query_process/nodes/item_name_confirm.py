"""景点/主题识别与问题改写节点（原商品名确认节点的旅游 RAG 版）。

差异要点：
- 不再从「商品名集合」检索并要求用户确认；识别失败不再阻断问答，而是降级用原问题；
- 输出 spots（兼容旧字段 item_names）与 rewritten_query，供三路检索使用；
- 识别结果、耗时与降级原因写入节点统计，供 /retrieval/search 展示。
"""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from processor.query_process.base import BaseNode
from processor.query_process.config import QueryConfig
from processor.query_process.state import QueryGraphState
from prompt.query_prompt import SPOT_EXTRACT_SYSTEM_PROMPT, SPOT_EXTRACT_TEMPLATE
from utils.client.ai_clients import AIClients

_SPOT_PATTERN = re.compile(
    r"[\u4e00-\u9fa5A-Za-z0-9]{2,10}(?:古城|古镇|景区|公园|湖泊|湖|雪山|山|寺|博物馆|海滩|海湾|美食|夜市|古城墙)"
)
_KNOWN_CITIES = ("云南", "大理", "丽江", "昆明", "三亚", "西双版纳", "香格里拉", "桂林", "张家界", "成都", "西安")


def _parse_json(content: str) -> dict[str, Any]:
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?", "", text, flags=re.I).strip()
    text = re.sub(r"```$", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    data = json.loads(text)
    return data if isinstance(data, dict) else {}


def _heuristic_spots(question: str) -> list[str]:
    spots = list(dict.fromkeys(_SPOT_PATTERN.findall(question)))
    spots += [city for city in _KNOWN_CITIES if city in question and city not in spots]
    return spots[:8]


def _history_text(history: list[dict[str, Any]] | None) -> str:
    lines = []
    for msg in (history or [])[-6:]:
        role = "用户" if msg.get("role") == "user" else "助手"
        content = msg.get("content") or msg.get("text") or ""
        lines.append(f"{role}: {str(content)[:200]}")
    return "\n".join(lines)


class ItemNameConfirmNode(BaseNode):
    """旅游场景下的景点识别节点（保留旧类名以兼容历史导入）。"""

    name = "item_name_confirm"

    def __init__(self, config: QueryConfig | None = None, llm_client: Any = None):
        super().__init__(config)
        self._llm_client = llm_client

    def process(self, state: QueryGraphState) -> dict[str, Any]:
        question = (state.get("original_query") or "").strip()
        rewritten = question
        spots: list[str] = []
        source = "heuristic"
        error: str | None = None

        if self.config.enable_spot_recognition:
            try:
                llm = self._llm_client or state.get("_llm_client") or AIClients.get_llm_openai(response_format=True)
                messages = [
                    SystemMessage(content=SPOT_EXTRACT_SYSTEM_PROMPT),
                    HumanMessage(content=SPOT_EXTRACT_TEMPLATE.format(
                        history_text=_history_text(state.get("history")), query=question,
                    )),
                ]
                parsed = _parse_json(getattr(llm, "invoke")(messages).content)
                raw_spots = parsed.get("spots") or parsed.get("item_names") or []
                spots = [str(x).strip() for x in raw_spots if str(x).strip()][:8]
                candidate = str(parsed.get("rewritten_query") or "").strip()
                rewritten = candidate or question
                source = "llm"
            except Exception as exc:  # 识别失败不阻断主链路
                error = str(exc)
                self.logger.warning(f"景点识别失败，降级为原问题: {exc}")

        if not spots:
            spots = _heuristic_spots(question)
        if not rewritten:
            rewritten = question

        self.logger.info(f"识别结果 spots={spots} rewritten={rewritten!r} source={source}")
        return {
            "spots": spots,
            "item_names": list(spots),
            "rewritten_query": rewritten,
            "recognition_stats": {
                "source": source,
                "spot_count": len(spots),
                "error": error,
            },
        }


# 旅游场景别名
SpotRecognitionNode = ItemNameConfirmNode
