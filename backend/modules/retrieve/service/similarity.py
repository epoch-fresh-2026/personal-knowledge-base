"""检索侧纯函数相似度计算（Phase 2 双路召回分层）。

职责边界：
- 不接触 ORM、Session、文件、网络，只做「向量 JSON 解析 → 合法性校验 → 余弦相似度」；
- 坏 JSON、非列表、维度不匹配、非有限数值一律返回 None（调用方跳过该 chunk），
  不抛异常污染整个检索链路；
- 与 shared.embedding.validate_embedding_vector 共用数值校验口径，
  但不新增供应商 HTTP 请求实现。
"""

import json
import math

from shared.embedding import EmbeddingError, validate_embedding_vector


def parse_chunk_embedding(raw, *, expected_dim: int | None = None):
    """解析 chunks.embedding 中保存的向量；非法时返回 None。

    接受 JSON 字符串（生产存储格式）或已经解析好的 list/tuple（便于单测）。
    """
    if raw is None:
        return None
    try:
        vector = json.loads(raw) if isinstance(raw, str) else raw
        return validate_embedding_vector(vector, expected_dim=expected_dim)
    except (EmbeddingError, ValueError, TypeError, json.JSONDecodeError):
        return None


def cosine_similarity(
    vector_a: list[float],
    vector_b: list[float]
) -> float:
    """计算两个等长向量的余弦相似度；异常输入返回 0.0。"""
    if (
        not isinstance(vector_a, (list, tuple))
        or not isinstance(vector_b, (list, tuple))
        or len(vector_a) != len(vector_b)
    ):
        return 0.0

    try:
        dot_product = sum(a * b for a, b in zip(vector_a, vector_b))
        norm_a = math.sqrt(sum(a * a for a in vector_a))
        norm_b = math.sqrt(sum(b * b for b in vector_b))
    except (TypeError, ValueError, OverflowError):
        return 0.0

    if not math.isfinite(dot_product) or not math.isfinite(norm_a) or not math.isfinite(norm_b):
        return 0.0

    if norm_a == 0 or norm_b == 0:
        return 0.0

    return dot_product / (norm_a * norm_b)


def similarity_score(query_vector, raw_chunk_embedding) -> float | None:
    """计算查询向量与 chunk 向量的相似度得分。

    - 返回 None：chunk 向量缺失、坏 JSON、非有限数值或与查询向量维度不匹配（应跳过）；
    - 返回 [0.0, 1.0]：合法向量的余弦相似度（负相关截断为 0.0）。
    """
    try:
        query = validate_embedding_vector(query_vector, expected_dim=None)
    except EmbeddingError:
        return None
    chunk_vector = parse_chunk_embedding(
        raw_chunk_embedding, expected_dim=len(query)
    )
    if chunk_vector is None:
        return None
    return max(0.0, cosine_similarity(query, chunk_vector))
