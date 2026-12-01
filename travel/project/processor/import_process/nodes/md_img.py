"""图片节点：扫描 Markdown 中的图片、可选 VLM 描述、上传 MinIO 并替换引用。

旅游 RAG 与旧项目的差异：
- 图片桶改为 trainrag-extracted-images，对象路径按 doc_id 隔离；
- VLM 由 enable_vlm 控制，关闭时只做路径替换；
- 记录每张图片的页码与来源 URL，供切块节点生成 image chunk；
- 节点记录「替换前 / 替换后」的图片引用，便于前后对比。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import tempfile
import time
from collections import deque
from dataclasses import dataclass
from logging import Logger
from pathlib import Path
from typing import Any, Deque

from openai import OpenAI

from processor.import_process.base import BaseNode, setup_logging
from processor.import_process.exceptions import ImageProcessingError
from processor.import_process.state import ImportGraphState, create_default_state
from utils.client.ai_clients import AIClients
from utils.client.storage_clients import StorageClients

MD_IMAGE_PATTERN = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
REMOTE_IMAGE_TIMEOUT = 20
REMOTE_IMAGE_MAX_BYTES = 15 * 1024 * 1024
REMOTE_USER_AGENT = "Mozilla/5.0 (compatible; TravelRAG/1.0)"

IMAGE_PUBLIC_POLICY = {
    "Version": "2012-10-17",
    "Statement": [{
        "Effect": "Allow",
        "Principal": {"AWS": ["*"]},
        "Action": ["s3:GetObject"],
        "Resource": [],
    }],
}


@dataclass
class ImageContent:
    """图片上下文信息。"""

    heading: str
    pre_text: str
    post_text: str


EXT_BY_CONTENT_TYPE = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
}


@dataclass
class ImageInfo:
    """单张图片信息。"""

    name: str
    path: str
    content: ImageContent
    page_no: int = 1
    object_name: str = ""  # 对象存储里的文件名（远程图可能补了扩展名）


class ImageScanner:
    """从 Markdown 中定位图片、抽取标题与上下文。

    支持两类引用：
    - 本地路径（相对 md 目录 / images 子目录 / 绝对路径）；
    - 远程 http(s) URL —— 先下载到工作目录，再交给上传器转存 MinIO，
      这样「md 里写网络图片地址」也能统一换成对象存储地址。
    """

    def __init__(self, logger: Logger, node_name: str):
        self.logger = logger
        self.node_name = node_name

    @staticmethod
    def name_of(raw_path: str) -> str:
        """取引用的文件名（去掉 query/fragment），用于替换匹配。"""
        clean = raw_path.split("?")[0].split("#")[0].strip()
        return Path(clean).name

    def scan(self, md_content: str, md_path: Path | None, image_extensions: set[str],
             img_content_length: int, known_meta: dict[str, dict[str, Any]] | None = None,
             work_dir: Path | None = None) -> list[ImageInfo]:
        results: list[ImageInfo] = []
        seen: set[str] = set()
        for match in MD_IMAGE_PATTERN.finditer(md_content):
            alt_text, raw_path = match.group(1), match.group(2).strip()
            name = self.name_of(raw_path)
            is_remote = raw_path.startswith(("http://", "https://"))
            # 远程 URL 可能不带扩展名（如 CDN 的 photo-id），下载后按 Content-Type 校验
            if Path(name).suffix.lower() not in image_extensions and not is_remote:
                continue
            if name in seen:
                continue
            local_path = self._resolve_local_path(raw_path, md_path, name, work_dir)
            if local_path is None:
                self.logger.warning(f"图片不可用（本地不存在或远程下载失败），跳过：{raw_path[:120]}")
                continue
            seen.add(name)
            context = self._find_context(md_content, name, alt_text, img_content_length)
            page_no = int((known_meta or {}).get(name, {}).get("page_no", 1))
            results.append(ImageInfo(
                name=name, path=str(local_path), content=context,
                page_no=page_no, object_name=local_path.name,
            ))
        return results

    def _resolve_local_path(self, raw_path: str, md_path: Path | None, name: str,
                            work_dir: Path | None) -> Path | None:
        if raw_path.startswith(("http://", "https://")):
            return self._download_remote(raw_path, work_dir, name)
        candidate = Path(raw_path)
        if candidate.is_absolute() and candidate.exists():
            return candidate
        bases: list[Path] = []
        if md_path:
            bases.extend([md_path.parent, md_path.parent / "images"])
        for base in bases:
            for path in (base / raw_path, base / name):
                if path.exists():
                    return path
        return None

    def _download_remote(self, url: str, work_dir: Path | None, name: str) -> Path | None:
        """下载远程图片到工作目录；失败返回 None（该引用随后会被清理）。

        CDN 常见形如 /photo-xxx?w=1200 的无扩展名地址，这里按响应 Content-Type
        补扩展名，避免 MinIO 以 octet-stream 返回导致浏览器不渲染。
        """
        import requests

        target_dir = (work_dir or Path(tempfile.gettempdir())) / "remote_images"
        cached = target_dir / name
        if cached.exists() and cached.stat().st_size > 0:
            return cached
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            with requests.get(url, timeout=REMOTE_IMAGE_TIMEOUT, stream=True,
                              headers={"User-Agent": REMOTE_USER_AGENT}) as resp:
                if resp.status_code != 200:
                    self.logger.warning(f"远程图片返回 {resp.status_code}：{url[:100]}")
                    return None
                content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                if content_type and not content_type.startswith("image/"):
                    self.logger.warning(f"远程地址不是图片（{content_type}）：{url[:100]}")
                    return None
                target = target_dir / name
                if not Path(name).suffix:
                    suffix = EXT_BY_CONTENT_TYPE.get(content_type, ".jpg")
                    target = target_dir / f"{name}{suffix}"
                written = 0
                with open(target, "wb") as fp:
                    for block in resp.iter_content(64 * 1024):
                        if not block:
                            continue
                        written += len(block)
                        if written > REMOTE_IMAGE_MAX_BYTES:
                            raise ValueError("超过大小上限")
                        fp.write(block)
            if written == 0:
                target.unlink(missing_ok=True)
                return None
            self.logger.info(f"远程图片已下载：{url[:90]} -> {target.name}（{written} 字节）")
            return target
        except Exception as exc:
            self.logger.warning(f"远程图片下载失败（{exc}）：{url[:100]}")
            return None

    def _find_context(self, md_content: str, img_name: str, alt_text: str, limit: int) -> ImageContent:
        lines = md_content.split("\n")
        pattern = re.compile(r"!\[.*?\]\(.*?" + re.escape(img_name) + r"\)")
        index = next((i for i, line in enumerate(lines) if pattern.search(line)), -1)
        if index < 0:
            return ImageContent(heading="", pre_text=alt_text, post_text="")
        heading = self._find_heading_above(lines[:index])
        below = self._find_heading_below(lines, index)
        pre = "" if heading[1] < 0 else self._extract_limited_context(lines[heading[1]:index], limit)
        post = "" if below < 0 else self._extract_limited_context(lines[index:below], limit)
        return ImageContent(heading=heading[0], pre_text=pre, post_text=post)

    @staticmethod
    def _find_heading_above(lines: list[str]) -> tuple[str, int]:
        for index in range(len(lines) - 1, -1, -1):
            if re.match(r"^#{1,6}\s.+", lines[index]):
                return lines[index], index
        return "", -1

    @staticmethod
    def _find_heading_below(lines: list[str], img_index: int) -> int:
        for index in range(img_index + 1, len(lines)):
            if re.match(r"^#{1,6}\s.+", lines[index]):
                return index
        return -1

    @staticmethod
    def _extract_limited_context(lines: list[str], limit: int) -> str:
        paragraphs: list[str] = []
        buffer: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped or MD_IMAGE_PATTERN.match(stripped):
                if buffer:
                    paragraphs.append("\n".join(buffer))
                    buffer = []
                continue
            buffer.append(stripped)
        if buffer:
            paragraphs.append("\n".join(buffer))
        chosen: list[str] = []
        total = 0
        for paragraph in reversed(paragraphs):
            if total + len(paragraph) > limit:
                break
            chosen.insert(0, paragraph)
            total += len(paragraph)
        return "\n\n".join(chosen)


class VLMSummarizer:
    """按配置调用 VLM 生成图片标题；失败自动降级。"""

    def __init__(self, logger: Logger, node_name: str):
        self.logger = logger
        self.node_name = node_name

    def summarize_all(self, images: list[ImageInfo], doc_name: str, model: str,
                      requests_per_minute: int) -> dict[str, str]:
        if not images:
            return {}
        try:
            client = AIClients.get_openai()
        except Exception as exc:
            self.logger.warning(f"VLM 客户端不可用，使用图片文件名作为摘要：{exc}")
            return {image.name: Path(image.name).stem for image in images}

        summaries: dict[str, str] = {}
        timestamps: Deque[float] = deque()
        for image in images:
            self._wait_rate_limit(timestamps, requests_per_minute)
            summaries[image.name] = self._summarize_one(client, image, doc_name, model)
        return summaries

    def _wait_rate_limit(self, timestamps: Deque[float], rpm: int) -> None:
        now = time.time()
        while timestamps and now - timestamps[0] > 60:
            timestamps.popleft()
        if len(timestamps) >= max(1, rpm):
            wait_time = 60 - (now - timestamps[0])
            if wait_time > 0:
                time.sleep(wait_time)
        timestamps.append(time.time())

    def _summarize_one(self, client: OpenAI, image: ImageInfo, doc_name: str, model: str) -> str:
        try:
            with open(image.path, "rb") as fp:
                encoded = base64.b64encode(fp.read()).decode("utf-8")
            context = "\n".join([
                image.content.heading, image.content.pre_text, image.content.post_text
            ])
            response = client.chat.completions.create(
                model=model,
                messages=[{
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "请为旅游资料中的图片生成简短中文标题（不要包含“图片”二字）。\n"
                                f"文档名称：{doc_name}\n图片上下文：{context}"
                            ),
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
                        },
                    ],
                }],
                max_tokens=100,
                stream=False,
            )
            return (response.choices[0].message.content or Path(image.name).stem).strip()
        except Exception as exc:
            self.logger.warning(f"VLM 摘要失败，图片 {image.name}：{exc}")
            return Path(image.name).stem


class ImageUploader:
    """上传图片到 MinIO trainrag-extracted-images 桶，失败时保留本地路径。"""

    def __init__(self, logger: Logger, node_name: str):
        self.logger = logger
        self.node_name = node_name

    def upload_all(self, images: list[ImageInfo], doc_id: str, bucket: str) -> dict[str, str]:
        urls: dict[str, str] = {}
        try:
            client = StorageClients.get_minio_client()
        except Exception as exc:
            self.logger.warning(f"MinIO 不可用，图片引用保留本地路径：{exc}")
            return {image.name: image.path for image in images}
        for image in images:
            file_name = image.object_name or image.name
            object_name = f"{doc_id}/images/{image.page_no}_{file_name}"
            content_type = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
            try:
                if not client.bucket_exists(bucket):
                    client.make_bucket(bucket)
                client.fput_object(bucket_name=bucket, object_name=object_name,
                                   file_path=image.path, content_type=content_type)
                urls[image.name] = object_name
            except Exception as exc:
                self.logger.warning(f"图片上传失败 {image.name}：{exc}")
                urls[image.name] = image.path
        if urls:
            self.ensure_public_read(client, bucket)
        return urls

    def ensure_public_read(self, client, bucket: str) -> None:
        """给图片桶加匿名只读策略，否则浏览器 <img> 直接访问会 AccessDenied。"""
        policy = dict(IMAGE_PUBLIC_POLICY)
        policy["Statement"] = [dict(IMAGE_PUBLIC_POLICY["Statement"][0],
                                    Resource=[f"arn:aws:s3:::{bucket}/*"])]
        try:
            client.set_bucket_policy(bucket, json.dumps(policy))
        except Exception as exc:
            self.logger.warning(
                f"图片桶 {bucket} 设置匿名只读失败（图片可能无法直接预览）：{exc}"
            )


class MdImgNode(BaseNode):
    """处理 Markdown 中的图片：摘要 → 上传 → 替换引用 → 记录元数据。"""

    name: str = "md_img_node"

    def __init__(self):
        super().__init__()
        self.scanner = ImageScanner(self.logger, self.name)
        self.summarizer = VLMSummarizer(self.logger, self.name)
        self.uploader = ImageUploader(self.logger, self.name)

    def capture_before(self, state: ImportGraphState) -> dict[str, Any]:
        refs = MD_IMAGE_PATTERN.findall(state.get("md_content") or "")
        return {
            "md_chars": len(state.get("md_content") or ""),
            "image_refs": len(refs),
            "sample": [f"{alt} -> {path}" for alt, path in refs[:3]],
            "enable_vlm": state.get("enable_vlm", False),
        }

    def capture_after(self, state: ImportGraphState) -> dict[str, Any]:
        refs = MD_IMAGE_PATTERN.findall(state.get("md_content") or "")
        return {
            "md_chars": len(state.get("md_content") or ""),
            "image_refs": len(refs),
            "sample": [f"{alt} -> {path}" for alt, path in refs[:3]],
            "image_count": state.get("image_count", 0),
            "image_meta": list((state.get("image_meta") or {}).keys()),
        }

    def process(self, state: ImportGraphState) -> ImportGraphState:
        md_content = state.get("md_content") or ""
        md_path = Path(state["md_path"]) if state.get("md_path") else None
        if not md_content and md_path and md_path.exists():
            md_content = md_path.read_text(encoding="utf-8", errors="replace")
            state["md_content"] = md_content
        known_meta = dict(state.get("image_meta") or {})
        work_dir = Path(state["file_dir"]) if state.get("file_dir") else (md_path.parent if md_path else None)
        images = self.scanner.scan(
            md_content, md_path, self.config.image_extensions,
            self.config.img_content_length, known_meta, work_dir,
        )
        if not images:
            # 没有可用图片时，仍要把失效引用从正文里清掉，避免无效地址进入切片和答案
            cleaned = self._drop_unresolved(md_content, set())
            if cleaned != md_content:
                state["md_content"] = cleaned
                self.logger.info("已清理正文中无法解析的图片引用")
            self.skip(state, "文档中没有可用图片引用，跳过图片处理")
            return state

        self.report(state, 30, f"发现 {len(images)} 张图片，准备处理")

        # VLM 摘要（可通过 enable_vlm 关闭）
        if state.get("enable_vlm"):
            summaries = self.summarizer.summarize_all(
                images, state.get("doc_name") or state.get("file_title", ""),
                self.config.vl_model, self.config.requests_per_minute,
            )
        else:
            summaries = {image.name: known_meta.get(image.name, {}).get("summary") or Path(image.name).stem
                         for image in images}

        # 上传到对象存储，生成替换后的 URL
        object_paths = self.uploader.upload_all(images, state["doc_id"], self.config.extracted_images_bucket)
        urls = {
            image.name: self.config.get_source_url(object_paths[image.name])
            for image in images
        }

        def replacer(match: re.Match[str]) -> str:
            name = self.scanner.name_of(match.group(2).strip())
            if name in urls and name in summaries:
                return f"![{summaries[name]}]({urls[name]})"
            return match.group(0)

        # 先清掉解析失败的引用（此时正文里还是原始地址，按 name 匹配才准确），
        # 再把成功的引用替换成对象存储地址。
        handled = {image.name for image in images}
        cleaned = self._drop_unresolved(md_content, handled)
        md_content_new = MD_IMAGE_PATTERN.sub(replacer, cleaned)
        state["md_content"] = md_content_new

        meta: dict[str, dict[str, Any]] = {}
        for image in images:
            meta[image.name] = {
                "page_no": image.page_no,
                "path": image.path,
                "url": urls[image.name],
                "summary": summaries[image.name],
                "source_path": object_paths[image.name],
                "content": {
                    "heading": image.content.heading,
                    "pre_text": image.content.pre_text,
                    "post_text": image.content.post_text,
                },
            }
        state["image_meta"] = meta
        state["image_count"] = len(images)
        self._backup_md(md_path, md_content_new)
        self.report(state, 40, f"图片处理完成，共 {len(images)} 张")
        return state

    def _drop_unresolved(self, md_content: str, handled: set[str]) -> str:
        """删除无法解析的图片引用（保留 alt 文案），避免假地址进入切片。"""
        dropped: list[str] = []

        def sub(match: re.Match[str]) -> str:
            if self.scanner.name_of(match.group(2).strip()) in handled:
                return match.group(0)
            alt = (match.group(1) or "").strip()
            dropped.append(match.group(2).strip()[:80])
            return alt

        cleaned = MD_IMAGE_PATTERN.sub(sub, md_content)
        if dropped:
            self.logger.info(f"已清理 {len(dropped)} 个失效图片引用：{dropped[:3]}")
        return cleaned

    def _backup_md(self, md_path: Path | None, content: str) -> None:
        if md_path is None or not md_path.exists():
            return
        try:
            target = md_path.with_name(f"{md_path.stem}_new{md_path.suffix}")
            target.write_text(content, encoding="utf-8")
        except Exception as exc:
            self.logger.warning(f"Markdown 备份失败：{exc}")


if __name__ == "__main__":
    setup_logging()
    test_state = create_default_state(
        md_path=r"G:\temp\travel_guide.md",
        file_dir=r"G:\temp\import_work",
        enable_vlm=False,
    )
    test_state["md_content"] = Path(test_state["md_path"]).read_text(encoding="utf-8")
    result = MdImgNode()(test_state)
    print(json.dumps(result, indent=4, ensure_ascii=False))
