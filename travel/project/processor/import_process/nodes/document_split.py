"""切块节点：标题切分 + 长切短合 + 旅游 RAG 元数据补充。

与旧节点相比，每个 chunk 额外携带 doc_id / chunk_index / page_no /
source_path / type，满足「引用可落位」的验收约束；同时把抽取出的图片
作为 image chunk 加入，供 BGE-M3 一起向量化。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from langchain_text_splitters import RecursiveCharacterTextSplitter

from processor.import_process.base import BaseNode, setup_logging
from processor.import_process.exceptions import ValidationError
from processor.import_process.state import ImportGraphState
from utils.markdown_util import MarkdownTableLinearizer
from utils.spot_meta import classify_section, clean_section_title, is_numbered_heading


class DocumentSplitNode(BaseNode):
    """生成带来源元数据的文本/图片切片。"""

    name: str = "document_split_node"

    def capture_before(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "md_chars": len(state.get("md_content") or ""),
            "chunks": len(state.get("chunks") or []),
            "chunk_size": state.get("chunk_size", 0),
            "chunk_overlap": state.get("chunk_overlap", 0),
            "image_count": state.get("image_count", 0),
        }

    def capture_after(self, state: ImportGraphState) -> dict[str, Any]:
        chunks = state.get("chunks") or []
        return {
            "md_chars": len(state.get("md_content") or ""),
            "chunks": len(chunks),
            "text_chunks": sum(1 for c in chunks if c.get("type") == "text"),
            "image_chunks": sum(1 for c in chunks if c.get("type") == "image"),
            "chunk_size": state.get("chunk_size", 0),
            "chunk_overlap": state.get("chunk_overlap", 0),
            "sample": [c.get("title", "")[:30] for c in chunks[:3]],
        }

    def process(self, state: ImportGraphState) -> ImportGraphState:
        md_content, file_title, max_len, min_len, overlap = self._validation_data(state)
        title_chunks = self.file_title_chunks(md_content, file_title)
        legal_chunks = self._split_and_merge(title_chunks, max_len, min_len, overlap,
                                             self.config.max_title_length)
        final_chunks = self._assemble_chunks(state, legal_chunks, md_content)
        self._backfill_data(state, final_chunks)
        self._output_log(md_content, final_chunks, max_len)
        self._backup(state, final_chunks)
        return state

    def _validation_data(self, state: ImportGraphState) -> tuple[str, str, int, int, int]:
        md_content = (state.get("md_content") or "").replace("\r\n", "\n").replace("\r", "\n")
        if not md_content.strip():
            raise ValidationError(message="文档内容为空", node_name=self.name)
        file_title = state.get("doc_name") or state.get("file_title")
        if not file_title:
            raise ValidationError(message="文档名称不存在", node_name=self.name)

        chunk_size = int(state.get("chunk_size") or 0)
        if not 200 <= chunk_size <= 2000:
            chunk_size = self.config.default_chunk_size
        overlap = int(state.get("chunk_overlap") or 0)
        if not 0 <= overlap <= chunk_size // 2:
            overlap = self.config.default_chunk_overlap
        state["chunk_size"] = chunk_size
        state["chunk_overlap"] = overlap

        min_len = min(self.config.min_content_length, chunk_size)
        return md_content, file_title, chunk_size, min_len, overlap

    def file_title_chunks(self, md_content: str, file_title: str) -> list[dict[str, Any]]:
        """按 Markdown 标题做一级切分（忽略代码围挡内的 # 行）。"""
        self.log_step("step1", "根据标题进行切分")
        lines = md_content.split("\n")
        pattern_title = re.compile(r"^\s*(#{1,6})\s*(.*)")
        title_dict_list: list[dict[str, Any]] = []
        in_code_block = False
        for index, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("~~~") or stripped.startswith("```"):
                in_code_block = not in_code_block
            match = pattern_title.search(stripped)
            if not in_code_block and match:
                title_dict_list.append({
                    "title_level": len(match.group(1)),
                    "title_content": stripped,
                    "title_index": index,
                })
            elif not in_code_block and is_numbered_heading(stripped):
                # PDF/MinerU 转出的 md 用「一、蜈支洲岛」这种纯文本小节标题，
                # 不识别就会整篇变成一个大块，把多个景点混在一起
                title_dict_list.append({
                    "title_level": 2,
                    "title_content": stripped,
                    "title_index": index,
                })

        if not title_dict_list:
            self.logger.warning("文档无标题，按整篇作为一个章节处理")
            return [{
                "title": file_title, "parent_title": file_title,
                "body": md_content, "file_title": file_title,
            }]

        result: list[dict[str, Any]] = []
        title_stack = [""] * 7
        title_stack[title_dict_list[0]["title_level"]] = title_dict_list[0]["title_content"]
        for end in range(1, len(title_dict_list)):
            previous = title_dict_list[end - 1]
            level = previous["title_level"]
            title_stack[level] = previous["title_content"]
            parent_title = file_title
            for parent_level in range(level - 1, 0, -1):
                if title_stack[parent_level]:
                    parent_title = title_stack[parent_level]
                    break
            for child_level in range(level + 1, 7):
                title_stack[child_level] = ""
            result.append({
                "title": previous["title_content"],
                "parent_title": parent_title,
                "body": "\n".join(lines[previous["title_index"]:title_dict_list[end]["title_index"]]),
                "file_title": file_title,
            })
        last = title_dict_list[-1]
        parent_title = file_title
        for parent_level in range(last["title_level"] - 1, 0, -1):
            if title_stack[parent_level]:
                parent_title = title_stack[parent_level]
                break
        result.append({
            "title": last["title_content"],
            "parent_title": parent_title,
            "body": "\n".join(lines[last["title_index"]:]),
            "file_title": file_title,
        })
        return result

    def _split_and_merge(self, title_chunks: list[dict[str, Any]], max_len: int, min_len: int,
                         overlap: int, max_title_len: int) -> list[dict[str, Any]]:
        split_chunks: list[dict[str, Any]] = []
        for chunk in title_chunks:
            split_chunks.extend(self.split_long_chunks(chunk, max_len, max_title_len, overlap))
        return self.drop_noise_chunks(split_chunks, min_len)

    def split_long_chunks(self, temp_chunk: dict[str, Any], max_len: int, max_title_len: int,
                          overlap: int) -> list[dict[str, Any]]:
        body = temp_chunk.get("body", "")
        if "<table>" in body:
            body = MarkdownTableLinearizer.process(body)
            temp_chunk["body"] = body
        title = temp_chunk.get("title", "")
        title_prefix = f"{title[:max_title_len]}\n\n"
        if len(body) + len(title_prefix) <= max_len:
            return [temp_chunk]
        splitter_size = max(1, max_len - len(title_prefix))
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=splitter_size,
            separators=["\n\n", "\n", "。", "！", "？", "，", ""],
            keep_separator=False,
            chunk_overlap=min(overlap, max(0, splitter_size // 2)),
        )
        pieces = splitter.split_text(body)
        if len(pieces) <= 1:
            return [temp_chunk]
        return [
            {
                "title": title,
                "parent_title": temp_chunk.get("parent_title", ""),
                "body": text,
                "file_title": temp_chunk.get("file_title", ""),
                "part": index + 1,
            }
            for index, text in enumerate(pieces)
        ]

    def drop_noise_chunks(self, chunks: list[dict[str, Any]], min_len: int) -> list[dict[str, Any]]:
        """不再跨小节合并：每个景点小节独立成块，只丢掉纯结构性噪声。

        旧实现（merge_short_chunks）会把不足 min_len 的小节与下一节拼在一起，
        于是「鼓浪屿」和「岛内点位」落进同一个 chunk，检索时无法只取某一个景点，
        这也是按景点收敛失效的直接原因。
        """
        result: list[dict[str, Any]] = []
        for chunk in chunks:
            body = (chunk.get("body") or "").strip()
            section_type = classify_section(chunk.get("title") or "")
            # 元数据 / 目录 / 要点只承载结构性信息，正文很短时没有检索价值
            if section_type == "overview" and len(body) < 300:
                continue
            if len(body) < 40 and not chunk.get("part"):
                continue
            result.append(chunk)
        return result or chunks

    def _assemble_chunks(self, state: ImportGraphState, legal_chunks: list[dict[str, Any]],
                         md_content: str) -> list[dict[str, Any]]:
        doc_id = state.get("doc_id", "")
        source_path = state.get("source_path", "")
        group_id = state.get("knowledge_group_id", "")
        doc_name = state.get("doc_name", "")

        final_chunks: list[dict[str, Any]] = []
        for temp_chunk in legal_chunks:
            raw_title = temp_chunk.get("title") or doc_name
            # 「## 二、岛内点位」→「岛内点位」，去掉 # 号与序号，避免噪声进入向量
            section = clean_section_title(raw_title) or doc_name
            section_type = classify_section(raw_title)
            body = temp_chunk.get("body", "")
            # 页码要基于原始 body 估算（含 <!-- page N --> 标记），之后再剥离注释
            page_no = self._estimate_page_no(md_content, body)
            body = re.sub(r"<!--.*?-->", "", body, flags=re.S).strip()
            # body 首行就是标题本身，去重后正文更干净，rerank 打分也更稳
            body_lines = body.split("\n")
            if body_lines and (body_lines[0].lstrip().startswith("#")
                               or is_numbered_heading(body_lines[0])):
                body = "\n".join(body_lines[1:]).strip()
            content = f"{section}\n\n{body.lstrip()}"
            index = len(final_chunks)
            final_chunks.append({
                "chunk_id": f"{doc_id}:{index}",
                "chunk_index": index,
                "doc_id": doc_id,
                "doc_name": doc_name,
                "knowledge_group_id": group_id,
                "source_path": source_path,
                "type": "text",
                "page_no": page_no,
                "title": section,
                "section": section,
                "section_type": section_type,
                "parent_title": clean_section_title(temp_chunk.get("parent_title", "") or ""),
                "file_title": temp_chunk.get("file_title", ""),
                "content": content,
                "text": content,
            })

        # 图片 chunk：与文本 chunk 一起向量化，命中后可跳转图片 URL
        for name, meta in (state.get("image_meta") or {}).items():
            context = meta.get("content") or {}
            text = "\n".join(filter(None, [
                meta.get("summary", ""), context.get("heading", ""),
                context.get("pre_text", ""), context.get("post_text", ""),
            ])).strip() or name
            index = len(final_chunks)
            final_chunks.append({
                "chunk_id": f"{doc_id}:{index}",
                "chunk_index": index,
                "doc_id": doc_id,
                "doc_name": doc_name,
                "knowledge_group_id": group_id,
                "source_path": meta.get("url") or meta.get("source_path") or source_path,
                "type": "image",
                "image_url": meta.get("url", ""),
                "page_no": int(meta.get("page_no", 1)),
                "title": meta.get("summary", name),
                "parent_title": state.get("file_title", ""),
                "file_title": state.get("file_title", ""),
                "content": text,
                "text": text,
            })
        return final_chunks

    @staticmethod
    def _estimate_page_no(md_content: str, body: str) -> int:
        anchor = body.strip()[:40]
        offset = md_content.find(anchor) if anchor else -1
        prefix = md_content[:offset] if offset >= 0 else ""
        return prefix.count("<!-- page") + prefix.count("--- page") + 1

    def _backfill_data(self, state: ImportGraphState, chunks: list[dict[str, Any]]) -> None:
        state["chunks"] = chunks
        self.report(state, 48, f"切块完成，共 {len(chunks)} 个 chunk")

    def _output_log(self, md_content: str, chunks: list[dict[str, Any]], max_len: int) -> None:
        self.logger.info(f"原文档行数: {md_content.count(chr(10)) + 1}")
        self.logger.info(f"最终切片数: {len(chunks)}（文本 {sum(c.get('type') == 'text' for c in chunks)}，"
                         f"图片 {sum(c.get('type') == 'image' for c in chunks)}）")
        self.logger.info(f"最大切片长度: {max_len}")
        for index, chunk in enumerate(chunks[:5]):
            self.logger.info(f"  {index + 1}. [{chunk.get('type')}] {chunk.get('title', '')[:30]}...")

    def _backup(self, state: ImportGraphState, chunks: list[dict[str, Any]]) -> None:
        local_dir = state.get("file_dir", "")
        if not local_dir:
            return
        try:
            os.makedirs(local_dir, exist_ok=True)
            output_path = os.path.join(local_dir, "chunks.json")
            with open(output_path, "w", encoding="utf-8") as fp:
                json.dump(chunks, fp, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.logger.warning(f"切块备份失败：{exc}")


if __name__ == "__main__":
    setup_logging()
    state = {
        "doc_id": "demo", "doc_name": "云南景点推荐.md", "file_dir": r"G:\temp",
        "md_content": "# 云南景点推荐\n\n丽江古城位于丽江。\n\n## 大理\n\n洱海风景优美。",
    }
    result = DocumentSplitNode()(state)
    print(json.dumps(result, ensure_ascii=False, indent=2)[:2000])
