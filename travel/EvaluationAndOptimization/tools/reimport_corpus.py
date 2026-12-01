# -*- coding: utf-8 -*-
"""运维脚本：把测试语料重新灌进知识库（trainRAG_chunks）。

什么时候用：
- Milvus / Docker 重启后，`trainRAG_chunks` 行数变成 0（集合元数据在、数据没了）；
- 换了 Milvus 实例、想重建一份干净的评估语料。

用法（在 travel/project 下执行）：
    .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\tools\\reimport_corpus.py
    .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\tools\\reimport_corpus.py --corpus "D:\\my_docs"
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
EVAL_DIR = TOOLS_DIR.parent
PROJECT_DIR = EVAL_DIR.parent / "project"
DEFAULT_CORPUS = EVAL_DIR.parent / "test" / "测试集"

if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))
os.chdir(PROJECT_DIR)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(PROJECT_DIR / ".env", override=False)

from processor.import_process.main_graph import run_import  # noqa: E402
from processor.import_process.state import create_default_state  # noqa: E402

SUFFIXES = {".pdf", ".md", ".markdown"}


def main() -> None:
    parser = argparse.ArgumentParser(description="重新导入测试语料")
    parser.add_argument("--corpus", default=str(DEFAULT_CORPUS), help="语料目录")
    parser.add_argument("--group", default="travel_eval", help="知识组 ID")
    parser.add_argument(
        "--suffix",
        default="md",
        help="按扩展名过滤，逗号分隔（md / pdf / md,pdf）。"
             "默认只导 md：语料目录里同一篇文档既有 md 又有 pdf，全导会切出两份重复块",
    )
    args = parser.parse_args()

    corpus = Path(args.corpus)
    if not corpus.exists():
        raise SystemExit(f"语料目录不存在：{corpus}")

    wanted = {f".{x.strip().lower().lstrip('.')}" for x in args.suffix.split(",") if x.strip()}
    files = sorted(
        p for p in corpus.rglob("*")
        if p.suffix.lower() in SUFFIXES and (not wanted or p.suffix.lower() in wanted)
    )
    print(f"待导入 {len(files)} 个文件（{corpus}）")
    ok = fail = 0
    for index, path in enumerate(files, 1):
        rel = path.relative_to(corpus).as_posix()
        print(f"\n[{index}/{len(files)}] {rel}", flush=True)
        started = time.time()
        try:
            state = create_default_state(
                import_file_path=str(path),
                doc_name=rel,
                file_dir=str(path.parent),
                knowledge_group_id=args.group,
            )
            final = run_import(state)
            print(f"   OK chunks={len(final.get('indexed_chunk_ids') or [])} "
                  f"pages={final.get('page_count')} 用时 {time.time() - started:.1f}s", flush=True)
            ok += 1
        except Exception as exc:  # noqa: BLE001 - 单个文件失败不阻断整批
            print(f"   FAIL {type(exc).__name__}: {exc}", flush=True)
            fail += 1
    print(f"\n完成：成功 {ok} / 失败 {fail}")


if __name__ == "__main__":
    main()
