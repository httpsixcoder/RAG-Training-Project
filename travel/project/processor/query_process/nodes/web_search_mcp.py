"""MCP 联网搜索节点（旅游 RAG 版）。

联网为增强项：失败/超时只记录 mcp_stats.error 并返回空结果，
由服务层写入 degraded_routes，不阻断本地知识库问答。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from agents.mcp import MCPServerStreamableHttp

from processor.query_process.base import BaseNode
from processor.query_process.candidate import normalize_web_page
from processor.query_process.state import QueryGraphState


class WebSearchMcpNode(BaseNode):
    name = "web_search_mcp"

    def __init__(self, config=None, search_fn: Any = None):
        super().__init__(config)
        self._search_fn = search_fn

    def process(self, state: QueryGraphState) -> dict[str, Any]:
        started = time.time()
        query = (state.get("rewritten_query") or state.get("original_query") or "").strip()
        stats: dict[str, Any] = {"enabled": True, "candidate_count": 0, "latency_ms": 0, "error": None}
        if not query:
            stats["error"] = "empty_query"
            return {"web_search_docs": [], "mcp_stats": stats}

        try:
            search_fn = self._search_fn or state.get("_search_fn")
            limit = max(1, int(self.config.web_search_limit))
            pages = (search_fn(query) if search_fn else asyncio.run(self._call_web_search_mcp(query)))
            candidates = [normalize_web_page(page, rank) for rank, page in enumerate(pages or [], start=1)]
            candidates = [c for c in candidates if c.get("text") or c.get("url")]
            # 联网结果只保留前 N 条，防止非权威长尾页面挤占重排配额
            candidates = candidates[:limit]
            stats["candidate_count"] = len(candidates)
            return {"web_search_docs": candidates, "mcp_stats": stats}
        except Exception as exc:
            stats["error"] = str(exc)
            self.logger.warning(f"联网搜索不可用，本次跳过: {exc}")
            return {"web_search_docs": [], "mcp_stats": stats}
        finally:
            stats["latency_ms"] = int((time.time() - started) * 1000)

    async def _call_web_search_mcp(self, rewritten_query: str) -> list[dict[str, Any]]:
        server = MCPServerStreamableHttp(
            name="search_mcp",
            params={
                "url": self.config.mcp_dashscope_base_url,
                "headers": {"Authorization": f"Bearer {self.config.mcp_dashscope_api_key}"},
                "timeout": 10,
            },
            max_retry_attempts=2,
            cache_tools_list=True,
            client_session_timeout_seconds=30,
        )
        async with server:
            tools = await server.list_tools()
            tool_name = next(
                (t.name for t in tools if "search" in t.name.lower()),
                "bailian_web_search" if tools else "",
            )
            if not tool_name:
                return []
            result = await server.call_tool(
                tool_name,
                {"query": rewritten_query, "count": max(1, int(self.config.web_search_limit))},
            )
            text = result.content[0].text if getattr(result, "content", None) else ""
            data = json.loads(text) if text else {}
            pages = data.get("pages") or []
            return pages if isinstance(pages, list) else []
