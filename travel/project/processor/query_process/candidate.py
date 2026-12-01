"""查询链路统一候选结果结构。

三路检索（向量 / HyDE / MCP）都先归一化成 Candidate，后续 RRF、Rerank、
引用组装只认这一种结构，避免旧版在 rrf.py 里硬解 ``entity`` 的耦合。

Candidate 字段与 API 文档 02_对话检索模块API.md 的 candidates / Citation 对齐：
chunk_id / doc_id / doc_name / page_no / type / text / url / image_url /
route / vector_score / rrf_score / rerank_score / score / rank。
"""

from __future__ import annotations

from typing import Any, Iterable

_TEXT_FIELDS = ("text", "content", "chunk_text", "markdown", "summary")


def _first(mapping: dict[str, Any], keys: Iterable[str], default: Any = "") -> Any:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return default


def short(text: Any, limit: int = 200) -> str:
    value = str(text or "").replace("\n", " ").strip()
    return value if len(value) <= limit else value[:limit] + "…"


def normalize_hit(hit: Any, route: str, rank: int) -> dict[str, Any]:
    """把 Milvus 返回的一条 hit 归一化为 Candidate。"""
    if not isinstance(hit, dict):
        hit = {"entity": hit} if hasattr(hit, "get") else {"entity": {}}
    entity = hit.get("entity") if isinstance(hit.get("entity"), dict) else hit
    entity = entity if isinstance(entity, dict) else {}

    content = _first(entity, _TEXT_FIELDS, "")
    chunk_id = _first(entity, ("chunk_id", "id"), hit.get("id", ""))
    source_path = _first(entity, ("source_path", "file_path", "url"), "")
    return {
        "chunk_id": str(chunk_id or ""),
        "doc_id": str(_first(entity, ("doc_id",), "") or ""),
        "doc_name": str(_first(entity, ("doc_name", "file_title", "title"), "未命名文档") or "未命名文档"),
        "page_no": _first(entity, ("page_no", "page"), None),
        "type": str(_first(entity, ("type", "chunk_type"), "text") or "text"),
        "text": str(content or ""),
        "content": str(content or ""),
        "title": str(_first(entity, ("title", "parent_title"), "") or ""),
        "source_path": str(source_path or ""),
        "url": str(_first(entity, ("url", "image_url"), "") or ""),
        "image_url": str(entity.get("image_url") or "") or None,
        "knowledge_group_id": str(entity.get("knowledge_group_id") or "") or None,
        # 以景点为组织维度的元数据，供前端展示与排障
        "city": str(entity.get("city") or ""),
        "spots": str(entity.get("spots") or ""),
        "section": str(entity.get("section") or ""),
        "section_type": str(entity.get("section_type") or ""),
        "route": route,
        "vector_score": float(hit.get("distance", hit.get("score", 0.0)) or 0.0),
        "rrf_score": 0.0,
        "rerank_score": None,
        "score": float(hit.get("distance", hit.get("score", 0.0)) or 0.0),
        "rank": rank,
    }


def normalize_web_page(page: dict[str, Any], rank: int) -> dict[str, Any]:
    """把 MCP 联网搜索的一页归一化为 Candidate。"""
    url = str(_first(page, ("url", "link"), "") or "")
    content = str(_first(page, ("content", "snippet", "text", "description"), "") or "")
    return {
        "chunk_id": None,
        "doc_id": None,
        "doc_name": str(_first(page, ("title", "name"), "联网搜索") or "联网搜索"),
        "page_no": None,
        "type": "web",
        "text": content,
        "content": content,
        "title": str(_first(page, ("title",), "") or ""),
        "source_path": "",
        "url": url,
        "image_url": None,
        "knowledge_group_id": None,
        "city": "",
        "spots": "",
        "section": "",
        "section_type": "web",
        "route": "mcp",
        "vector_score": 0.0,
        "rrf_score": 0.0,
        "rerank_score": None,
        "score": 0.0,
        "rank": rank,
    }


def dedupe(candidates: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 chunk_id（MCP 按 url）去重，保留首次出现的最高优先级结果。"""
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for item in candidates:
        key = item.get("chunk_id") or ("web:" + str(item.get("url") or "")) or ("text:" + short(item.get("text"), 60))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def rrf_merge(
    vector_candidates: list[dict[str, Any]],
    hyde_candidates: list[dict[str, Any]],
    rrf_k: int,
    weights: tuple[float, float] = (1.0, 1.0),
) -> list[dict[str, Any]]:
    """标准 RRF 融合前两路本地结果，保留完整元数据。"""
    scores: dict[str, float] = {}
    merged: dict[str, dict[str, Any]] = {}
    for candidates, weight in ((vector_candidates, weights[0]), (hyde_candidates, weights[1])):
        for rank, item in enumerate(candidates, start=1):
            key = item.get("chunk_id") or ("text:" + short(item.get("text"), 60))
            scores[key] = scores.get(key, 0.0) + weight / (max(1, rrf_k) + rank)
            if key not in merged:
                merged[key] = dict(item)
    result: list[dict[str, Any]] = []
    for key, score in scores.items():
        item = dict(merged[key])
        item["rrf_score"] = round(score, 8)
        item["score"] = score
        item["route"] = item.get("route") or "vector"
        result.append(item)
    result.sort(key=lambda x: x["rrf_score"], reverse=True)
    for rank, item in enumerate(result, start=1):
        item["rank"] = rank
    return result


def finalize_scores(candidates: list[dict[str, Any]], scores: list[float]) -> list[dict[str, Any]]:
    """把 rerank 分数写回候选并按分数重排、重排 rank。"""
    result: list[dict[str, Any]] = []
    for item, score in zip(candidates, scores):
        enriched = dict(item)
        enriched["rerank_score"] = round(float(score), 6)
        enriched["score"] = round(float(score), 6)
        result.append(enriched)
    result.sort(key=lambda x: x["score"], reverse=True)
    for rank, item in enumerate(result, start=1):
        item["rank"] = rank
    return result


def to_citation(candidate: dict[str, Any], url: str | None = None) -> dict[str, Any]:
    """生成 API 文档定义的 Citation 结构。"""
    chunk_type = str(candidate.get("type") or "text")
    route = candidate.get("route")
    if route == "mcp" or chunk_type == "web":
        chunk_type = "web"
    return {
        "chunk_id": candidate.get("chunk_id") or None,
        "doc_id": candidate.get("doc_id") or None,
        "doc_name": candidate.get("doc_name") or ("联网搜索" if chunk_type == "web" else "未命名文档"),
        "page_no": candidate.get("page_no") if candidate.get("page_no") not in ("", None) else None,
        "type": chunk_type,
        "score": round(float(candidate.get("score") or 0.0), 4),
        "rank": int(candidate.get("rank") or 1),
        "snippet": short(candidate.get("text") or candidate.get("content") or "", 200),
        "url": url or candidate.get("url") or "",
        "image_url": candidate.get("image_url") if chunk_type == "image" else None,
    }
