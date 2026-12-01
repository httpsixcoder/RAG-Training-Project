"""答案生成与 SSE 输出节点（旅游 RAG 版）。

- Prompt 改为旅游问答口径，不再要求商品名；
- 无命中/低置信走兜底话术，不臆造答案；
- 生成过程中按前端契约推送 meta / delta(content) 事件，
  citations / done 由服务层在图结束后推送；
- 引用结构在节点内组装好，服务层只补充 MinIO 预签名 URL。
"""

from __future__ import annotations

import re
import time
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from processor.query_process.base import BaseNode
from processor.query_process.candidate import to_citation
from processor.query_process.state import QueryGraphState
from prompt.query_prompt import ANSWER_PROMPT, CLARIFY_ANSWER_TEMPLATE, FALLBACK_ANSWERS
from utils.client.ai_clients import AIClients
from utils.context_guard import compress_web
from utils.sse_util import SSEEvent, push_sse_event
from utils.task_util import get_node_durations
from utils.text_clean import clean_chunk_text

# 网页块进 prompt 时的字符上限：搜索摘要普遍 800~1200 字，压缩后只留对题的几句
WEB_BLOCK_CHARS = 400

# ---------------- 漏项自检 ----------------
# 参考内容里"名称 + 价格"成对出现，答案却没提到这个名字，就是漏项。
# PDF 表格被压成一行一个单元格，所以既要处理"同行"也要处理"下一行是价格"。
_PRICE_ONLY = re.compile(
    r"^(?:约|大约|人均)?\s*\d{1,4}\s*(?:到|~|-|—|至)\s*\d{1,4}\s*元(?:起)?$"
    r"|^(?:约|大约)?\s*\d{1,4}\s*元(?:起)?$"
)
_INLINE_PRICE = re.compile(
    r"^(.{2,18}?)[\s:：]*(约|大约|人均)?\s*"
    r"(\d{1,4}\s*(?:到|~|-|—|至)\s*\d{1,4}\s*元(?:起)?|\d{1,4}\s*元(?:起)?)$"
)
_GENERIC_NAMES = {
    "门票", "价格", "费用", "点位", "说明", "预算", "总计", "合计", "时间", "开放时间",
    "地址", "类型", "区域", "城市", "主题", "价格带", "淡季", "旺季", "备注", "小计",
}


def _pick_name(text: str) -> str:
    name = (text or "").strip(" ·—-—|·、:：")
    if not (2 <= len(name) <= 18):
        return ""
    if re.search(r"\d", name) or "元" in name:
        return ""
    if name in _GENERIC_NAMES:
        return ""
    return name


def _priced_items(context: str) -> list[tuple[str, str]]:
    """从上下文里抽出"名称 → 价格"的配对。"""
    lines = [line.strip() for line in (context or "").splitlines() if line.strip()]
    items: list[tuple[str, str]] = []
    for index, line in enumerate(lines):
        match = _INLINE_PRICE.match(line)
        if match and not _PRICE_ONLY.match(line):
            name = _pick_name(match.group(1))
            if name:
                items.append((name, (match.group(2) or "") + match.group(3)))
            continue
        if index + 1 < len(lines) and _PRICE_ONLY.match(lines[index + 1]):
            name = _pick_name(line)
            if name:
                items.append((name, lines[index + 1]))
    return items


def missing_priced_items(context: str, answer: str, limit: int = 5) -> list[str]:
    """答案里没写到的"带价条目"。"""
    body = answer or ""
    missing: list[str] = []
    seen: set[str] = set()
    for name, price in _priced_items(context):
        if name in body or name in seen:
            continue
        seen.add(name)
        missing.append(f"{name}（{price}）")
        if len(missing) >= limit:
            break
    return missing


def _history_text(history: list[dict[str, Any]] | None, budget: int = 2000) -> str:
    lines: list[str] = []
    used = 0
    for msg in reversed(history or []):
        role = "用户" if msg.get("role") == "user" else "助手"
        content = str(msg.get("content") or msg.get("text") or "").replace("\n", " ").strip()
        if not content:
            continue
        line = f"{role}: {content[:300]}"
        if used + len(line) > budget:
            break
        lines.insert(0, line)
        used += len(line)
    return "\n".join(lines)


def _context_text(docs: list[dict[str, Any]], budget: int, query: str = "",
                  drop_web: bool = False) -> str:
    """按"本地语料优先、联网补充"的顺序拼上下文。

    重排是按相关度排的，但云端 rerank 天然给网页高分，若按分数顺序把网页放在最前，
    模型会先锚定网页数字，再和语料拼接，容易产出"08:00 到 18:30"这种混合错误。
    这里把不带（网络）标记的语料排到前面，让"文档优先"的规则在结构上成立。

    网页块额外做一次"按问题压缩"：搜索摘要普遍 800~1200 字，里面混着旅行社电话、
    FAQ、省份软文，整块塞进 prompt 会让模型从里面挑到和语料冲突的数字。
    """
    local = [d for d in docs if str(d.get("type") or "").lower() != "web"]
    web = [] if drop_web else [d for d in docs if str(d.get("type") or "").lower() == "web"]
    blocks: list[str] = []
    used = 0
    for index, doc in enumerate([*local, *web], start=1):
        # 只保留文件名 + 小节名：不再把「景点攻略/交通指南」这类分类目录带进上下文，
        # 分类前缀对回答问题没有帮助，反而会干扰模型对来源优先级的判断
        source = str(doc.get("doc_name") or "资料").rsplit("/", 1)[-1]
        section = str(doc.get("section") or "").strip()
        title = f"{source} · {section}" if section and section not in source else source
        page = doc.get("page_no")
        is_web = str(doc.get("type") or "").lower() == "web"
        tag = "（网络）" if is_web else ""
        header = f"[{index}] {title}{tag}" + (f"（第{page}页）" if page else "")
        text = clean_chunk_text(str(doc.get("text") or doc.get("content") or "").strip())
        if is_web:
            text = compress_web(text, query, limit=WEB_BLOCK_CHARS)
        block = f"{header}\n{text}"
        if used + len(block) > budget:
            break
        blocks.append(block)
        used += len(block)
    return "\n\n".join(blocks)


# 有些模型仍会自作主张补"依据来源：[1][2]"这类尾注，这里兜底剥掉
_SOURCE_NOTE = re.compile(
    r"\n[ \t>]*[（(]?(?:依据来源|参考来源|参考资料|参考内容|信息来源|来源)[）)]?[ \t]*[:：][^\n]{0,80}$"
)


def _strip_source_note(answer: str) -> str:
    text = (answer or "").rstrip()
    for _ in range(3):
        stripped = _SOURCE_NOTE.sub("", text).rstrip()
        if stripped == text:
            break
        text = stripped
    return text


def _usage_of(response: Any, prompt: str, answer: str) -> dict[str, int]:
    metadata = {}
    for attr in ("usage_metadata", "response_metadata"):
        value = getattr(response, attr, None)
        if isinstance(value, dict):
            metadata.update(value)
    prompt_tokens = int(metadata.get("input_tokens") or metadata.get("prompt_tokens") or len(prompt) / 2)
    completion_tokens = int(metadata.get("output_tokens") or metadata.get("completion_tokens") or len(answer) / 2)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


class AnswerOutputNode(BaseNode):
    name = "answer_output"

    def __init__(self, config=None, llm_client: Any = None):
        super().__init__(config)
        self._llm_client = llm_client

    def _with_token_limit(self, llm: Any) -> Any:
        """给答案生成加长度上限：答案越长，多余断言越多，正确性反而被拉低。"""
        try:
            limit = int(getattr(self.config, "answer_max_tokens", 0) or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit <= 0 or not hasattr(llm, "bind"):
            return llm
        try:
            return llm.bind(max_tokens=limit)
        except Exception:
            return llm

    def _retrieval_info(self, state: QueryGraphState) -> dict[str, Any]:
        stats = state.get("route_stats") or {}
        enabled, degraded = [], []
        for name, label in (("vector_stats", "vector"), ("hyde_stats", "hyde"), ("mcp_stats", "mcp")):
            item = stats.get(name) or {}
            if item.get("enabled"):
                enabled.append(label)
            if item.get("error"):
                degraded.append(label)
        durations = get_node_durations(state.get("task_id") or "") or {}
        route_times = [
            {"route": label, "ms": int(durations.get(node, 0))}
            for node, label in (
                ("search_embedding", "vector"),
                ("search_embedding_hyde", "hyde"),
                ("web_search_mcp", "mcp"),
                ("rrf", "rrf"),
                ("rerank", "rerank"),
            )
            if durations.get(node) is not None
        ]
        return {
            "routes": enabled,
            "degraded_routes": degraded,
            "route_times": route_times,
            "candidate_count": int(state.get("candidate_count") or 0),
            "reranked_count": int(state.get("reranked_count") or len(state.get("reranked_docs") or [])),
        }

    def process(self, state: QueryGraphState) -> dict[str, Any]:
        started = time.time()
        need_clarify = bool(state.get("need_clarify"))
        docs = [] if need_clarify else (state.get("reranked_docs") or [])
        citations = [to_citation(doc) for doc in docs]
        retrieval = self._retrieval_info(state)
        # 三路统计由各检索节点返回，这里聚合到 state
        merged_stats = dict(state.get("route_stats") or {})
        for key in ("recognition_stats", "vector_stats", "hyde_stats", "mcp_stats", "rrf_stats", "rerank_stats"):
            if state.get(key):
                merged_stats[key] = state[key]

        fallback, reason = False, None
        backend = str((state.get("rerank_stats") or {}).get("backend")
                      or getattr(self.config, "rerank_backend", "api")).lower()
        # 云端重排分数分布偏低，用单独阈值，否则有召回也会被判低置信
        score_threshold = float(
            self.config.min_rerank_score_api if backend == "api" else self.config.min_rerank_score
        )
        if need_clarify:
            # 认不出景点/城市：不检索、不生成，只回澄清话术
            fallback, reason = True, "need_clarify"
        elif not docs:
            fallback, reason = True, "retrieval_error" if retrieval["degraded_routes"] and len(retrieval["degraded_routes"]) >= 3 else "no_hit"
        elif float(docs[0].get("score") or 0.0) < score_threshold:
            fallback, reason = True, "low_confidence"

        if state.get("is_stream") and state.get("task_id"):
            push_sse_event(state["task_id"], "meta", {
                "session_id": state.get("session_id", ""),
                "user_message_id": state.get("user_message_id", ""),
                "assistant_message_id": state.get("assistant_message_id", ""),
                "retrieval": retrieval,
            })

        if need_clarify:
            answer = CLARIFY_ANSWER_TEMPLATE.format(
                question=state.get("original_query") or state.get("rewritten_query") or ""
            )
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            prompt = ""
            # 流式模式下前端靠 delta 渲染正文，这里补一条即可（不走 LLM 流式）
            if state.get("is_stream") and state.get("task_id"):
                push_sse_event(state["task_id"], SSEEvent.DELTA, {"content": answer})
            self.logger.info(
                f"提问信息不足，返回澄清话术: reason={state.get('clarify_reason')} "
                f"query={state.get('original_query')!r}"
            )
        elif fallback:
            answer = FALLBACK_ANSWERS.get(reason or "no_hit", FALLBACK_ANSWERS["no_hit"])
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            prompt = ""
            self.logger.info(f"触发兜底: {reason}")
        else:
            spots = state.get("spots") or state.get("item_names") or []
            context_text = _context_text(
                docs, self.config.max_context_chars,
                state.get("rewritten_query") or state.get("original_query") or "",
                # 重排节点已判定"本地已覆盖"时，这里再兜一次：prompt 里干脆不给网页，
                # 让"知识库优先"成为结构约束而不是提示词里的软规则。
                drop_web=bool((state.get("rerank_stats") or {}).get("local_covered")),
            )
            prompt = ANSWER_PROMPT.format(
                context=context_text,
                history=_history_text(state.get("history")),
                spots="、".join(spots) if spots else "未指定",
                question=state.get("rewritten_query") or state.get("original_query") or "",
            )
            try:
                llm = self._llm_client or state.get("_llm_client") or AIClients.get_llm_openai(response_format=False)
                llm = self._with_token_limit(llm)
                messages = [SystemMessage(content="你是旅游知识库问答助手。"), HumanMessage(content=prompt)]
                if state.get("is_stream") and state.get("task_id"):
                    pieces: list[str] = []
                    for chunk in llm.stream(messages):
                        delta = getattr(chunk, "content", "") or ""
                        if delta:
                            pieces.append(delta)
                            push_sse_event(state["task_id"], SSEEvent.DELTA, {"content": delta})
                    answer = "".join(pieces).strip()
                    usage = _usage_of(chunk if 'chunk' in locals() else None, prompt, answer)
                else:
                    response = llm.invoke(messages)
                    answer = str(getattr(response, "content", response) or "").strip()
                    usage = _usage_of(response, prompt, answer)
                    # 漏项自检：参考内容里带价格的条目，答案没写到的补一次。
                    # 模型（尤其小模型）常把"清单里最后一行"漏掉（实测 Q2 停在"郭庄"，
                    # 漏了"印象西湖演出 320 元起"），补全比调 prompt 稳。
                    missing = missing_priced_items(context_text, answer)
                    if missing and len(answer) >= 20:
                        try:
                            repair = (
                                "你的上一条答案漏掉了参考内容里的这些条目：\n"
                                + "\n".join(f"- {item}" for item in missing)
                                + "\n请只依据参考内容补全它们，输出**完整答案**："
                                  "原有内容保持不变，不要新增参考内容里没有的信息，"
                                  "不要输出解释或说明。"
                            )
                            fixed = llm.invoke([*messages,
                                                AIMessage(content=answer),
                                                HumanMessage(content=repair)])
                            fixed_text = str(getattr(fixed, "content", fixed) or "").strip()
                            if fixed_text and len(fixed_text) >= len(answer) * 0.6:
                                answer = _strip_source_note(fixed_text)
                                usage = _usage_of(fixed, prompt, answer)
                                self.logger.info(f"答案补全漏项 {len(missing)} 条: {missing}")
                        except Exception as exc:  # 补全失败不影响主答案
                            self.logger.warning(f"答案补全失败，保留原答案: {exc}")
                if not answer:
                    raise ValueError("LLM 返回空回答")
                answer = _strip_source_note(answer)
            except Exception as exc:
                self.logger.error(f"答案生成失败: {exc}")
                answer = FALLBACK_ANSWERS["retrieval_error"]
                fallback, reason = True, "retrieval_error"
                usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        latency_ms = int((time.time() - started) * 1000)
        return {
            "prompt": prompt,
            "answer": answer,
            "citations": citations,
            "fallback": fallback,
            "fallback_reason": reason,
            "usage": usage,
            "latency_ms": latency_ms,
            "candidate_count": int(state.get("candidate_count") or 0) or sum(
                int((state.get(key) or {}).get("candidate_count") or 0)
                for key in ("vector_stats", "hyde_stats", "mcp_stats")
            ),
            "reranked_count": len(docs),
            "route_stats": merged_stats,
        }
