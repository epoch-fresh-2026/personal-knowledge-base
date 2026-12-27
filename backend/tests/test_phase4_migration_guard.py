"""Phase 4：迁移一致性、回填/重建索引幂等与失败回滚的离线校验。

全部用例使用独立内存 SQLite 与 monkeypatch，不触碰真实 backend/pkb.db、
uploads 或外部 Embedding 服务。
"""

import asyncio
import importlib

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backfill_embeddings as backfill
import shared.db as shared_db
from modules.ingest.domain import models as ingest_models
from modules.ingest.service import embedding_service, reindex_service
from modules.manage.domain import models as manage_models  # noqa: F401 注册 tags 等表
from modules.mistake.domain import models as mistake_models  # noqa: F401 注册 mistakes 等表
from shared.db import Base
from shared.embedding import EMBEDDING_DIM

MIGRATION_MODULES = (
    "migrations.migrate_document_soft_delete",
    "migrations.migrate_mistake_review",
    "migrations.migrate_tag_creator",
)

MIGRATED_COLUMNS = {
    "documents": {"is_deleted", "deleted_at"},
    "mistakes": {"review_count", "last_reviewed_at"},
    "tags": {"creator_id"},
}


@pytest.fixture
def memory_db(monkeypatch):
    """隔离的内存引擎与 SessionLocal，替换模块级全局引用。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(shared_db, "engine", engine)
    monkeypatch.setattr(shared_db, "SessionLocal", Session)
    monkeypatch.setattr(backfill, "SessionLocal", Session)
    yield engine, Session
    engine.dispose()


def _legacy_engine():
    """构造三个迁移脚本执行前的旧版表结构，并写入历史状态数据。"""
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE documents (id VARCHAR PRIMARY KEY, title VARCHAR NOT NULL, "
            "source_type VARCHAR NOT NULL, source_url VARCHAR, is_public BOOLEAN, "
            "owner_id VARCHAR, created_at DATETIME, updated_at DATETIME)"
        ))
        conn.execute(text(
            "CREATE TABLE mistakes (id VARCHAR PRIMARY KEY, user_id VARCHAR NOT NULL, "
            "question TEXT NOT NULL, correct_answer TEXT, wrong_answer TEXT, "
            "error_reason TEXT, knowledge_points TEXT, status VARCHAR NOT NULL, "
            "created_at DATETIME, updated_at DATETIME)"
        ))
        conn.execute(text(
            "CREATE TABLE tags (id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL, "
            "pinned BOOLEAN NOT NULL)"
        ))
        conn.execute(text(
            "INSERT INTO mistakes (id, user_id, question, status) VALUES "
            "('m1', 'u_a', 'q1', 'unreviewed'), "
            "('m2', 'u_a', 'q2', 'reviewed'), "
            "('m3', 'u_a', 'q3', 'mastered')"
        ))
    return engine


def _run_migrations(engine, monkeypatch):
    for name in MIGRATION_MODULES:
        module = importlib.import_module(name)
        monkeypatch.setattr(module, "engine", engine)
        module.migrate()


def _column_set(engine, table):
    return {col["name"] for col in inspect(engine).get_columns(table)}


# ==================== 迁移与模型一致性 ====================

def test_migrations_produce_exact_orm_columns(monkeypatch):
    """迁移后三张表的列集合与 SQLAlchemy 模型完全一致，且重复执行幂等。"""
    engine = _legacy_engine()
    try:
        _run_migrations(engine, monkeypatch)
        first = {table: _column_set(engine, table) for table in MIGRATED_COLUMNS}
        _run_migrations(engine, monkeypatch)
        second = {table: _column_set(engine, table) for table in MIGRATED_COLUMNS}
        assert first == second

        for table, expected in MIGRATED_COLUMNS.items():
            orm_columns = {c.name for c in Base.metadata.tables[table].columns}
            assert expected <= orm_columns
            assert first[table] == orm_columns
    finally:
        engine.dispose()


def test_migration_converts_legacy_status_idempotently(monkeypatch):
    """旧复习状态转换一次完成，重复执行不二次改写。"""
    engine = _legacy_engine()
    try:
        _run_migrations(engine, monkeypatch)
        with engine.connect() as conn:
            first = dict(conn.execute(text("SELECT id, status FROM mistakes")).all())
        assert first == {"m1": "pending", "m2": "reviewing", "m3": "mastered"}

        _run_migrations(engine, monkeypatch)
        with engine.connect() as conn:
            second = dict(conn.execute(text("SELECT id, status FROM mistakes")).all())
        assert second == first
    finally:
        engine.dispose()


def test_vector_storage_assumption_and_indexes(memory_db):
    """向量列是 Text JSON 字符串，不建向量索引；复习记录索引由 ORM 建表创建。"""
    engine, _ = memory_db
    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)

    embedding_col = next(
        c for c in inspector.get_columns("chunks") if c["name"] == "embedding"
    )
    assert embedding_col["nullable"] is True
    assert str(embedding_col["type"]).upper() == "TEXT"
    assert not any(
        "embedding" in idx["column_names"] for idx in inspector.get_indexes("chunks")
    )
    assert EMBEDDING_DIM == 1024

    review_indexes = inspector.get_indexes("mistake_review_records")
    assert {tuple(idx["column_names"]) for idx in review_indexes} == {
        ("mistake_id",),
        ("user_id",),
        ("reviewed_at",),
    }


# ==================== backfill_embeddings ====================

def _seed_chunks(Session):
    with Session() as db:
        db.add_all([
            ingest_models.User(id="u_a", nickname="甲"),
            ingest_models.Document(
                id="d1", title="文档", source_type="markdown", owner_id="u_a"
            ),
            ingest_models.Chunk(
                id="c_null", document_id="d1", content="待补全",
                embedding=None, chunk_index=0,
            ),
            ingest_models.Chunk(
                id="c_existing", document_id="d1", content="已有向量",
                embedding="[0.1, 0.2]", chunk_index=1,
            ),
        ])
        db.commit()


def test_backfill_only_fills_null_chunks_and_is_idempotent(memory_db, monkeypatch):
    """仅补全 NULL 向量，第二次运行无需重复调用，不依赖外网。"""
    _, Session = memory_db
    _seed_chunks(Session)
    calls = []

    async def fake_generate(chunks):
        calls.append([c.id for c in chunks])
        for chunk in chunks:
            chunk.embedding = "[0.1, 0.2]"

    monkeypatch.setattr(backfill, "generate_chunk_embeddings", fake_generate)

    asyncio.run(backfill.backfill_embeddings())
    asyncio.run(backfill.backfill_embeddings())

    assert calls == [["c_null"]]
    with Session() as db:
        stored = {c.id: c.embedding for c in db.query(ingest_models.Chunk).all()}
    assert stored == {"c_null": "[0.1, 0.2]", "c_existing": "[0.1, 0.2]"}


def test_backfill_rolls_back_on_failure(memory_db, monkeypatch):
    """向量补全中途失败时数据库事务整体回滚，未提交的变更不落库。"""
    _, Session = memory_db
    _seed_chunks(Session)

    async def boom(chunks):
        for chunk in chunks:
            chunk.embedding = "SHOULD_NOT_COMMIT"
        raise RuntimeError("offline embedding failure")

    monkeypatch.setattr(backfill, "generate_chunk_embeddings", boom)
    with pytest.raises(RuntimeError, match="offline embedding failure"):
        asyncio.run(backfill.backfill_embeddings())

    with Session() as db:
        stored = {c.id: c.embedding for c in db.query(ingest_models.Chunk).all()}
    assert stored == {"c_null": None, "c_existing": "[0.1, 0.2]"}


def test_backfill_does_not_overwrite_invalid_legacy_embedding(memory_db, monkeypatch):
    """仅 NULL 触发补全，旧维度或非法 JSON 不改写（由检索侧安全降级）。"""
    _, Session = memory_db
    _seed_chunks(Session)
    with Session() as db:
        db.query(ingest_models.Chunk).filter(
            ingest_models.Chunk.id == "c_existing"
        ).update({"embedding": "not-json"})
        db.commit()

    async def fake_generate(chunks):
        for chunk in chunks:
            chunk.embedding = "[0.1, 0.2]"

    monkeypatch.setattr(backfill, "generate_chunk_embeddings", fake_generate)
    asyncio.run(backfill.backfill_embeddings())

    with Session() as db:
        stored = {c.id: c.embedding for c in db.query(ingest_models.Chunk).all()}
    assert stored == {"c_null": "[0.1, 0.2]", "c_existing": "not-json"}


# ==================== reindex_service ====================

def test_reindex_generates_all_embeddings_before_replacement(memory_db, monkeypatch):
    """先生成全部新向量再替换旧 chunks，成功时旧数据被完整替换。"""
    _, Session = memory_db
    _seed_chunks(Session)
    events = []

    async def fake_generate(chunks):
        events.append(("generate", len(chunks)))
        for chunk in chunks:
            chunk.embedding = "[0.1, 0.2]"

    monkeypatch.setattr(reindex_service, "generate_chunk_embeddings", fake_generate)
    with Session() as db:
        content = "# 标题\n\n第一段正文内容。\n\n第二段正文内容。"
        asyncio.run(reindex_service.reindex_document(db, "d1", content))
        db.commit()
        remaining = db.query(ingest_models.Chunk).all()
        assert events == [("generate", len(remaining))]
        assert len(remaining) >= 1
        assert {c.id for c in remaining}.isdisjoint({"c_null", "c_existing"})
        assert all(c.embedding == "[0.1, 0.2]" for c in remaining)


def test_reindex_failure_keeps_old_chunks(memory_db, monkeypatch):
    """向量生成失败时不删除旧 chunks，调用方 rollback 后数据保持不变。"""
    _, Session = memory_db
    _seed_chunks(Session)

    async def boom(chunks):
        raise RuntimeError("offline reindex failure")

    monkeypatch.setattr(reindex_service, "generate_chunk_embeddings", boom)
    with Session() as db:
        with pytest.raises(RuntimeError, match="offline reindex failure"):
            asyncio.run(reindex_service.reindex_document(db, "d1", "新正文内容"))
        db.rollback()
        assert {c.id for c in db.query(ingest_models.Chunk).all()} == {
            "c_null", "c_existing"
        }


@pytest.mark.parametrize("content,message", [(None, "不能为空"), ("  ", "不能为空")])
def test_reindex_rejects_empty_content(memory_db, content, message):
    """空内容在进入向量化前即被拒绝。"""
    _, Session = memory_db
    _seed_chunks(Session)
    with Session() as db:
        with pytest.raises(ValueError, match=message):
            asyncio.run(reindex_service.reindex_document(db, "d1", content))


def test_reindex_rejects_deleted_document(memory_db):
    """软删除文档不可重建索引。"""
    _, Session = memory_db
    _seed_chunks(Session)
    with Session() as db:
        db.query(ingest_models.Document).filter(
            ingest_models.Document.id == "d1"
        ).update({"is_deleted": True})
        db.commit()
        with pytest.raises(ValueError, match="文档不存在"):
            asyncio.run(reindex_service.reindex_document(db, "d1", "新正文内容"))


def test_embedding_http_entrypoint_remains_single(memory_db):
    """嵌入供应商 HTTP 调用仍只存在于 shared.embedding。"""
    assert embedding_service.generate_chunk_embeddings.__module__ == (
        "modules.ingest.service.embedding_service"
    )
    assert reindex_service.generate_chunk_embeddings is (
        embedding_service.generate_chunk_embeddings
    )
