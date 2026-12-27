"""历史 Chunk 向量补全脚本（离线可校验，执行时需外部 Embedding 服务）。

安全提示：
- 仅补全 embedding IS NULL 的 Chunk，对已存在向量（含旧维度/非法 JSON）不做覆盖；
- 逐 chunk 调用唯一入口 shared.embedding.get_embedding，需配置 EMBEDDING_API_KEY 并依赖外网；
- 任一 Chunk 失败即整体回滚事务并抛出异常，建议先在数据副本上演练；
- 离线校验可在测试中 monkeypatch generate_chunk_embeddings，不触发任何外部请求。
"""

import asyncio

from shared.db import SessionLocal
from modules.ingest.domain.models import Chunk
from modules.ingest.service.embedding_service import (
    generate_chunk_embeddings,
)


async def backfill_embeddings():
    """为历史上尚未生成向量的 Chunk 补全 Embedding。"""

    db = SessionLocal()

    try:
        chunks = (
            db.query(Chunk)
            .filter(Chunk.embedding.is_(None))
            .all()
        )

        if not chunks:
            print("所有 Chunk 都已经有向量，无需补全。")
            return

        print(f"发现 {len(chunks)} 个缺少向量的 Chunk。")
        print(
            "警告：本操作将调用外部 Embedding API（需 EMBEDDING_API_KEY），"
            "并一次性提交全部补全结果；任一失败将整体回滚。"
        )

        await generate_chunk_embeddings(chunks)

        db.commit()

        print(f"成功为 {len(chunks)} 个 Chunk 生成向量。")

    except Exception as e:
        db.rollback()
        print(f"向量补全失败，数据库事务已回滚：{e}")
        raise

    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(backfill_embeddings())