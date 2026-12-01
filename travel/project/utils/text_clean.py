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

    cleaned = "\n".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    if len(cleaned) < _MIN_KEEP_CHARS or len(cleaned) < len(raw) * _MIN_KEEP_RATIO:
        return raw.strip()
    return cleaned
