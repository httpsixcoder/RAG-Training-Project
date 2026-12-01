"""旅游 RAG 查询链路 Prompt 模板。

保留旧变量名别名，便于历史调用方平滑迁移。
"""

SPOT_EXTRACT_SYSTEM_PROMPT = "你是一个专业的旅游问答助手，擅长从问题中识别景点/城市/主题并改写问题。"


SPOT_EXTRACT_TEMPLATE = """
历史会话：
{history_text}

当前用户问题：{query}

请完成两件事：
1. 识别问题涉及的旅游实体（景点、城市、地区、主题，如“大理古城”“丽江”“云南美食”），去重后放入 spots；无法确定时返回空数组。
2. 结合历史会话做指代消解，把当前问题改写为不依赖上下文的独立完整问题 rewritten_query。

只返回 JSON，不要解释、不要代码围栏：
{{
    "spots": ["大理古城"],
    "rewritten_query": "大理古城有哪些必去景点？"
}}"""


HYDE_SYSTEM_PROMPT = "你是旅游知识库文档撰写助手，擅长写结构清晰的旅游攻略片段。"


HYDE_USER_PROMPT_TEMPLATE = """
请根据用户问题写一段可能出现在旅游攻略中的假设性回答，用于提高检索召回。

相关地点/主题：{spots}
用户问题：{rewritten_query}

要求：
1. 内容紧扣问题，包含可能的景点名、交通、门票、美食等具体信息；
2. 使用攻略文档常用表达，150~250 字；
3. 不确定的信息用通用描述，不要编造具体价格或日期。
"""


ANSWER_PROMPT = """你是旅游知识库的问答助手。请根据【参考内容】回答用户问题，并在回答中给出依据。

要求：
1. 严格基于参考内容作答，不要编造事实；参考内容不足时明确说明“资料中未找到”。
2. 多轮对话时结合【历史对话】理解指代；历史只用于理解，事实以参考内容为准。
3. 回答用简洁中文，适度分点；涉及景点/路线时按可执行的顺序组织。
4. 不要在答案里输出任何图片链接、URL 或【图片】区块——图片由系统依据引用自动展示；
   参考内容中的图片地址仅用于你理解上下文，不要抄写。
5. 不要输出与问题无关的客套话。

【参考内容】
{context}

【历史对话】
{history}

【识别到的地点/主题】
{spots}

【用户问题】
{question}

请回答："""


FALLBACK_ANSWERS: dict[str, str] = {
    "no_hit": "抱歉，知识库中没有找到与这个问题相关的资料，请换个说法或补充具体地点后再试。",
    "low_confidence": "抱歉，现有资料与该问题的匹配度较低，我暂时无法给出可靠回答，请补充更具体的景点或主题。",
    "retrieval_error": "抱歉，检索服务暂时不可用，请稍后重试。",
}

# 旧版别名（商品说明书场景）
ITEM_NAME_EXTRACT_SYSTEM_PROMPT = SPOT_EXTRACT_SYSTEM_PROMPT
ITEM_NAME_EXTRACT_TEMPLATE = SPOT_EXTRACT_TEMPLATE
ITEM_NAME_USER_PROMPT_TEMPLATE = SPOT_EXTRACT_TEMPLATE
