"""检索域显式契约 DTO（Phase 5 强契约化）。

职责边界：
- CandidateChunk：候选块最小字段集，不含 ORM 会话/关系/私有属性；
- RecallHit：单路召回命中，显式标注来源通道（keyword / semantic）与通道内得分；
- ScoredChunk：融合评分后的输出块，to_dict() 保持既有 7 字段 JSON 契约；
- SearchResponse：检索响应 Schema，to_dict() 保持 query / keywords / results 契约；
- 本模块不依赖 ORM、HTTP、网络或 Agent，可被检索服务与适配层共同引用。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CandidateChunk(BaseModel):
    """候选块：从 ORM Chunk 剥离出的强类型最小视图。"""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    document_id: str
    content: str
    chunk_index: int

    @classmethod
    def from_chunk(cls, chunk: Any) -> CandidateChunk:
        """从 ORM Chunk 构造，避免 ORM 对象继续在评分/融合链路中流转。"""
        return cls(
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            content=chunk.content,
            chunk_index=chunk.chunk_index,
        )


class RecallHit(BaseModel):
    """双路召回中的单条命中。"""

    model_config = ConfigDict(frozen=True)

    candidate: CandidateChunk
    channel: Literal["keyword", "semantic"]
    score: float = Field(default=0.0, ge=0.0)


class ScoredChunk(BaseModel):
    """融合评分结果；字段名与顺序即对外 JSON 契约。"""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    document_id: str
    content: str
    chunk_index: int
    semantic_score: float
    keyword_score: float
    retrieval_score: float

    @classmethod
    def from_candidate(
        cls,
        candidate: CandidateChunk,
        *,
        semantic_score: float,
        keyword_score: float,
        retrieval_score: float,
    ) -> ScoredChunk:
        return cls(
            chunk_id=candidate.chunk_id,
            document_id=candidate.document_id,
            content=candidate.content,
            chunk_index=candidate.chunk_index,
            semantic_score=semantic_score,
            keyword_score=keyword_score,
            retrieval_score=retrieval_score,
        )

    def to_dict(self) -> dict[str, Any]:
        """输出与 Phase 1~4 完全一致的检索结果字典。"""
        return {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "content": self.content,
            "chunk_index": self.chunk_index,
            "semantic_score": self.semantic_score,
            "keyword_score": self.keyword_score,
            "retrieval_score": self.retrieval_score,
        }


class SearchResponse(BaseModel):
    """检索响应 Schema：对外序列化边界。"""

    model_config = ConfigDict(frozen=True)

    query: str
    keywords: list[str]
    results: list[ScoredChunk]

    def to_dict(self) -> dict[str, Any]:
        """输出与 Phase 1~4 完全一致的检索响应字典。"""
        return {
            "query": self.query,
            "keywords": list(self.keywords),
            "results": [item.to_dict() for item in self.results],
        }
