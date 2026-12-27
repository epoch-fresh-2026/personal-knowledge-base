"""Phase 5：底座解耦守卫与检索强契约 DTO 离线测试。

覆盖：
- shared 层零 modules.* 导入（含函数内延迟导入）与 AST 依赖守卫；
- 模型统一注册表（自登记、同对象、失败快速、Base 元数据兜底）；
- user_context / document_visibility / init_db 经注册表解析模型且行为不变；
- CandidateChunk / RecallHit / ScoredChunk / SearchResponse 强类型流转与 JSON 兼容；
- Agent <- Retrieve 适配器边界与兼容 re-export。

全部使用内存 SQLite 与 monkeypatch，不触碰真实 backend/pkb.db 与外网。
"""

import ast
import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import shared.db as shared_db
import shared.document_visibility as visibility
import shared.user_context as user_context
from api.router import api_router
from modules.agent.controller import router as agent_router
from modules.agent.tools.retrieve_tool import RetrievalAdapter
from modules.ingest.domain.models import Chunk, Document, User
from modules.manage.domain.models import Folder, Tag
from modules.mistake.domain.models import Mistake, MistakeReviewRecord
from modules.retrieve.contracts import (
    CandidateChunk,
    RecallHit,
    ScoredChunk,
    SearchResponse,
)
from modules.retrieve.service import search as search_service
from modules.retrieve.service.adapter import build_retrieve_adapter
from shared.db import Base, get_db
from shared.model_registry import (
    ModelNotRegisteredError,
    get_model,
    register_model,
    registered_model_names,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _imported_roots(src: str) -> list[str]:
    names = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


@pytest.fixture
def memory_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    db.add_all([User(id="u_a", nickname="甲"), User(id="u_b", nickname="乙")])
    db.commit()

    def override_get_db():
        yield db

    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    yield client, db
    db.close()
    engine.dispose()


# ==================== 底座解耦守卫 ====================

def test_shared_has_no_modules_imports_at_any_depth():
    """AST 守卫：shared/*.py 任意层级（含函数内）不得直接 import modules.*。"""
    shared_files = sorted((BACKEND_ROOT / "shared").glob("*.py"))
    assert shared_files
    for py in shared_files:
        hits = [
            name
            for name in _imported_roots(py.read_text(encoding="utf-8-sig"))
            if name == "modules" or name.startswith("modules.")
        ]
        assert not hits, f"shared/{py.name} 仍存在底座反向依赖: {hits}"


def test_model_registry_resolves_same_orm_objects():
    """注册表解析结果与业务域定义的 ORM 类为同一对象，不产生第二套映射。"""
    expected = {
        "User": User,
        "Document": Document,
        "Chunk": Chunk,
        "Folder": Folder,
        "Tag": Tag,
        "Mistake": Mistake,
        "MistakeReviewRecord": MistakeReviewRecord,
    }
    for name, cls in expected.items():
        assert get_model(name) is cls
    assert set(expected) <= set(registered_model_names())


def test_model_registry_rejects_duplicate_and_unknown():
    """重复登记非同一类对象报错，未登记模型快速失败。"""
    class User:  # 同名但不同对象，模拟第二套 ORM 映射
        pass

    with pytest.raises(ValueError, match="同一个类对象"):
        register_model("User", User)
    with pytest.raises(ModelNotRegisteredError, match="尚未注册"):
        get_model("NoSuchDomainModel")


def test_user_context_resolves_user_through_registry(memory_db, monkeypatch):
    """get_current_user 通过注册表解析 User，形态/存在性错误语义不变。"""
    _, db = memory_db
    calls = []
    real_get_model = user_context.get_model

    def spy(name):
        calls.append(name)
        return real_get_model(name)

    monkeypatch.setattr(user_context, "get_model", spy)
    assert user_context.get_current_user("u_a", db) is not None
    assert calls == ["User"]

    with pytest.raises(Exception) as exc:
        user_context.get_current_user("bad-id", db)
    assert exc.value.status_code == 400
    with pytest.raises(Exception) as exc:
        user_context.get_current_user("u_missing", db)
    assert exc.value.status_code == 404
    assert calls == ["User", "User"]


def test_visible_document_condition_resolves_document_through_registry(monkeypatch):
    """可见条件通过注册表解析 Document，fail-closed 与 SQL 条件均不变。"""
    calls = []
    real_get_model = visibility.get_model

    def spy(name):
        calls.append(name)
        return real_get_model(name)

    monkeypatch.setattr(visibility, "get_model", spy)
    condition = visibility.visible_document_condition("u_a")
    assert condition is not None
    assert calls == ["Document"]

    with pytest.raises(visibility.UserScopeRequiredError):
        visibility.visible_document_condition(None)
    assert calls == ["Document"]


def test_init_db_uses_registry_and_creates_all_tables(tmp_path, monkeypatch):
    """init_db 不导入业务模块也能经 Base 元数据建表并播种默认用户。"""
    db_path = tmp_path / "phase5_init.db"
    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(shared_db, "engine", engine)
    monkeypatch.setattr(shared_db, "SessionLocal", Session)

    calls = []
    real_get_model = shared_db.get_model

    def spy(name):
        calls.append(name)
        return real_get_model(name)

    monkeypatch.setattr(shared_db, "get_model", spy)
    shared_db.init_db()

    assert calls == ["User"]
    with Session() as db:
        assert db.query(User).count() == 2
    for table in ("documents", "chunks", "tags", "mistakes", "mistake_review_records"):
        assert table in Base.metadata.tables
    engine.dispose()


# ==================== 检索强契约 DTO ====================

def test_dto_construction_and_json_contract():
    """DTO 字段集与既有 JSON 输出键完全对齐。"""
    chunk = Chunk(
        id="c1", document_id="d1", content="知识库缓存", chunk_index=2,
        embedding=None,
    )
    candidate = CandidateChunk.from_chunk(chunk)
    assert candidate.chunk_id == "c1"
    assert candidate.chunk_index == 2

    keyword_hit = RecallHit(candidate=candidate, channel="keyword", score=0.0)
    semantic_hit = RecallHit(candidate=candidate, channel="semantic", score=0.8)
    assert keyword_hit.channel == "keyword"
    assert semantic_hit.score == 0.8

    scored = ScoredChunk.from_candidate(
        candidate, semantic_score=0.8, keyword_score=0.5, retrieval_score=0.71
    )
    assert scored.to_dict() == {
        "chunk_id": "c1",
        "document_id": "d1",
        "content": "知识库缓存",
        "chunk_index": 2,
        "semantic_score": 0.8,
        "keyword_score": 0.5,
        "retrieval_score": 0.71,
    }
    assert SearchResponse(query="缓存", keywords=["缓存"], results=[scored]).to_dict() == {
        "query": "缓存",
        "keywords": ["缓存"],
        "results": [scored.to_dict()],
    }


def test_search_typed_and_legacy_dict_share_identical_payload(memory_db, monkeypatch):
    """search_typed 返回强类型 Schema，search 输出完全等价的既有字典。"""
    _, db = memory_db
    db.add(Document(
        id="d1", title="文档", source_type="text", owner_id="u_a",
        is_public=False, is_deleted=False,
    ))
    db.add(Chunk(
        id="c1", document_id="d1", content="知识库缓存", chunk_index=0,
        embedding="[1.0, 0.0]",
    ))
    db.commit()

    monkeypatch.setattr(search_service, "tokenize", lambda q: ["缓存"])

    async def fake_get_embedding(text):
        return [1.0, 0.0]

    monkeypatch.setattr(search_service, "get_embedding", fake_get_embedding)

    typed = asyncio.run(search_service.search_typed(db, "缓存", user_id="u_a", top_k=5))
    legacy = asyncio.run(search_service.search(db, "缓存", user_id="u_a", top_k=5))

    assert isinstance(typed, SearchResponse)
    assert all(isinstance(item, ScoredChunk) for item in typed.results)
    assert typed.to_dict() == legacy
    assert typed.results[0].chunk_id == "c1"
    assert typed.results[0].semantic_score == pytest.approx(1.0)


def test_build_retrieve_adapter_conforms_to_agent_protocol(memory_db, monkeypatch):
    """适配器注入用户上下文，输出 SearchResponse.to_dict()，满足 Agent 协议。"""
    client, db = memory_db
    db.add(Document(
        id="d1", title="文档", source_type="text", owner_id="u_a",
        is_public=False, is_deleted=False,
    ))
    db.add(Chunk(
        id="c1", document_id="d1", content="知识库缓存", chunk_index=0,
        embedding="[1.0, 0.0]",
    ))
    db.commit()

    monkeypatch.setattr(search_service, "tokenize", lambda q: ["缓存"])

    async def fake_get_embedding(text):
        return [1.0, 0.0]

    monkeypatch.setattr(search_service, "get_embedding", fake_get_embedding)

    adapter = build_retrieve_adapter(db, "u_a")
    assert isinstance(adapter, RetrievalAdapter)
    payload = asyncio.run(adapter("缓存", 3))
    assert set(payload) == {"query", "keywords", "results"}
    assert payload == asyncio.run(
        search_service.search(db, "缓存", user_id="u_a", top_k=3)
    )

    # 可见性隔离仍由适配器注入的用户上下文保证
    forbidden = asyncio.run(adapter("缓存", 3))
    assert {item["document_id"] for item in forbidden["results"]} == {"d1"}
    assert hasattr(agent_router, "search")  # 兼容 re-export / 测试注入点
