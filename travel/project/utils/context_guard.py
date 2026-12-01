"""上下文准入与压缩规则（知识库优先策略）。

这里只放"纯规则、可解释、可单测"的判断，不依赖模型：

1. ``day_anchors`` / ``anchor_hit``：识别并匹配"第五天 / D5 / 第5日"这类日程锚点，
   解决"线路总览"压过"逐日说明"的问题。
2. ``is_fact_query``：判断是不是在问价格/时间/门票这类硬事实。
3. ``local_covers``：本地语料是否已经覆盖这个问题（决定网页能不能进上下文）。
4. ``compress_web``：把 1000 字网页软文压成"与问题最相关的几句话"，
   避免一条网页把整个上下文的数字带偏。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# ---------------- 日程锚点 ----------------
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_DAY_PATTERNS = (
    re.compile(r"[Dd]\s*(\d{1,2})"),
    re.compile(r"第\s*([一二三四五六七八九十\d]{1,2})\s*[天日]"),
    re.compile(r"(?<![\d])(\d{1,2})\s*日(?:游|行程|线路|路线)"),
)
_DAY_IN_TEXT = (
    re.compile(r"[Dd]\s*(\d{1,2})"),
    re.compile(r"第\s*([一二三四五六七八九十\d]{1,2})\s*[天日]"),
)


def _to_int(token: str) -> int | None:
    token = (token or "").strip()
    if not token:
        return None
    if token.isdigit():
        value = int(token)
        return value if 1 <= value <= 30 else None
    if token in _CN_NUM:
        return _CN_NUM[token]
    if len(token) == 2 and token[0] == "十" and token[1] in _CN_NUM:
        return 10 + _CN_NUM[token[1]]
    return None


def day_anchors(query: str) -> set[int]:
    """从问题里抽出日程锚点，如「第五天」→ {5}，「D5」→ {5}。"""
    found: set[int] = set()
    for pattern in _DAY_PATTERNS:
        for token in pattern.findall(query or ""):
            value = _to_int(token)
            if value:
                found.add(value)
    return found


def anchor_hit(text: str, anchors: Iterable[int]) -> bool:
    """文本里是否出现同样的日程锚点。"""
    wanted = {a for a in anchors or []}
    if not wanted:
        return False
    for pattern in _DAY_IN_TEXT:
        for token in pattern.findall(text or ""):
            if _to_int(token) in wanted:
                return True
    return False


# ---------------- 事实型问题 ----------------
_FACT_WORDS = (
    "多少钱", "价格", "票价", "门票", "费用", "预算", "人均", "花多少", "要花",
    "开放时间", "几点", "营业时间", "有效期", "多久", "几小时", "多少公里", "车程",
    "怎么去", "怎么走", "坐什么", "班次", "时刻", "地址", "在哪",
)


def is_fact_query(query: str) -> bool:
    text = query or ""
    return any(word in text for word in _FACT_WORDS)


# ---------------- 多子问 / 宽上下文 ----------------
# "各/分别/都有哪些/还要/另外/以及" 这类词意味着答案散在同一文档的多个小节，
# 只取一个命中块必然漏项（实测漏"电瓶车 10 到 40 元""索道预算 200 到 300 元"）。
_SPREAD_WORDS = (
    "各", "分别", "都有哪些", "有哪些", "还要", "另外", "以及", "和",
    "怎么安排", "怎么玩", "怎么走", "多少钱", "什么价",
)


def sub_question_count(query: str) -> int:
    """粗估问题里有几个子问：问号个数 + 并列关键词，至少为 1。"""
    text = query or ""
    marks = text.count("？") + text.count("?")
    spread = sum(1 for word in _SPREAD_WORDS if word in text)
    return max(1, marks, min(3, spread))


def needs_wide_context(query: str) -> bool:
    """是否需要把同一文档的兄弟小节一起放进上下文。

    满足任一条即扩：
    1. 多子问（两个及以上问号，或含并列词）；
    2. 带日程锚点（第五天/D5，答案通常在"逐日说明"里）；
    3. 非纯事实题（"怎么选/为什么"这类需要上下文）。
    """
    if day_anchors(query):
        return True
    if sub_question_count(query) >= 2:
        return True
    return not is_fact_query(query)


# ---------------- 本地覆盖判定 ----------------
def local_covers(local_docs: list[dict[str, Any]], spots: list[str],
                 query: str, gate: float,
                 cities: list[str] | None = None) -> tuple[bool, str]:
    """本地语料是否已覆盖该问题。

    判定条件（全部满足才认为覆盖）：
    1. 本地首条重排分 >= gate（语料确实是对题的）；
    2. 首条正文（或 chunk 自带的 city/spots 元数据）命中识别到的地点，
       或者问题不是事实型问题（观点型问题放宽）。
    """
    if not local_docs:
        return False, "no_local"
    top = local_docs[0]
    score = float(top.get("score") or 0.0)
    if score < gate:
        return False, "low_score"
    text = str(top.get("text") or top.get("content") or "")
    names = [s for s in (spots or []) if len(s) >= 2]
    hit_spot = any(name in text for name in names)
    # chunk 侧元数据兜底：识别结果是"厦门鼓浪屿"这类复合词时文本里不一定整体出现，
    # 但入库时 city="厦门"、spots="鼓浪屿" 已经在元数据里了。
    meta = f"{top.get('city') or ''} {top.get('spots') or ''} {top.get('section') or ''}"
    if not hit_spot and meta.strip():
        hit_spot = any(name in meta for name in names) or any(
            name and name in meta for name in (cities or [])
        )
    if not hit_spot and (top.get("city") or "") in (cities or []):
        hit_spot = True
    if hit_spot or not is_fact_query(query):
        return True, "covered" if hit_spot else "covered_non_fact"
    return False, "spot_miss"


# ---------------- 网页压缩 ----------------
_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;])\s*|\n+")
_NOISE_WORDS = ("微信", "热线", "咨询", "旅行社", "复制添加", "长按", "官方热线", "☎", "广告")


def _keywords(query: str, limit: int = 120) -> list[str]:
    """粗糙关键词：中文按 4/3/2 字滑窗，英文数字整体保留。

    必须**按长度从长到短跨句收集**：早先的实现是"逐句把 4/3/2 字都列完再下一句"，
    再截断到 32 个，结果第一个短句就吃满了配额——"百龙天梯"在第二个短句里，
    永远进不了词表，``name_hits`` 全盘失效（实测 Q6 该补的"实用提示"节被判成无关）。
    """
    text = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]+", " ", query or "")
    blocks = text.split()
    tokens: list[str] = []
    for block in blocks:
        if re.fullmatch(r"[A-Za-z0-9]+", block):
            tokens.append(block.lower())
    for size in (4, 3, 2):
        for block in blocks:
            if re.fullmatch(r"[A-Za-z0-9]+", block):
                continue
            for i in range(0, max(1, len(block) - size + 1)):
                tokens.append(block[i:i + size])
    seen: list[str] = []
    for token in tokens:
        if token and token not in seen:
            seen.append(token)
    return seen[:limit]


def relevance_hits(text: str, query: str) -> int:
    """粗粒度的词面相关度：问题关键词在文本里出现了几个。"""
    body = text or ""
    return sum(1 for word in _keywords(query) if word in body)


def name_hits(text: str, query: str) -> int:
    """只数"专有名词级"命中（3~4 字滑窗，如"百龙天梯""过桥米线"）。

    2 字滑窗太容易误命中（"云南""价格"），会把同文档里主题不同的节也判成相关；
    兄弟块扩散需要的是"这块有没有问题里点名的那个东西"，用长词更准：
    - "实用提示"节含"百龙天梯、天子山索道…" → 命中，该补；
    - "小吃与甜品"节（鲜花饼/乳扇）对"过桥米线、汽锅鸡" → 不命中，不该补。
    """
    body = text or ""
    return sum(1 for word in _keywords(query) if len(word) >= 3 and word in body)


def missing_names(query: str, selected_text: str, sibling_text: str) -> list[str]:
    """找出"问题问到、兄弟节里有、但已选上下文里没有"的专有名词。

    这是"要不要扩兄弟块"的判定依据：只有确实缺了某个实体的信息才扩，
    否则扩进来的是同文档但同主题无关的小节（实测把"收费点位一览""住宿建议"
    塞进灵隐预约题、把"走廊规划"塞进丽江交通题，白降 Context Precision）。

    用"兄弟节里出现过"做白名单，天然过滤掉 n-gram 噪声
    （"去张家界住"这种切出来的碎片不会出现在任何块里，因此不会被当成缺失）。
    """
    body = selected_text or ""
    found: list[str] = []
    for word in _content_names(query, sibling_text):
        if word in body:
            continue
        found.append(word)
    return found


# ---------------- 价格型信息缺口 ----------------
_PRICE_WORDS = (
    "多少钱", "价格", "票价", "门票", "费用", "预算", "人均", "收费", "花多少",
    "要花", "几块", "贵不贵", "另付", "另收",
)
# 以这些字开头的 n-gram 基本是"去/从/和/第/还"这类虚词片段，不是实体名
_LEAD_STOP = set("去从到在和与及或还也要是的有多少怎什哪几了吗呢就都也不很会可能把被让给对为以及第每各该本再又更最请帮想问一下")


def is_price_query(query: str) -> bool:
    """问题是否在问价格/费用。"""
    text = query or ""
    return any(word in text for word in _PRICE_WORDS)


def _content_names(query: str, pool: str, limit: int = 8) -> list[str]:
    """从问题里挑出"像实体名、且兄弟节里确实出现过"的词，长词优先。"""
    pool = pool or ""
    cands = sorted(
        {
            word for word in _keywords(query)
            if 3 <= len(word) <= 6 and word[0] not in _LEAD_STOP and word in pool
        },
        key=len,
        reverse=True,
    )
    names: list[str] = []
    for word in cands:
        if any(word in picked for picked in names):  # 已被更长的实体名覆盖
            continue
        names.append(word)
        if len(names) >= limit:
            break
    return names


def has_amount_near(text: str, name: str, window: int = 32) -> bool:
    """``name`` 出现处后面一小段里有没有"数字+元/块"。"""
    body = text or ""
    for match in re.finditer(re.escape(name), body):
        seg = body[match.end(): match.end() + window]
        seg = re.split(r"[。；;\n]", seg)[0]
        if re.search(r"\d+\s*[元块]", seg):
            return True
    return False


def price_gaps(query: str, selected_text: str, sibling_text: str, limit: int = 3) -> list[str]:
    """问价格时，已选上下文里"只提到名字、没给钱"的条目。

    这是 Q6 那类翻车的根因：上下文里有"坐环保车到百龙天梯"（名字在、钱不在），
    缺信息检测按"实体存在"判成"信息已完备"，模型只能答"不需要另外花钱"。
    改成按"名字 + 金额"成对出现才算覆盖，缺口才暴露出来。
    """
    body = selected_text or ""
    gaps: list[str] = []
    for name in _content_names(query, sibling_text, limit=limit + 4):
        if has_amount_near(body, name):
            continue
        gaps.append(name)
        if len(gaps) >= limit:
            break
    return gaps



def compress_web(text: str, query: str, limit: int = 400) -> str:
    """按与问题的词面相关度挑句子，拼回不超过 limit 字的摘要。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    keywords = _keywords(query)
    sentences = [s.strip() for s in _SENT_SPLIT.split(text) if s and s.strip()]
    scored: list[tuple[float, int, str]] = []
    for index, sent in enumerate(sentences):
        if any(word in sent for word in _NOISE_WORDS):
            continue
        hits = sum(1 for word in keywords if word in sent)
        # 带数字的句子对"多少钱/几点"这类问题价值更高
        if re.search(r"\d", sent):
            hits += 1.5
        if hits <= 0:
            continue
        scored.append((hits, -index, sent))
    if not scored:
        return text[:limit]
    scored.sort(reverse=True)
    picked: list[tuple[int, str]] = []
    used = 0
    for _, neg_index, sent in scored:
        if used + len(sent) > limit and picked:
            continue
        picked.append((-neg_index, sent))
        used += len(sent)
        if used >= limit:
            break
    picked.sort()
    return " ".join(sent for _, sent in picked)[:limit]
