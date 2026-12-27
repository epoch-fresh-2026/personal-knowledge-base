"""Phase 2（知识入库与双路召回闭环）离线 mock 测试。

覆盖：
- 入库/召回向量化复用一致性与 EmbeddingError 统一；
- 入库失败原子回滚（无 Document/Chunk、无临时/正式文件残留）；
- 纯函数相似度计算对坏 JSON / 维度不匹配 / 非有限数值的处理；
- 双路合并与去重、可见性过滤、单路异常降级、权重可配置、空结果边界。

全部使用内存 SQLite 与离线 mock，不触碰真实数据库、文件系统或外部服务。
"""

import asyncio
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shared import embedding as shared_embedding
from shared.db import Base
from shared.document_visibility import UserScopeRequiredError
from modules.ingest.domain.models import User, Document, Chunk
from modules.ingest.service import embedding_service as emb_mod
from modules.ingest.service import ingest_service
from modules.retrieve.service import search as search_service
from modules.retrieve.service import similarity


VENDOR_MARKER = "embeddings/text-embedding/text-embedding"


# ---------- 向量化复用一致性 ----------


def test_ingest_and_recall_share_single_vectorization_implementation():
    """入库与召回持有同一 get_embedding、同一维度常量与同一错误类型。"""
    assert emb_mod.get_embedding is shared_embedding.get_embedding
    assert search_service.get_embedding is shared_embedding.get_embedding
    assert emb_mod.EmbeddingError is shared_embedding.EmbeddingError
    assert emb_mod.EMBEDDING_DIM == shared_embedding.EMBEDDING_DIM == 1024
    assert search_service.cosine_similarity is similarity.cosine_similarity
    assert shared_embedding.batch_get_embeddings.__module__ == "shared.embedding"

    # 无第二套供应商 HTTP 请求实现（tests 目录外）
    import pathlib

    backend_root = pathlib.Path(__file__).resolve().parents[1]
    for py in (backend_root / "modules").rglob("*.py"):
        assert VENDOR_MARKER not in py.read_text(encoding="utf-8-sig"), str(py)


def _fake_chunk(chunk_id, content, embedding=None):
    return Chunk(
        id=chunk_id,
        document_id="doc_1",
        content=content,
        embedding=embedding,
        chunk_index=0,
    )


def test_generate_chunk_embeddings_validates_dimension_and_json(monkeypatch):
    """逐 chunk 生成向量，保证 chunks.embedding 为合法 1024 维 JSON。"""
    calls = []

    async def fake_get_embedding(text):
        calls.append(text)
        return [0.25] * 1024

    monkeypatch.setattr(emb_mod, "get_embedding", fake_get_embedding)
    chunks = [_fake_chunk("c1", "内容一"), _fake_chunk("c2", "内容二")]

    asyncio.run(emb_mod.generate_chunk_embeddings(chunks))

    assert calls == ["内容一", "内容二"]
    for chunk in chunks:
        parsed = json.loads(chunk.embedding)
        assert len(parsed) == 1024
        assert all(isinstance(v, float) for v in parsed)


@pytest.mark.parametrize("bad_vector", [
    [0.1] * 1023,
    [0.1] * 1024 + [0.2],
    [float("nan")] + [0.1] * 1023,
    [True] + [0.1] * 1023,
])
def test_generate_chunk_embeddings_rejects_bad_vector(monkeypatch, bad_vector):
    """坏维度/非有限数值统一抛 EmbeddingError，fail-fast 不继续后续 chunk。"""
    calls = []

    async def fake_get_embedding(text):
        calls.append(text)
        return bad_vector

    monkeypatch.setattr(emb_mod, "get_embedding", fake_get_embedding)
    chunks = [_fake_chunk("c1", "内容一"), _fake_chunk("c2", "内容二")]

    with pytest.raises(shared_embedding.EmbeddingError):
        asyncio.run(emb_mod.generate_chunk_embeddings(chunks))

    assert calls == ["内容一"]
    assert chunks[1].embedding is None


def test_ingest_upload_embedding_error_rolls_back_atomically(
    monkeypatch, tmp_path
):
    """EmbeddingError 触发收录失败，DB 与临时/正式目录均无半成品。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()

    temp_dir = tmp_path / "ingest_tmp"
    upload_dir = tmp_path / "uploads"
    temp_dir.mkdir()
    upload_dir.mkdir()
    monkeypatch.setattr(ingest_service, "TEMP_DIR", str(temp_dir))
    monkeypatch.setattr(ingest_service, "UPLOAD_DIR", str(upload_dir))

    async def failing_embedding(text):
        raise shared_embedding.EmbeddingError("模拟供应商不可用", attempts=1)

    monkeypatch.setattr(emb_mod, "get_embedding", failing_embedding)

    with pytest.raises(ingest_service.IngestError, match="Embedding"):
        asyncio.run(
            ingest_service.ingest_upload_file(
                db, "知识库内容".encode("utf-8"), "note.md", False, "u_owner"
            )
        )

    assert db.query(Document).count() == 0
    assert db.query(Chunk).count() == 0
    assert list(temp_dir.iterdir()) == []
    assert list(upload_dir.iterdir()) == []
    db.close()
    engine.dispose()


# ---------- 纯函数相似度边界 ----------


def test_similarity_pure_functions_handle_bad_vectors():
    """坏 JSON、维度不匹配、非有限数值均被安全跳过而非抛错。"""
    assert similarity.parse_chunk_embedding(None) is None
    assert similarity.parse_chunk_embedding("not-json") is None
    assert similarity.parse_chunk_embedding(json.dumps([1.0, 0.0])) == [1.0, 0.0]
    assert similarity.parse_chunk_embedding(json.dumps([1.0, 0.0]), expected_dim=3) is None
    assert similarity.parse_chunk_embedding(json.dumps([float("inf"), 0.0])) is None
    assert similarity.parse_chunk_embedding([True, 0.0]) is None

    assert similarity.similarity_score([1.0, 0.0], json.dumps([1.0, 0.0])) == 1.0
    assert similarity.similarity_score([1.0, 0.0], json.dumps([0.0, 1.0])) == 0.0
    assert similarity.similarity_score([1.0, 0.0], json.dumps([-1.0, 0.0])) == 0.0
    assert similarity.similarity_score([1.0, 0.0], json.dumps([1.0])) is None
    assert similarity.similarity_score([1.0, 0.0], "bad") is None
    assert similarity.similarity_score([float("nan"), 0.0], json.dumps([1.0, 0.0])) is None
    assert similarity.cosine_similarity([1.0, 0.0], [0.0, 0.0]) == 0.0


# ---------- 双路召回闭环 ----------


@pytest.fixture
def recall_ctx(monkeypatch):
    """构造可精确断言两路打分、去重、过滤与降级的最小数据集。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()

    db.add_all([
        User(id="u_owner", nickname="所有者"),
        User(id="u_other", nickname="他人"),
    ])
    db.add_all([
        Document(id="doc_a", title="自己的文档", source_type="text",
                 owner_id="u_owner", is_public=False, is_deleted=False),
        Document(id="doc_other", title="他人私有", source_type="text",
                 owner_id="u_other", is_public=False, is_deleted=False),
    ])
    db.add_all([
        Chunk(id="c_keyword_only", document_id="doc_a",
              content="知识库关键词命中", embedding=json.dumps([0.0, 1.0]), chunk_index=0),
        Chunk(id="c_semantic_only", document_id="doc_a",
              content="向量空间说明", embedding=json.dumps([1.0, 0.0]), chunk_index=1),
        Chunk(id="c_both", document_id="doc_a",
              content="知识库缓存机制", embedding=json.dumps([1.0, 0.0]), chunk_index=2),
        Chunk(id="c_bad_json", document_id="doc_a",
              content="无关文本甲", embedding="not-json", chunk_index=3),
        Chunk(id="c_wrong_dim", document_id="doc_a",
              content="无关文本乙", embedding=json.dumps([1.0, 0.0, 0.0]), chunk_index=4),
        Chunk(id="c_non_finite", document_id="doc_a",
              content="无关文本丙", embedding=json.dumps([float("nan"), 1.0]), chunk_index=5),
        Chunk(id="c_other_private", document_id="doc_other",
              content="知识库缓存", embedding=json.dumps([1.0, 0.0]), chunk_index=0),
    ])
    db.commit()

    # 固定分词与查询向量，确保分值可精确断言
    monkeypatch.setattr(search_service, "tokenize", lambda q: ["知识库", "缓存"])

    async def fake_get_embedding(text):
        return [1.0, 0.0]

    monkeypatch.setattr(search_service, "get_embedding", fake_get_embedding)

    yield db, monkeypatch

    db.close()
    engine.dispose()


def test_dual_recall_merge_dedup_default_weights_and_visibility(recall_ctx):
    """双路合并去重、默认 0.7/0.3 权重与可见性过滤均正确。"""
    db, _ = recall_ctx
    result = asyncio.run(
        search_service.search(db, "知识库缓存", user_id="u_owner", top_k=10)
    )

    items = {item["chunk_id"]: item for item in result["results"]}
    assert len(result["results"]) == len(items)  # 去重
    assert set(items) == {"c_keyword_only", "c_semantic_only", "c_both"}
    assert "c_other_private" not in items
    assert "c_bad_json" not in items
    assert "c_wrong_dim" not in items
    assert "c_non_finite" not in items

    assert items["c_both"]["semantic_score"] == 1.0
    assert items["c_both"]["keyword_score"] == 1.0
    assert items["c_both"]["retrieval_score"] == pytest.approx(1.0)

    assert items["c_semantic_only"]["retrieval_score"] == pytest.approx(0.7)
    assert items["c_keyword_only"]["keyword_score"] == pytest.approx(0.5)
    assert items["c_keyword_only"]["retrieval_score"] == pytest.approx(0.15)
    assert result["results"][0]["chunk_id"] == "c_both"


def test_weights_are_configurable(recall_ctx, monkeypatch):
    """支持按调用参数与模块常量调整权重，拒绝非法权重。"""
    db, _ = recall_ctx

    custom = asyncio.run(
        search_service.search(
            db, "知识库缓存", user_id="u_owner", top_k=10,
            semantic_weight=0.9, keyword_weight=0.1,
        )
    )
    scores = {item["chunk_id"]: item["retrieval_score"] for item in custom["results"]}
    assert scores["c_semantic_only"] == pytest.approx(0.9)
    assert scores["c_keyword_only"] == pytest.approx(0.05)

    monkeypatch.setattr(search_service, "SEMANTIC_WEIGHT", 0.5)
    monkeypatch.setattr(search_service, "KEYWORD_WEIGHT", 0.5)
    by_constant = asyncio.run(
        search_service.search(db, "知识库缓存", user_id="u_owner", top_k=10)
    )
    scores2 = {item["chunk_id"]: item["retrieval_score"] for item in by_constant["results"]}
    assert scores2["c_keyword_only"] == pytest.approx(0.25)
    assert scores2["c_semantic_only"] == pytest.approx(0.5)

    with pytest.raises(ValueError, match="权重"):
        asyncio.run(
            search_service.search(
                db, "知识库缓存", user_id="u_owner",
                semantic_weight=-0.1, keyword_weight=1.1,
            )
        )


def test_semantic_path_degrades_to_keywords(recall_ctx, monkeypatch):
    """语义路异常降级，保留关键词结果且语义分为 0。"""
    db, _ = recall_ctx

    async def failing_embedding(text):
        raise shared_embedding.EmbeddingError("模拟供应商不可用", attempts=1)

    monkeypatch.setattr(search_service, "get_embedding", failing_embedding)

    result = asyncio.run(
        search_service.search(db, "知识库缓存", user_id="u_owner", top_k=10)
    )
    items = {item["chunk_id"]: item for item in result["results"]}
    assert set(items) == {"c_keyword_only", "c_both"}
    assert all(item["semantic_score"] == 0.0 for item in items.values())
    assert items["c_both"]["retrieval_score"] == pytest.approx(1.0)
    assert items["c_keyword_only"]["retrieval_score"] == pytest.approx(0.5)


def test_keyword_path_degrades_to_semantic(recall_ctx, monkeypatch):
    """关键词路异常降级，保留语义结果且关键词分为 0。"""
    db, _ = recall_ctx

    def failing_keyword_recall(*args, **kwargs):
        raise RuntimeError("关键词检索异常")

    monkeypatch.setattr(
        search_service.chunk_repo, "search_by_keywords", failing_keyword_recall
    )

    result = asyncio.run(
        search_service.search(db, "知识库缓存", user_id="u_owner", top_k=10)
    )
    items = {item["chunk_id"]: item for item in result["results"]}
    assert set(items) == {"c_keyword_only", "c_semantic_only", "c_both"}
    # keyword_score 由 chunk.content 计算，与召回来源无关；语义路结果完整保留
    assert items["c_both"]["semantic_score"] == 1.0
    assert items["c_semantic_only"]["semantic_score"] == 1.0
    assert items["c_keyword_only"]["semantic_score"] == 0.0
    assert items["c_semantic_only"]["retrieval_score"] == pytest.approx(0.7)
    assert items["c_both"]["retrieval_score"] == pytest.approx(1.0)
    assert items["c_keyword_only"]["retrieval_score"] == pytest.approx(0.15)


def test_empty_result_and_fail_closed_boundaries(recall_ctx, monkeypatch):
    """双路皆无有效结果时返回空列表；fail-closed 守卫仍在首行生效。"""
    db, _ = recall_ctx
    monkeypatch.setattr(
        search_service.chunk_repo, "search_by_keywords",
        lambda *args, **kwargs: [],
    )

    async def failing_embedding(text):
        raise shared_embedding.EmbeddingError("模拟供应商不可用", attempts=1)

    monkeypatch.setattr(search_service, "get_embedding", failing_embedding)

    result = asyncio.run(
        search_service.search(db, "知识库缓存", user_id="u_owner", top_k=5)
    )
    assert result["results"] == []
    assert result["keywords"] == ["知识库", "缓存"]

    with pytest.raises(UserScopeRequiredError):
        asyncio.run(search_service.search(db=None, query="", user_id=None))
