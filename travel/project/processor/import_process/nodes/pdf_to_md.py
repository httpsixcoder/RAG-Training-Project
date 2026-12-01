"""解析节点：PDF 走 MinerU 转 Markdown；图片直接构造图片型 Markdown。"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from processor.import_process.base import BaseNode, setup_logging
from processor.import_process.exceptions import (
    FileProcessingError,
    PdfConversionError,
    ValidationError,
)
from processor.import_process.state import ImportGraphState, create_default_state


class PdfToMdNode(BaseNode):
    """MinerU 解析 / 图片输入归一化，产出统一的 md_content。"""

    name: str = "pdf_to_md_node"

    def capture_before(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "pdf_path": state.get("pdf_path", ""),
            "is_pdf_read_enabled": state.get("is_pdf_read_enabled", False),
            "is_image_input": state.get("is_image_input", False),
            "md_path": state.get("md_path", ""),
            "md_chars": len(state.get("md_content") or ""),
            "page_count": state.get("page_count", 0),
        }

    def capture_after(self, state: ImportGraphState) -> dict[str, Any]:
        return {
            "pdf_path": state.get("pdf_path", ""),
            "is_pdf_read_enabled": state.get("is_pdf_read_enabled", False),
            "is_image_input": state.get("is_image_input", False),
            "md_path": state.get("md_path", ""),
            "md_chars": len(state.get("md_content") or ""),
            "page_count": state.get("page_count", 0),
            "parse_engine": state.get("pdf_parse_engine", ""),
            "image_meta": list((state.get("image_meta") or {}).keys()),
        }

    def process(self, state: ImportGraphState) -> ImportGraphState:
        if state.get("is_pdf_read_enabled"):
            pdf_path_obj, file_dir_obj = self._validate_state_inputs_path(
                state.get("pdf_path"), state.get("file_dir")
            )
            # 快速通道：文本型 PDF 直接读文本层，避免 MinerU 在小显存卡上 CUDA OOM
            fast_md = None
            if self.config.pdf_fast_text_extract:
                self.report(state, 5, "读取 PDF 文本层")
                fast_md = self._extract_pdf_text(pdf_path_obj, file_dir_obj)
            if fast_md:
                state["md_path"] = fast_md
                state["md_content"] = Path(fast_md).read_text(encoding="utf-8", errors="replace")
                state["page_count"] = self._count_pages(state["md_content"])
                state["pdf_parse_engine"] = "pypdf"
                self.report(state, 25, "PDF 文本层提取完成")
                return state

            self.report(state, 5, "调用 MinerU 解析 PDF")
            code = self._execute_mineru(pdf_path_obj, file_dir_obj)
            if code != 0:
                raise PdfConversionError(
                    message=(
                        f"MinerU 执行失败，状态码：{code}"
                        "（本地显存不足时可在 .env 设 MINERU_DEVICE_MODE=cpu，"
                        "或上传带文本层的 PDF 走快速解析）"
                    ),
                    node_name=self.name,
                )
            md_path = self._get_md_paths(pdf_path_obj, file_dir_obj)
            state["md_path"] = md_path
            state["md_content"] = Path(md_path).read_text(encoding="utf-8", errors="replace")
            state["page_count"] = self._count_pages(state["md_content"])
            state["pdf_parse_engine"] = "mineru"
            self.report(state, 25, "MinerU 解析完成")
        elif state.get("is_image_input"):
            md_path, image_meta = self._normalize_image_input(state)
            state["md_path"] = md_path
            state["md_content"] = Path(md_path).read_text(encoding="utf-8", errors="replace")
            state["image_meta"] = image_meta
            state["page_count"] = 1
            state["image_count"] = len(image_meta)
            self.report(state, 25, "图片输入已归一化为 Markdown")
        else:
            md_path = state.get("md_path")
            if not md_path or not Path(md_path).exists():
                raise ValidationError(message=f"Markdown 文件不存在：{md_path}", node_name=self.name)
            state["md_content"] = Path(md_path).read_text(encoding="utf-8", errors="replace")
            state["page_count"] = self._count_pages(state["md_content"])
            self.report(state, 25, "Markdown 读取完成")

        return state

    def _validate_state_inputs_path(
        self, import_pdf_path: str | None, export_dir: str | None
    ) -> tuple[Path, Path]:
        if not import_pdf_path:
            raise ValidationError(message="上传的 PDF 路径为空", node_name=self.name)
        pdf_path_obj = Path(import_pdf_path)
        if not pdf_path_obj.exists():
            raise FileProcessingError(message=f"PDF 文件不存在：{import_pdf_path}", node_name=self.name)
        file_dir_obj = Path(export_dir or pdf_path_obj.parent)
        file_dir_obj.mkdir(parents=True, exist_ok=True)
        return pdf_path_obj, file_dir_obj

    def _extract_pdf_text(self, pdf_path_obj: Path, file_dir_obj: Path) -> str | None:
        """文本型 PDF 快速通道：读文本层 + 导出内嵌图片，生成 Markdown。

        返回 None 表示不适合快速解析（无文本层 / 字符过少 / 解析异常），调用方回退 MinerU。
        """
        try:
            from pypdf import PdfReader
        except Exception as exc:  # pypdf 未安装时静默回退
            self.logger.warning(f"pypdf 不可用，回退 MinerU：{exc}")
            return None

        try:
            reader = PdfReader(str(pdf_path_obj))
            pages = reader.pages
        except Exception as exc:
            self.logger.warning(f"pypdf 打开 PDF 失败，回退 MinerU：{exc}")
            return None

        page_texts: list[str] = []
        total_chars = 0
        for page in pages:
            try:
                text = (page.extract_text() or "").strip()
            except Exception:
                text = ""
            page_texts.append(text)
            total_chars += len(re.sub(r"\s", "", text))

        if not pages:
            return None
        average = total_chars / max(1, len(pages))
        if average < float(self.config.pdf_text_min_chars):
            self.logger.info(
                f"文本层字符过少（平均 {average:.0f}/页 < {self.config.pdf_text_min_chars}），回退 MinerU"
            )
            return None

        image_dir = file_dir_obj / "images"
        lines: list[str] = []
        exported = 0
        for page_no, (page, text) in enumerate(zip(pages, page_texts), start=1):
            lines.append(f"<!-- page {page_no} -->")
            if text:
                lines.append(text)
            try:
                images = list(getattr(page, "images", []) or [])
            except Exception:
                images = []
            for index, image in enumerate(images, start=1):
                try:
                    name = f"p{page_no}_{index}_{Path(image.name).name}"
                    image_dir.mkdir(parents=True, exist_ok=True)
                    (image_dir / name).write_bytes(image.data)
                    lines.append(f"![第{page_no}页图{index}](images/{name})")
                    exported += 1
                except Exception as exc:
                    self.logger.warning(f"导出第 {page_no} 页内嵌图片失败：{exc}")

        md_content = "\n\n".join(lines).strip() + "\n"
        md_path = file_dir_obj / f"{pdf_path_obj.stem}.md"
        md_path.write_text(md_content, encoding="utf-8")
        self.logger.info(
            f"PDF 文本层提取完成：{len(pages)} 页、{total_chars} 字、{exported} 张图 -> {md_path.name}"
        )
        return str(md_path)

    def _resolve_mineru_cmd(self) -> list[str]:
        """定位 MinerU CLI，兼容 PATH 未注入 venv/Scripts 的启动方式。

        优先级：
        1) PATH 中的 mineru 命令；
        2) 当前解释器同目录下的 mineru.exe / mineru（venv/Scripts）；
        3) ``python -m mineru.cli.client``（入口见 mineru 的 entry_points）。
        """
        args = ["-p", "__PDF__", "-o", "__OUT__", "--backend", self.config.mineru_backend]
        found = shutil.which("mineru")
        if found:
            return [found] + args
        # 回退 2：当前 Python 同目录下的 mineru 可执行文件
        exe_name = "mineru.exe" if os.name == "nt" else "mineru"
        sibling = Path(sys.executable).parent / exe_name
        if sibling.exists():
            return [str(sibling)] + args
        # 回退 3：以模块方式调用（venv 内已安装 mineru 包时稳定可用）
        if importlib.util.find_spec("mineru.cli.client"):
            return [sys.executable, "-m", "mineru.cli.client"] + args
        return ["mineru"] + args  # 保留原行为，让 FileNotFoundError 自然上抛

    def _execute_mineru(self, pdf_path_obj: Path, file_dir_obj: Path) -> int:
        start_time = time.time()
        cmd = [
            part.replace("__PDF__", str(pdf_path_obj.resolve()))
                .replace("__OUT__", str(file_dir_obj.resolve()))
            for part in self._resolve_mineru_cmd()
        ]
        try:
            env = {**os.environ}
            device_mode = getattr(self.config, "mineru_device_mode", "") or ""
            if device_mode:
                env["MINERU_DEVICE_MODE"] = device_mode
            process = subprocess.Popen(
                args=cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
                bufsize=1,
                errors="replace",
                text=True,
                env=env,
            )
            if process.stdout:
                for line in process.stdout:
                    self.logger.info(f"[MinerU] {line.rstrip()}")
            state_code = process.wait(timeout=self.config.mineru_timeout_seconds)
            if state_code != 0:
                self.logger.error(f"MinerU 执行失败，退出码：{state_code}")
            else:
                self.logger.info(f"MinerU 执行成功，耗时：{time.time() - start_time:.2f}秒")
            return state_code
        except subprocess.TimeoutExpired:
            self.logger.exception("MinerU 执行超时")
            return 1
        except FileNotFoundError:
            self.logger.exception("找不到 mineru 命令，请检查环境")
            return 1
        except Exception as exc:
            self.logger.exception(f"执行 MinerU 失败：{exc}")
            return 1

    def _get_md_paths(self, pdf_path_obj: Path, file_dir_obj: Path) -> str:
        """兼容 MinerU 多版本输出目录结构。"""
        stem = pdf_path_obj.stem
        candidates = [
            file_dir_obj / stem / "auto" / f"{stem}.md",
            file_dir_obj / "auto" / f"{stem}.md",
            file_dir_obj / f"{stem}.md",
        ]
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)
        fallback = sorted(file_dir_obj.rglob(f"{stem}.md"))
        if fallback:
            return str(fallback[0])
        any_md = sorted(file_dir_obj.rglob("*.md"))
        if any_md:
            self.logger.warning(f"未找到同名 MD，使用首个解析结果：{any_md[0]}")
            return str(any_md[0])
        raise FileProcessingError(
            message=f"MinerU 未生成 Markdown 文件，目标目录：{file_dir_obj}", node_name=self.name
        )

    def _count_pages(self, md_content: str) -> int:
        """从解析结果中估算页数（兼容常见分页标记）。"""
        markers = re.findall(r"<!--\s*page\s*[:：]?\s*\d+\s*-->", md_content, re.I)
        markers += re.findall(r"^---\s*page\s*\d+\s*---$", md_content, re.I | re.M)
        return len(markers)

    def _normalize_image_input(self, state: ImportGraphState) -> tuple[str, dict[str, dict[str, Any]]]:
        """图片输入：生成引用型 MD，供后续节点继续使用同一条链路。"""
        src = Path(state["import_file_path"])
        work_dir = Path(state["file_dir"])
        image_dir = work_dir / "images"
        image_dir.mkdir(parents=True, exist_ok=True)
        target = image_dir / src.name
        if target.resolve() != src.resolve():
            target.write_bytes(src.read_bytes())

        md_path = work_dir / f"{Path(state['doc_name']).stem}.md"
        md_path.write_text(f"![{Path(state['doc_name']).stem}]({target.as_posix()})\n", encoding="utf-8")
        meta = {
            src.name: {
                "page_no": 1,
                "path": str(target),
                "url": state.get("source_path", ""),
                "summary": Path(state["doc_name"]).stem,
            }
        }
        return str(md_path), meta


if __name__ == "__main__":
    setup_logging()
    test_state = create_default_state(
        import_file_path=r"G:\temp\travel_guide.pdf",
        file_dir=r"G:\temp\import_work",
        is_pdf_read_enabled=True,
    )
    result = PdfToMdNode()(test_state)
    print(json.dumps(result, indent=4, ensure_ascii=False))
