"""向量存储抽象与默认 SQLite JSON 扫描实现（Phase 7）。

职责边界：
- VectorStore / VectorRepository：语义路存储协议，只承诺「按查询向量召回可见候选块」，
  隔离底层存储与上层评分/融合编排；
- SQLiteJsonVectorStore：默认实现，与现有 chunks.embedding（可空 TEXT，1024 维 JSON 字符串）
  及 shared.document_visibility.visible_document_condition 完全一致，不新增表或索引；
- 替换点：未来接入 sqlite-vec / pgvector / Qdrant 时实现同一协议并调用 set_vector_store，
  无需改动 search.py 与 39 条冻结路由；
- 位于 modules/retrieve 内，不产生 shared -> modules 反向依赖。
"""

from __future__ import annotations

from typing import Any, Callable, Protocol, Sequence, runtime_checkable

from sqlalchemy.orm import Session

from modules.retrieve.contracts import CandidateChunk, RecallHit
from modules.retrieve.service.similarity import similarity_score
from shared.document_visibility import require_user_id, visible_document_condition
from shared.model_registry import get_model


@runtime_checkable
class VectorStore(Protocol):
    """向量召回存储协议：返回通道标记为 semantic 的强类型 RecallHit。"""

    name: str

    async def search_similar(
        self,
        db: Session,
        query_vector: Sequence[float],
        *,
        user_id: str,
        top_k: int,
        doc_condition: Any | None = None,
    ) -> list[RecallHit]:
        """在调用方可见范围内按向量相似度返回最多 top_k 条命中。"""


# 兼容命名：仓储视角与存储视角指向同一协议
VectorRepository = VectorStore


class SQLiteJsonVectorStore:
    """默认实现：扫描可见 chunks，进程内解析 JSON 向量并计算余弦相似度。"""

    name = "sqlite-json-scan"

    def __init__(
        self,
        score_fn: Callable[[Sequence[float], Any], float | None] = similarity_score,
    ):
        self._score_fn = score_fn

    async def search_similar(
        self,
        db: Session,
        query_vector: Sequence[float],
        *,
        user_id: str,
        top_k: int,
        doc_condition: Any | None = None,
    ) -> list[RecallHit]:
        # fail-closed：无效用户上下文在任何扫描之前直接拒绝。
        user_id = require_user_id(user_id)
        condition = (
            doc_condition
            if doc_condition is not None
            else visible_document_condition(user_id)
        )

        Chunk = get_model("Chunk")
        chunks = (
            db.query(Chunk)
            .filter(
                Chunk.embedding.isnot(None),
                Chunk.document.has(condition),
            )
            .all()
        )

        hits: list[RecallHit] = []
        for chunk in chunks:
            score = self._score_fn(query_vector, chunk.embedding)
            if score is None:
                continue
            hits.append(
                RecallHit(
                    candidate=CandidateChunk.from_chunk(chunk),
                    channel="semantic",
                    score=score,
                )
            )

        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:max(0, int(top_k))]


_default_vector_store: VectorStore = SQLiteJsonVectorStore()


def get_vector_store() -> VectorStore:
    """返回当前生效的向量存储实现。"""
    return _default_vector_store


def set_vector_store(store: VectorStore) -> VectorStore:
    """注入替代实现（组合根或测试）；不满足协议时 fail-fast。"""
    if not isinstance(store, VectorStore):
        raise TypeError("向量存储实现必须提供 name 与 search_similar 协议成员")
    global _default_vector_store
    _default_vector_store = store
    return store
