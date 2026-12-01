# -*- coding: utf-8 -*-
"""运维脚本：清空知识库的三类存储（Milvus / MinIO / MongoDB）。

作用对象（默认 --scope project，只动旅游项目自己的数据）：
- Milvus：CHUNKS_COLLECTION、ITEM_NAME_COLLECTION（如 trainRAG_chunks / trainRAG_item_names）
- MinIO：MINIO_BUCKET_NAME、RAW_DOCS_BUCKET、EXTRACTED_IMAGES_BUCKET
  以及旧命名残留 raw-docs / extracted-images（存在才清）
- MongoDB：MONGO_DB_NAME 下的会话/消息集合 + 空探针集合

默认不动同一实例里其它业务的数据（H3C 样例集合 kb_*_v1、a-bucket 的 delta_log、
knowledge-base-files* 等）；确实要全清时加 --scope all（Milvus 与 MongoDB 全部删除，
MinIO 清空所有桶内对象但保留桶）。

用法（在 travel/project 下执行）：
    .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\tools\\reset_storage.py --dry-run
    .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\tools\\reset_storage.py
    .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\tools\\reset_storage.py --scope all

清空后需要重新导入语料（见 tools/reimport_corpus.py），否则问答与评估都是空库。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
EVAL_DIR = TOOLS_DIR.parent
PROJECT_DIR = EVAL_DIR.parent / "project"

if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))
os.chdir(PROJECT_DIR)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(PROJECT_DIR / ".env", override=False)

from utils.client.storage_clients import StorageClients  # noqa: E402

PROJECT_BUCKETS = [
    os.getenv("MINIO_BUCKET_NAME", "trainrag-files"),
    os.getenv("RAW_DOCS_BUCKET", "trainrag-raw-docs"),
    os.getenv("EXTRACTED_IMAGES_BUCKET", "trainrag-extracted-images"),
    # 旧命名残留（旅游语料历史桶，存在才清）
    "raw-docs",
    "extracted-images",
]
PROJECT_MONGO_PREFIX = "trainRAG_"
EXTRA_MONGO_COLLECTIONS = ["_acceptance_probe"]


def env(name: str, default: str) -> str:
    return (os.getenv(name) or "").strip() or default


def describe_milvus(client) -> list[str]:
    lines = []
    for name in client.list_collections():
        try:
            rows = client.get_collection_stats(name).get("row_count", "?")
        except Exception:  # noqa: BLE001
            rows = "?"
        lines.append(f"    {name}: {rows} 行")
    return lines


def describe_minio(client, buckets: list[str]) -> list[str]:
    lines = []
    for bucket in buckets:
        try:
            objects = list(client.list_objects(bucket, recursive=True))
        except Exception as exc:  # noqa: BLE001 - 桶不存在
            lines.append(f"    {bucket}: 不存在（{type(exc).__name__}）")
            continue
        size = sum(int(o.size or 0) for o in objects)
        lines.append(f"    {bucket}: {len(objects)} 个对象 / {size / 1024 / 1024:.2f} MB")
    return lines


def describe_mongo(db, collections: list[str]) -> list[str]:
    lines = []
    for name in collections:
        lines.append(f"    {name}: {db[name].estimated_document_count()} 条")
    return lines


def clear_milvus(client, collections: list[str], dry_run: bool) -> None:
    existing = set(client.list_collections())
    for name in collections:
        if name not in existing:
            print(f"  [milvus] 跳过 {name}（不存在）")
            continue
        if dry_run:
            print(f"  [milvus] 将删除集合 {name}")
            continue
        client.drop_collection(name)
        print(f"  [milvus] 已删除集合 {name}")


def clear_minio(client, buckets: list[str], dry_run: bool) -> None:
    existing = {b.name for b in client.list_buckets()}
    for bucket in buckets:
        if not bucket:
            continue
        if bucket not in existing:
            print(f"  [minio ] 跳过 {bucket}（不存在）")
            continue
        objects = [o.object_name for o in client.list_objects(bucket, recursive=True)]
        if not objects:
            print(f"  [minio ] {bucket} 已经是空桶")
            continue
        if dry_run:
            print(f"  [minio ] 将清空 {bucket} 的 {len(objects)} 个对象")
            continue
        # 批量删除，每批 500（S3 单次上限 1000）；必须包成 DeleteObject 才能序列化
        from minio.deleteobjects import DeleteObject

        for start in range(0, len(objects), 500):
            batch = [DeleteObject(name) for name in objects[start:start + 500]]
            errors = [err for err in client.remove_objects(bucket, batch) if err is not None]
            if errors:
                raise SystemExit(f"  [minio ] 删除失败 {errors[:3]}")
        left = list(client.list_objects(bucket, recursive=True))
        print(f"  [minio ] 已清空 {bucket}：{len(objects)} 个对象，剩余 {len(left)} 个")


def clear_mongo(db, collections: list[str], dry_run: bool) -> None:
    existing = set(db.list_collection_names())
    for name in collections:
        if name not in existing:
            print(f"  [mongo ] 跳过 {name}（不存在）")
            continue
        if dry_run:
            print(f"  [mongo ] 将删除集合 {name}（{db[name].estimated_document_count()} 条）")
            continue
        db[name].drop()
        print(f"  [mongo ] 已删除集合 {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="清空 Milvus / MinIO / MongoDB")
    parser.add_argument("--scope", choices=["project", "all"], default="project",
                        help="project=只清本项目数据（默认）；all=清空整个实例")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不执行")
    parser.add_argument("--skip", default="", help="逗号分隔，跳过 milvus/minio/mongo 中的某类")
    args = parser.parse_args()

    skip = {x.strip().lower() for x in args.skip.split(",") if x.strip()}

    milvus = StorageClients.get_milvus_client()
    minio = StorageClients.get_minio_client()
    mongo = StorageClients.get_mongo_db()

    if args.scope == "all":
        milvus_targets = list(milvus.list_collections())
        minio_targets = [b.name for b in minio.list_buckets()]
        mongo_targets = mongo.list_collection_names()
    else:
        milvus_targets = [env("CHUNKS_COLLECTION", "trainRAG_chunks"),
                          env("ITEM_NAME_COLLECTION", "trainRAG_item_names")]
        minio_targets = PROJECT_BUCKETS
        mongo_targets = [c for c in mongo.list_collection_names()
                         if str(c).startswith(PROJECT_MONGO_PREFIX)] + EXTRA_MONGO_COLLECTIONS
        mongo_targets = list(dict.fromkeys(mongo_targets))

    print(f"=== 清理范围：{args.scope}{'（演练）' if args.dry_run else ''} ===")
    print(f"Milvus {env('MILVUS_URL', '?')}  集合 {len(milvus_targets)} 个")
    print(f"MinIO  {env('MINIO_ENDPOINT', '?')}  桶 {len(minio_targets)} 个")
    print(f"Mongo  {mongo.name}  集合 {len(mongo_targets)} 个")

    print("\n--- 清理前 ---")
    for line in describe_milvus(milvus):
        print(line)
    for line in describe_minio(minio, minio_targets):
        print(line)
    for line in describe_mongo(mongo, mongo_targets):
        print(line)

    print("\n--- 执行 ---")
    if "milvus" not in skip:
        clear_milvus(milvus, milvus_targets, args.dry_run)
    if "minio" not in skip:
        clear_minio(minio, minio_targets, args.dry_run)
    if "mongo" not in skip:
        clear_mongo(mongo, mongo_targets, args.dry_run)

    if args.dry_run:
        print("\n演练结束，未做任何修改。去掉 --dry-run 才会真正执行。")
        return

    print("\n--- 清理后 ---")
    for line in describe_milvus(milvus):
        print(line)
    for line in describe_minio(minio, minio_targets):
        print(line)
    for line in describe_mongo(mongo, mongo_targets):
        print(line)
    print("\n完成。下一步重新导入语料：")
    print("  .\\.venv\\Scripts\\python.exe ..\\EvaluationAndOptimization\\tools\\reimport_corpus.py")


if __name__ == "__main__":
    main()
