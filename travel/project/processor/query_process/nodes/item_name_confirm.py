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
from utils.spot_meta import cities_of

_SPOT_SUFFIXES = (
    "古城", "古镇", "景区", "公园", "湖泊", "湖", "雪山", "山", "寺", "庙", "塔", "宫", "博物馆",
    "海滩", "海湾", "湾", "岛", "洞", "泉", "温泉", "瀑布", "湿地", "草原", "沙漠", "码头", "索道",
    "广场", "夜市", "美食", "街", "路", "村", "镇", "峡", "寨", "园", "谷", "峰", "岭",
)
_SPOT_PATTERN = re.compile(
    r"[\u4e00-\u9fa5A-Za-z0-9]{2,10}(?:" + "|".join(_SPOT_SUFFIXES) + r")"
)
_KNOWN_CITIES = (
    "云南", "大理", "丽江", "昆明", "三亚", "西双版纳", "香格里拉", "桂林", "张家界", "成都",
    "西安", "北京", "上海", "广州", "深圳", "杭州", "苏州", "南京", "武汉", "长沙", "厦门",
    "青岛", "重庆", "天津", "哈尔滨", "沈阳", "大连", "济南", "郑州", "洛阳", "开封", "合肥",
    "福州", "南昌", "南宁", "海口", "北海", "贵阳", "拉萨", "兰州", "西宁", "银川", "乌鲁木齐",
    "呼和浩特", "太原", "石家庄", "长春", "敦煌", "喀什", "腾冲", "婺源", "黄山", "武夷山",
)
# 纯招呼 / 语气词：这类输入认不出景点，直接走澄清，不消耗 LLM
_GREETINGS = {
    "你好", "您好", "hi", "hello", "嗨", "哈喽", "在吗", "在么", "在不在",
    "早上好", "中午好", "下午好", "晚上好", "谢谢", "多谢", "好的", "好", "嗯", "哦", "啊",
    "哈哈", "嘿嘿", "再见", "拜拜", "你是谁", "你叫什么", "你能做什么", "你会什么",
    "怎么用", "帮助", "随便", "随便聊聊", "聊聊", "测试",
}
_GREETING_PREFIXES = ("你好", "您好", "hi", "hello", "嗨", "哈喽", "早上好", "晚上好", "谢谢", "多谢", "再见", "拜拜")
_PUNCT_RE = re.compile(r"[\s,，.。!！?？、;；:：\-—_~～\"'“”‘’()（）\[\]【】<>《》/\\|]+")


def _normalize(text: str) -> str:
    return _PUNCT_RE.sub("", (text or "")).lower()


def _is_smalltalk(text: str) -> bool:
    """判断是否为纯招呼/语气输入（不含任何地点信息）。"""
    norm = _normalize(text)
    if not norm or norm in _GREETINGS or len(norm) <= 2:
        return True
    return len(norm) <= 6 and any(norm.startswith(prefix) for prefix in _GREETING_PREFIXES)


# 追问标志词：这类短问题允许从上一轮继承地点（"那门票多少钱""有什么好玩的"）
_FOLLOWUP_CUES = (
    "那", "这", "它", "门票", "多少钱", "怎么去", "怎么走", "住哪", "住哪里", "吃什么", "好吃的",
    "好玩", "推荐", "路线", "几天", "适合", "值得", "开放时间", "几点", "远吗", "贵吗", "要多久",
    "附近", "还有", "怎么玩", "什么时候",
)


def _is_followup(question: str) -> bool:
    norm = _normalize(question)
    if not norm or len(norm) > 24:
        return False
    return any(cue in norm for cue in _FOLLOWUP_CUES)


def _recent_spots(history: list[dict[str, Any]] | None, limit: int = 4) -> list[str]:
    """从最近几轮历史里找最近一次提到的地点，用于解析"那…"这类追问。"""
    for msg in reversed((history or [])[-limit:]):
        found = [
            spot for spot in _heuristic_spots(str(msg.get("content") or msg.get("text") or ""))
            # 正则偶尔会把整句尾巴切成地点（如"是三亚最适合下海的海湾"），过长的一律丢弃
            if 2 <= len(spot) <= 8
        ]
        if found:
            return found
    return []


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


def _ground_text(question: str, history: list[dict[str, Any]] | None) -> str:
    """用于校验识别结果是否真的在原文里出现过：当前问题 + 最近历史。"""
    parts = [question]
    for msg in (history or [])[-6:]:
        parts.append(str(msg.get("content") or msg.get("text") or ""))
    return _normalize(" ".join(parts))


def _is_grounded(spot: str, text: str) -> bool:
    """LLM 容易照搬示例/臆造地点，这里要求 spot 在原文中出现过。

    允许两种放宽：spot 含已知城市名（如“大理古城” vs 文中“大理”）、
    spot 去掉通用后缀后核心词出现（如“洱海湿地” vs 文中“洱海”）。
    """
    name = _normalize(spot)
    if not name or not text:
        return False
    if name in text:
        return True
    if any(city in name and city in text for city in _KNOWN_CITIES):
        return True
    for suffix in _SPOT_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix) + 1:
            core = name[: -len(suffix)]
            if core in text:
                return True
    return False


def _is_grounded_rewrite(rewritten: str, text: str) -> bool:
    """改写句里新冒出来的地点词必须能在原文找到，否则视为模型自行补全。"""
    found = _heuristic_spots(rewritten)
    return all(_is_grounded(spot, text) for spot in found)


class ItemNameConfirmNode(BaseNode):
    """旅游场景下的景点识别节点（保留旧类名以兼容历史导入）。"""

    name = "item_name_confirm"

    def __init__(self, config: QueryConfig | None = None, llm_client: Any = None):
        super().__init__(config)
        self._llm_client = llm_client

    def _clarify(self, reason: str, question: str, spots: list[str],
                 source: str, error: str | None) -> dict[str, Any]:
        """认不出景点：标记短路，交给答案节点回澄清话术。"""
        self.logger.info(f"提问信息不足，跳过三路检索: reason={reason} question={question!r}")
        return {
            "spots": spots,
            "item_names": list(spots),
            "filter_cities": [],
            "rewritten_query": question,
            "need_clarify": True,
            "clarify_reason": reason,
            "short_circuit": True,
            "recognition_stats": {
                "source": source,
                "spot_count": len(spots),
                "filter_cities": [],
                "need_clarify": True,
                "clarify_reason": reason,
                "error": error,
            },
        }

    def process(self, state: QueryGraphState) -> dict[str, Any]:
        question = (state.get("original_query") or "").strip()
        rewritten = question
        spots: list[str] = []
        source = "heuristic"
        error: str | None = None
        guard = bool(getattr(self.config, "enable_clarify_guard", True))

        # 招呼语/纯语气输入：本地即可判定，省掉一次 LLM 调用
        if guard and _is_smalltalk(question) and not _heuristic_spots(question):
            return self._clarify("small_talk", question, [], "rule", None)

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
                # 关键校验：模型常把提示词里的示例地点直接抄回来，必须回溯原文
                ground = _ground_text(question, state.get("history"))
                ungrounded = [s for s in spots if not _is_grounded(s, ground)]
                if ungrounded:
                    self.logger.warning(f"丢弃问题/历史中未出现的地点: {ungrounded}")
                    spots = [s for s in spots if s not in ungrounded]
                if not spots and candidate and candidate != question:
                    # 改写句凭空补了地点，同样视为不可信，退回原问题
                    if not _is_grounded_rewrite(candidate, ground):
                        self.logger.warning(f"改写结果缺乏原文支撑，退回原问题: {candidate!r}")
                        rewritten = question
            except Exception as exc:  # 识别失败不阻断主链路
                error = str(exc)
                self.logger.warning(f"景点识别失败，降级为原问题: {exc}")

        if not spots:
            spots = _heuristic_spots(question)
        if not spots and rewritten and rewritten != question:
            # LLM 做了指代消解但没给 spots 时，从改写后的问题里再捞一次
            spots = _heuristic_spots(rewritten)
        if not rewritten:
            rewritten = question

        # 追问补全：问题本身没地点，但带"那/门票/怎么去"等指代，且上文有明确地点
        if guard and not spots and _is_followup(question):
            inherited = _recent_spots(state.get("history"))
            if inherited:
                spots = inherited[:3]
                source = f"{source}+history"
                if spots[0] not in _normalize(rewritten):
                    rewritten = f"{spots[0]} {question}"
                self.logger.info(f"按上文补全追问地点: spots={spots} rewritten={rewritten!r}")

        # 判定：连历史上下文一起看，仍然找不到景点/城市 → 不作答，提示重新提问
        if guard and not spots:
            reason = "no_spot" if _normalize(question) else "empty_query"
            return self._clarify(reason, rewritten or question, spots, source, error)

        self.logger.info(f"识别结果 spots={spots} rewritten={rewritten!r} source={source}")
        # 把景区级地名折叠成文档级 city（鼓浪屿→厦门、丽江→云南），供检索收敛
        filter_cities = cities_of(spots)
        return {
            "spots": spots,
            "item_names": list(spots),
            "filter_cities": filter_cities,
            "rewritten_query": rewritten,
            "need_clarify": False,
            "clarify_reason": None,
            "recognition_stats": {
                "source": source,
                "spot_count": len(spots),
                "filter_cities": filter_cities,
                "need_clarify": False,
                "error": error,
            },
        }


# 旅游场景别名
SpotRecognitionNode = ItemNameConfirmNode
