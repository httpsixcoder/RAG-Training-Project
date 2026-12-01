"""语料 chunk 的模板噪声清洗。

PDF 解析出来的每个 chunk 都会重复带一段页眉：文件名、数据集标题、
免责声明、"第 N 页"、TRAVEL RAG TEST DATASET、区域/类型/核对时间等。
这段模板通常占 150~250 字，且每块完全相同，会导致：

1. rerank 打分被稀释（实测同一段答案，带页眉 0.50，去掉后显著上升）；
2. 同一文档的所有 chunk 开头雷同，向量检索分不开"目录页"和"正文页"。

清洗只作用在"送进重排 / 送进 prompt"的文本上，不修改 Milvus 里已入库的
chunk，因此不需要重新导入语料。
"""

from __future__ import annotations

import re

# 逐行匹配的模板行（整行命中才删除，避免误伤正文）
_BOILERPLATE_LINE = [
    re.compile(r"^[^\n]{0,80}\.(?:pdf|PDF)$"),                                  # 文件名行
    re.compile(r"^旅游\s*RAG\s*测试数据集$"),
    re.compile(r"^内容整理自公开旅游资讯[，,]\s*价格与开放时间以景区当日公示为准$"),
    re.compile(r"^第\s*\d+\s*页$"),
    re.compile(r"^TRAVEL[\s\u00a0]*RAG[\s\u00a0]*TEST[\s\u00a0]*DATASET[\s\u00a0]*/.*$"),
    re.compile(r"^(?:区域|类型|城市|主题|内容类型|核对时间|所属模块)[：:].*$"),
    re.compile(r"^本文档用于验证.*$"),
    re.compile(r"^内容为公开旅游资讯的整理.*$"),
    re.compile(r"^-?\s*(?:内容类型|城市|主题|核对时间)[：:].*$"),
]

# 行内出现的页眉片段（紧跟正文同一行时用）
_INLINE_NOISE = [
    re.compile(r"TRAVEL[\s\u00a0]*RAG[\s\u00a0]*TEST[\s\u00a0]*DATASET[\s\u00a0]*/[\s\u00a0]*\S+"),
    re.compile(r"内容整理自公开旅游资讯[，,]\s*价格与开放时间以景区当日公示为准"),
]

_MIN_KEEP_RATIO = 0.35   # 清洗后保留不足原文 35% 视为异常，退回原文
_MIN_KEEP_CHARS = 80


def _strip_page_titles(lines: list[str]) -> list[str]:
    """删掉"分页处重复的文档标题"。

    表格跨页时 chunk 会长这样：
        点位 / 价格 / 说明 / 雷峰塔 / 40到55元 … 郭庄 / 10元
        西湖环湖与灵隐飞来峰免票预约        ← 每页印一次的文档标题
        点位 / 价格 / 说明 / 印象西湖演出 / 320元起
    那行标题会让模型以为"这是新的一节/新的一张表"，于是只答前几条就收尾
    （实测 Q2 漏掉"印象西湖演出 320 元起"）。列名重复出现就是分页信号，
    紧挨在它前面、长度不长又没数字的那一行，按分页标题删掉。
    """
    def short(line: str) -> bool:
        return 0 < len(line) <= 6

    # 先把"连续短行"聚成块：跨页表格会在两页各印一份列名（点位/价格/说明）
    blocks: list[tuple[int, int, tuple[str, ...]]] = []
    index = 0
    while index < len(lines):
        if not short(lines[index]):
            index += 1
            continue
        end = index
        while end < len(lines) and short(lines[end]):
            end += 1
        if end - index >= 2:
            blocks.append((index, end, tuple(lines[index:end])))
        index = end

    seen: list[tuple[str, ...]] = []
    drop: set[int] = set()
    for start, end, block in blocks:
        # 和之前某块的"开头几行"对上，就认定是跨页重复的列名（各页列名可能少一行，
        # 也可能紧跟着"郭庄"这种短数据行，所以按前缀最长匹配，不要求整块相同）
        prefix = 0
        for lead in sorted(seen, key=len, reverse=True):
            if len(lead) >= 2 and block[:len(lead)] == lead:
                prefix = len(lead)
                break
        if prefix == 0:
            # 记下 2 行 / 3 行的开头：跨页时列名可能少印一行，数据行也可能很短的
            # （"郭庄"只有 2 个字，会和列名粘成一块），按前缀匹配才稳
            seen.extend(p for p in (block[:3], block[:2]) if len(p) >= 2)
            continue
        # 往前找紧邻的非空行，判定为分页标题
        prev = start - 1
        while prev >= 0 and not lines[prev].strip():
            prev -= 1
        if prev < 0:
            continue
        line = lines[prev]
        if 6 < len(line) <= 26 and not re.search(r"\d", line):
            # 分页标题和重复的列名块都删掉：留着它们模型会当成"另起一张表"，
            # 于是只答断页前的那几条（实测 Q2 停在"郭庄"，漏掉"印象西湖演出 320 元起"）
            drop.add(prev)
            drop.update(range(start, start + prefix))
    return [line for index, line in enumerate(lines) if index not in drop]


def clean_chunk_text(text: str) -> str:
    """去掉 chunk 开头的重复页眉/元数据块，保留正文。"""
    raw = str(text or "")
    if not raw.strip():
        return raw

    out: list[str] = []
    prev_kept = ""
    for line in raw.splitlines():
        line = line.replace("\u00a0", " ").rstrip()
        stripped = line.strip()
        if stripped and any(p.match(stripped) for p in _BOILERPLATE_LINE):
            continue
        for pattern in _INLINE_NOISE:
            stripped = pattern.sub("", stripped).strip()
        # 连续重复行（页眉块在拼接处会重复一次）
        if stripped and stripped == prev_kept:
            continue
        if stripped:
            prev_kept = stripped
        out.append(stripped)

    out = _strip_page_titles(out)
    cleaned = "\n".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    if len(cleaned) < _MIN_KEEP_CHARS or len(cleaned) < len(raw) * _MIN_KEEP_RATIO:
        return raw.strip()
    return cleaned
