import json

from modules.ingest.domain.models import Chunk
from shared.embedding import (
    EMBEDDING_DIM,
    EmbeddingError,
    get_embedding,
    validate_embedding_vector,
)


def _serialize_embedding(vector, chunk_id: str) -> str:
    """校验向量维度与有限数值，并确认序列化后的 JSON 可回读且维度一致。"""
    try:
        validated = validate_embedding_vector(
            vector, expected_dim=EMBEDDING_DIM
        )
        serialized = json.dumps(validated, ensure_ascii=False)
        validate_embedding_vector(
            json.loads(serialized), expected_dim=EMBEDDING_DIM
        )
    except (EmbeddingError, ValueError, TypeError) as e:
        raise EmbeddingError(
            f"Embedding 维度或格式错误（Chunk {chunk_id}，预期 {EMBEDDING_DIM} 维）：{e}"
        ) from e
    return serialized


async def generate_chunk_embeddings(
    chunks: list[Chunk],
) -> None:
    """为一组 Chunk 生成 Embedding 向量，并以合法 JSON 写入 embedding 字段。

    - 唯一供应商调用入口为 shared.embedding.get_embedding，不新增第二套 HTTP 请求；
    - 统一以 EmbeddingError 表达向量化失败，上层事务与文件补偿保证原子回滚；
    - 保留逐 chunk 调用与 fail-fast 语义，兼容现有 monkeypatch 测试锁。
    """
    for chunk in chunks:
        if not chunk.content or not chunk.content.strip():
            raise EmbeddingError(f"Chunk 内容不能为空：{chunk.id}")

        vector = await get_embedding(chunk.content)
        chunk.embedding = _serialize_embedding(vector, chunk.id)