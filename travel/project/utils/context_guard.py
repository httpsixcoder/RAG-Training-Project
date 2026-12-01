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


def _keywords(query: str, limit: int = 8) -> list[str]:
    """粗糙关键词：中文按 2~4 字滑窗，英文数字整体保留。"""
    text = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]+", " ", query or "")
    tokens: list[str] = []
    for block in text.split():
        if re.fullmatch(r"[A-Za-z0-9]+", block):
            tokens.append(block.lower())
            continue
        for size in (4, 3, 2):
            for i in range(0, max(1, len(block) - size + 1)):
                tokens.append(block[i:i + size])
    seen: list[str] = []
    for token in tokens:
        if token and token not in seen:
            seen.append(token)
    return seen[:limit * 4]


def relevance_hits(text: str, query: str) -> int:
    """粗粒度的词面相关度：问题关键词在文本里出现了几个。"""
    body = text or ""
    return sum(1 for word in _keywords(query) if word in body)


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
