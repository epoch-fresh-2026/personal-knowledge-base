"""混合检索编排（Phase 5 双路召回 + 强契约 DTO 化）。

执行链路：
1. 参数/可见性校验：require_user_id 首行 fail-closed + 空查询短路；
2. 双路召回：关键词路（chunk_repo）与语义相似度路（shared.embedding + similarity），
   产出强类型 RecallHit；
3. 候选合并：按 chunk_id 去重为 CandidateChunk，语义回查叠加可见条件作纵深防御；
4. 融合评分：产出 ScoredChunk，包装为 SearchResponse 后由 to_dict() 输出既有 JSON。

既有契约保持不变：默认 0.7 语义 + 0.3 关键词、单路异常降级、39 条路由冻结；
tokenize / get_embedding / SEMANTIC_WEIGHT / KEYWORD_WEIGHT / chunk_repo 仍为稳定扩展点。
"""

import math
import re

import jieba
from sqlalchemy.orm import Session

from modules.ingest.domain.models import Chunk
from modules.retrieve.contracts import (
    CandidateChunk,
    RecallHit,
    ScoredChunk,
    SearchResponse,
)
from modules.retrieve.repository import chunk_repo
from modules.retrieve.service.similarity import (
    cosine_similarity,  # noqa: F401 保留 Phase 2 兼容符号
    similarity_score,
)
from shared.document_visibility import require_user_id, visible_document_condition
from shared.embedding import get_embedding

# 混合评分默认权重，保持既有 0.7 语义 + 0.3 关键词口径。
# 可通过模块常量、search() 的 keyword-only 参数或 monkeypatch 调整。
SEMANTIC_WEIGHT = 0.7
KEYWORD_WEIGHT = 0.3


def _resolve_weights(
    semantic_weight: float | None,
    keyword_weight: float | None,
) -> tuple[float, float]:
    semantic = SEMANTIC_WEIGHT if semantic_weight is None else float(semantic_weight)
    keyword = KEYWORD_WEIGHT if keyword_weight is None else float(keyword_weight)
    if (
        not math.isfinite(semantic)
        or not math.isfinite(keyword)
        or semantic < 0
        or keyword < 0
        or semantic + keyword <= 0
    ):
        raise ValueError("检索权重必须为非负有限值且总和大于 0")
    return semantic, keyword


def tokenize(query: str) -> list[str]:
    """将查询文本拆分为关键词。"""
    words = jieba.lcut(query)

    stop_words = {
        "的", "了", "是", "在", "和", "与",
        "什么", "怎么", "为什么", "如何", "没有", "看到"
    }

    keywords = []

    for word in words:
        word = word.strip()

        if len(word) < 2:
            continue

        if word in stop_words:
            continue

        if re.fullmatch(r"[\W_]+", word):
            continue

        keywords.append(word)

    return list(dict.fromkeys(keywords))


def _keyword_recall(
    db: Session,
    keywords: list[str],
    user_id: str,
    top_k: int,
) -> list[RecallHit]:
    """关键词召回路：单路异常降级为空候选，不影响语义路。"""
    if not keywords:
        return []
    try:
        chunks = chunk_repo.search_by_keywords(
            db, keywords, user_id=user_id, top_k=top_k * 3
        ) or []
    except Exception as e:
        print(f"关键词检索失败，降级到语义检索：{e}")
        return []

    return [
        RecallHit(
            candidate=CandidateChunk.from_chunk(chunk),
            channel="keyword",
            score=0.0,
        )
        for chunk in chunks
    ]


async def _semantic_recall(
    db: Session,
    query: str,
    doc_condition,
    top_k: int,
) -> list[RecallHit]:
    """语义相似度召回路：复用 shared.embedding.get_embedding 与纯函数相似度。"""
    try:
        query_vector = await get_embedding(query)
    except Exception as e:
        print(f"语义检索失败，降级到关键词检索：{e}")
        return []

    try:
        chunks = (
            db.query(Chunk)
            .filter(
                Chunk.embedding.isnot(None),
                Chunk.document.has(doc_condition),
            )
            .all()
        )
    except Exception as e:
        print(f"语义检索查询失败，降级到关键词检索：{e}")
        return []

    hits = []
    for chunk in chunks:
        score = similarity_score(query_vector, chunk.embedding)
        if score is None:
            continue
        hits.append(
            RecallHit(
                candidate=CandidateChunk.from_chunk(chunk),
                channel="semantic",
                score=score,
            )
        )

    # 只保留语义相似度最高的 top_k * 3 个候选结果
    hits.sort(key=lambda hit: hit.score, reverse=True)
    return hits[:top_k * 3]


def _merge_candidates(
    keyword_hits: list[RecallHit],
    semantic_hits: list[RecallHit],
    db: Session,
    doc_condition,
) -> dict[str, CandidateChunk]:
    """按 chunk_id 去重合并两路候选；语义回查再次叠加可见条件作纵深防御。"""
    candidates = {
        hit.candidate.chunk_id: hit.candidate
        for hit in keyword_hits
    }

    semantic_ids = {hit.candidate.chunk_id for hit in semantic_hits}
    if semantic_ids:
        semantic_chunks = (
            db.query(Chunk)
            .filter(
                Chunk.id.in_(semantic_ids),
                Chunk.document.has(doc_condition),
            )
            .all()
        )
        for chunk in semantic_chunks:
            candidates[chunk.id] = CandidateChunk.from_chunk(chunk)

    return candidates


def _score_and_assemble(
    candidates: dict[str, CandidateChunk],
    semantic_hits: list[RecallHit],
    keywords: list[str],
    top_k: int,
    semantic_weight: float,
    keyword_weight: float,
) -> list[ScoredChunk]:
    """综合评分、排序并组装强类型评分结果。"""
    semantic_scores = {
        hit.candidate.chunk_id: hit.score
        for hit in semantic_hits
    }

    results = []

    for candidate in candidates.values():
        hit_count = sum(
            1 for keyword in keywords
            if keyword in candidate.content
        )

        keyword_score = (
            hit_count / len(keywords)
            if keywords else 0.0
        )

        semantic_score = semantic_scores.get(candidate.chunk_id, 0.0)

        if semantic_scores:
            hybrid_score = (
                semantic_weight * semantic_score
                + keyword_weight * keyword_score
            )
        else:
            hybrid_score = keyword_score

        results.append(
            ScoredChunk.from_candidate(
                candidate,
                semantic_score=semantic_score,
                keyword_score=keyword_score,
                retrieval_score=hybrid_score,
            )
        )

    results.sort(
        key=lambda item: item.retrieval_score,
        reverse=True
    )

    return results[:top_k]


async def search_typed(
    db: Session,
    query: str,
    user_id: str | None = None,
    top_k: int = 5,
    *,
    semantic_weight: float | None = None,
    keyword_weight: float | None = None,
) -> SearchResponse:
    """强类型检索入口：返回 SearchResponse Schema。

    Issue #46：user_id 为当前浏览者，所有检索路径统一限定在其可见文档集合
    （本人含私有 + 他人公开；排除他人私有与软删除）。

    fail-closed（最终验收）：缺少有效 user_id 时在函数入口直接拒绝，不以
    user_id=None 退化为仅排除软删的全局查询。所有 HTTP 入口均经 get_current_user
    注入有效用户 ID。
    """
    # fail-closed：无效用户上下文在任何查询/降级逻辑之前直接拒绝。
    user_id = require_user_id(user_id)

    if not query or not query.strip():
        return SearchResponse(query=query, keywords=[], results=[])

    semantic_w, keyword_w = _resolve_weights(semantic_weight, keyword_weight)
    keywords = tokenize(query)

    # 文档级可见条件（本人含私有 + 他人公开，排除软删除）。
    doc_condition = visible_document_condition(user_id)

    keyword_hits = _keyword_recall(db, keywords, user_id, top_k)
    semantic_hits = await _semantic_recall(db, query, doc_condition, top_k)
    candidates = _merge_candidates(
        keyword_hits, semantic_hits, db, doc_condition
    )
    scored = _score_and_assemble(
        candidates, semantic_hits, keywords, top_k,
        semantic_w, keyword_w,
    )

    return SearchResponse(query=query, keywords=keywords, results=scored)


async def search(
    db: Session,
    query: str,
    user_id: str | None = None,
    top_k: int = 5,
    *,
    semantic_weight: float | None = None,
    keyword_weight: float | None = None,
) -> dict:
    """兼容既有 JSON 契约的检索入口（HTTP / Agent 适配层）。"""
    response = await search_typed(
        db,
        query,
        user_id=user_id,
        top_k=top_k,
        semantic_weight=semantic_weight,
        keyword_weight=keyword_weight,
    )
    return response.to_dict()
