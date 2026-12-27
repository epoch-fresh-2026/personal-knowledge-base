"""Phase 3：业务域边界与前后端契约对齐离线 mock 测试。

覆盖：
- Agent 合并/去重/溯源/出域剥离内部字段/拒答清空 sources，以及与 Phase 2 search() 的兼容；
- Mistake 知识点聚合、薄弱点识别、优先级评分与用户隔离；
- manage 可见性单一口径、写事务 rollback、HTTP user_id 422/400/404 与 39 条路由冻结。

所有数据库用例使用独立内存 SQLite（StaticPool），不触碰真实 backend/pkb.db 与 uploads。
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shared.db import Base, get_db
from modules.ingest.domain.models import User, Document, Chunk, FavoriteDocument
from modules.manage.domain.models import Folder, DocumentFolder, Tag, DocumentTag
from modules.mistake.domain.models import Mistake, MistakeReviewRecord
from api.router import api_router
from modules.agent.service import agent_service
from modules.agent.controller import router as agent_router_module
from modules.manage.service import folder_service, tag_service, document_service
from modules.mistake.service.knowledge_point_service import get_knowledge_point_statistics
from modules.mistake.service.recommendation_service import (
    calculate_recommendation,
    get_review_recommendations,
)
from modules.mistake.service.analytics_service import get_learning_overview
from test_issue54_structure import EXPECTED_ROUTES


# ==================== 公共内存库 ====================

@pytest.fixture
def ctx():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    db.add_all([
        User(id="u_a", nickname="甲"),
        User(id="u_b", nickname="乙"),
    ])
    db.commit()

    def override_get_db():
        yield db

    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client, db

    db.close()
    engine.dispose()


def _doc(doc_id, owner, *, public=False, deleted=False, title=None):
    return Document(
        id=doc_id,
        title=title or doc_id,
        source_type="text",
        source_url=None,
        owner_id=owner,
        is_public=public,
        is_deleted=deleted,
    )


# ==================== Agent：合并 / 溯源 / 契约 ====================

def test_merge_results_uses_phase2_retrieval_score_and_dedups():
    """Phase 2 search() 提供的 retrieval_score 优先，重复 chunk 保留最高分。"""
    results = agent_service.merge_results(
        [
            {
                "keywords": ["缓存", "命中"],
                "results": [
                    {
                        "chunk_id": "c1",
                        "document_id": "d1",
                        "content": "缓存命中说明",
                        "chunk_index": 0,
                        "semantic_score": 0.8,
                        "keyword_score": 0.5,
                        "retrieval_score": 0.71,
                    },
                    {
                        "chunk_id": "c_low",
                        "document_id": "d1",
                        "content": "无关内容",
                        "chunk_index": 1,
                        "retrieval_score": 0.1,
                    },
                ],
            },
            {
                "keywords": ["缓存"],
                "results": [
                    {
                        "chunk_id": "c1",
                        "document_id": "d1",
                        "content": "缓存命中说明",
                        "chunk_index": 0,
                        "retrieval_score": 0.9,
                    }
                ],
            },
        ],
        top_k=5,
    )

    assert [r["chunk_id"] for r in results] == ["c1"]
    assert results[0]["_agent_score"] == pytest.approx(0.9)
    assert agent_service.is_sufficient(results) is True


def test_merge_results_does_not_treat_bool_as_score():
    """布尔 retrieval_score 不得被误判为 1.0/0.0，回退旧版评分。"""
    results = agent_service.merge_results(
        [
            {
                "keywords": ["缓存", "命中"],
                "results": [
                    {
                        "chunk_id": "c_bool",
                        "document_id": "d1",
                        "content": "缓存机制",
                        "retrieval_score": True,
                    }
                ],
            }
        ],
        top_k=5,
    )

    assert len(results) == 1
    # 回退旧版评分：0.7 * (1/2) + 0.3 * 1.0 = 0.65，而非 True 被当成 1.0
    assert results[0]["_agent_score"] == pytest.approx(0.65)


def test_remove_internal_fields_and_build_sources():
    """出域前剥离 _agent_* 内部字段；sources 仅保留三项溯源契约。"""
    chunks = [
        {
            "chunk_id": "c1",
            "document_id": "d1",
            "content": "正文片段",
            "_agent_score": 0.8,
            "_agent_hits": 2,
            "retrieval_score": 0.8,
        }
    ]

    clean = agent_service.remove_internal_fields(chunks)
    assert all(not k.startswith("_agent_") for k in clean[0])
    assert clean[0]["retrieval_score"] == 0.8

    assert agent_service.build_sources(clean) == [
        {"chunk_id": "c1", "document_id": "d1", "content": "正文片段"}
    ]


def test_agent_refusal_clears_sources(monkeypatch):
    """拒答关键词命中时清空 sources。"""
    async def fake_chat_completion(prompt):
        return "缓存关键词"

    async def fake_generate_answer(question, chunks):
        return "根据已有资料，我无法回答该问题"

    monkeypatch.setattr(agent_service, "chat_completion", fake_chat_completion)
    monkeypatch.setattr(agent_service, "generate_answer", fake_generate_answer)

    def fake_retrieve(query, top_k):
        return {
            "keywords": ["缓存"],
            "results": [{
                "chunk_id": "c1",
                "document_id": "d1",
                "content": "缓存说明",
                "retrieval_score": 0.9,
            }],
        }

    result = asyncio.run(agent_service.agent_chat("缓存是什么？", 3, fake_retrieve))
    assert result["sources"] == []
    assert result["rewritten_query"]


def test_retrieve_adapter_injects_user_and_phase2_shape(ctx, monkeypatch):
    """Agent Router 的 retrieve_adapter 每轮均注入当前 user_id 并兼容 Phase 2 结构。"""
    client, _ = ctx
    captured = []

    async def fake_search(db, query, user_id=None, top_k=5):
        captured.append((query, user_id, top_k))
        return {
            "query": query,
            "keywords": ["缓存"],
            "results": [{
                "chunk_id": "c_phase2",
                "document_id": "d1",
                "content": "缓存与检索说明",
                "chunk_index": 0,
                "semantic_score": 0.9,
                "keyword_score": 0.4,
                "retrieval_score": 0.75,
            }],
        }

    async def fake_chat_completion(prompt):
        return "缓存"

    async def fake_generate_answer(question, chunks):
        return "由资料可知。[1]"

    monkeypatch.setattr(agent_router_module, "search", fake_search)
    monkeypatch.setattr(agent_service, "chat_completion", fake_chat_completion)
    monkeypatch.setattr(agent_service, "generate_answer", fake_generate_answer)

    resp = client.post(
        "/api/v1/agent/ask",
        params={"user_id": "u_a"},
        json={"question": "缓存是什么？", "top_k": 3},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert captured and all(uid == "u_a" for _, uid, _ in captured)
    assert len(captured) == 2  # 原始问题 + 改写问题
    assert body["sources"] == [{
        "chunk_id": "c_phase2",
        "document_id": "d1",
        "content": "缓存与检索说明",
    }]
    assert all("answer" in k or "sources" in k or "rewritten_query" in k
               or "steps" in k for k in body)


# ==================== Mistake：统计 / 优先级 / 隔离 ====================

def test_knowledge_point_statistics_weak_rate_and_order(ctx):
    client, db = ctx
    db.add_all([
        Mistake(id="m1", user_id="u_a", question="q1", status="pending",
                knowledge_points="函数, 导数"),
        Mistake(id="m2", user_id="u_a", question="q2", status="mastered",
                knowledge_points="函数"),
        Mistake(id="m3", user_id="u_b", question="q3", status="pending",
                knowledge_points="概率"),
    ])
    db.commit()

    stats = get_knowledge_point_statistics(db, "u_a")
    assert stats["total_knowledge_points"] == 2
    assert stats["weak_knowledge_points"] == 2
    by_point = {i["knowledge_point"]: i for i in stats["items"]}
    assert by_point["函数"]["total_mistakes"] == 2
    assert by_point["函数"]["unmastered_count"] == 1
    assert by_point["函数"]["weak_rate"] == pytest.approx(0.5)
    assert by_point["函数"]["status"] == "weak"
    assert by_point["导数"]["weak_rate"] == pytest.approx(1.0)
    assert "概率" not in by_point
    # 未掌握数相同则薄弱率高者在前
    assert stats["items"][0]["knowledge_point"] == "导数"


def test_recommendation_priority_and_candidates(ctx):
    client, db = ctx
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add_all([
        Mistake(id="m_weak", user_id="u_a", question="q", status="pending",
                knowledge_points="函数", review_count=0),
        Mistake(id="m_old", user_id="u_a", question="q", status="reviewing",
                knowledge_points="", last_reviewed_at=now - timedelta(days=9)),
        Mistake(id="m_done", user_id="u_a", question="q", status="mastered",
                knowledge_points="函数"),
        Mistake(id="m_other", user_id="u_b", question="q", status="pending",
                knowledge_points="函数"),
    ])
    db.commit()

    result = get_review_recommendations(db, "u_a", limit=10)
    assert result["total_recommendations"] == 2
    ids = {i["mistake_id"] for i in result["items"]}
    assert ids == {"m_weak", "m_old"}
    by_id = {i["mistake_id"]: i for i in result["items"]}
    # 函数薄弱率 0.5（1 未掌握 / 2 总数）-> round(0.5 * 20) = 10；pending 基础 60 -> 70
    assert by_id["m_weak"]["priority_score"] == 70
    assert by_id["m_weak"]["priority"] == "high"
    # reviewing 基础 35 + days>=7 加 20 = 55
    assert by_id["m_old"]["priority_score"] == 55
    assert by_id["m_old"]["priority"] == "medium"
    assert by_id["m_old"]["days_since_last_review"] >= 7


def test_mistake_analytics_overview_user_isolated(ctx):
    client, db = ctx
    db.add_all([
        Mistake(id="m1", user_id="u_a", question="q", status="pending",
                review_count=3, knowledge_points="函数"),
        Mistake(id="m2", user_id="u_b", question="q", status="mastered",
                review_count=9, knowledge_points="概率"),
    ])
    db.commit()

    overview = get_learning_overview(db, "u_a")
    assert overview["total_mistakes"] == 1
    assert overview["total_reviews"] == 3
    assert overview["recorded_review_count"] == 0
    assert overview["status_distribution"]["pending"] == 1
    assert {i["knowledge_point"] for i in overview["knowledge_points"]} == {"函数"}


def test_mistake_commit_failure_rolls_back_session(ctx, monkeypatch):
    """错题写事务提交失败时显式回滚，Session 不残留失败事务。"""
    client, db = ctx
    original_commit = db.commit
    calls = {"n": 0}

    def flaky_commit():
        calls["n"] += 1
        if calls["n"] >= 1:
            raise RuntimeError("模拟提交失败")
        return original_commit()

    monkeypatch.setattr(db, "commit", flaky_commit)
    with pytest.raises(RuntimeError, match="模拟提交失败"):
        client.post(
            "/api/v1/mistakes",
            params={"user_id": "u_a"},
            json={"question": "会失败的题"},
        )

    # Session 仍可正常查询（未滞留在失败事务）
    assert db.query(Mistake).count() == 0


# ==================== Manage：可见性 / 事务边界 ====================

def test_folder_detail_uses_unified_visibility_condition(ctx):
    """文件夹详情统一复用 visible_document_condition，历史跨用户关联不越权。"""
    client, db = ctx
    db.add_all([
        _doc("a_public", "u_a", public=True, title="甲公开"),
        _doc("a_private", "u_a", public=False, title="甲私有"),
        _doc("a_deleted", "u_a", public=True, deleted=True, title="甲已删"),
        _doc("b_private", "u_b", public=False, title="乙私有"),
        _doc("b_public", "u_b", public=True, title="乙公开"),
        Folder(id="f_a", name="甲的夹", owner_id="u_a", is_public=True),
    ])
    db.add_all([
        DocumentFolder(document_id=did, folder_id="f_a")
        for did in ("a_public", "a_private", "a_deleted", "b_private", "b_public")
    ])
    db.commit()

    owner_titles = {
        d["title"]
        for d in client.get("/api/v1/folders/f_a/documents",
                            params={"user_id": "u_a"}).json()
    }
    assert owner_titles == {"甲公开", "甲私有", "乙公开"}

    other_titles = {
        d["title"]
        for d in client.get("/api/v1/folders/f_a/documents",
                            params={"user_id": "u_b"}).json()
    }
    # u_b 可见甲公开、乙公开，以及自己私有（可见性条件含本人），但不可见甲私有
    assert other_titles == {"甲公开", "乙公开", "乙私有"}


def test_manage_write_services_rollback_on_commit_failure(ctx, monkeypatch):
    """folder/tag/document 服务写路径提交失败时统一回滚。"""
    _, db = ctx
    db.add(Tag(id="t1", name="函数", pinned=False, creator_id="u_a"))
    db.commit()

    rolled = {"count": 0}
    original_rollback = db.rollback

    def counted_rollback():
        rolled["count"] += 1
        return original_rollback()

    monkeypatch.setattr(db, "rollback", counted_rollback)
    monkeypatch.setattr(db, "commit", lambda: (_ for _ in ()).throw(RuntimeError("commit fail")))

    with pytest.raises(RuntimeError, match="commit fail"):
        folder_service.create_folder(db, "新夹", "u_a")
    with pytest.raises(RuntimeError, match="commit fail"):
        tag_service.pin_tag(db, "t1")

    assert rolled["count"] == 2


def test_document_delete_rollback_on_commit_failure(ctx, monkeypatch):
    """软删除提交失败时回滚，文档状态不被错误保留。"""
    client, db = ctx
    db.add(_doc("d1", "u_a"))
    db.commit()

    def failing_commit():
        raise RuntimeError("commit fail")

    monkeypatch.setattr(db, "commit", failing_commit)
    with pytest.raises(RuntimeError, match="commit fail"):
        document_service.delete_document(db, "d1", "u_a")

    assert db.query(Document).filter(Document.id == "d1").first().is_deleted is False


def test_document_meta_and_filter_scope_no_bypass(ctx):
    """条件筛选与可见性过滤保持一致，不能借 owner_id 取他人私有文档。"""
    client, db = ctx
    db.add_all([
        _doc("a_private", "u_a", public=False, title="甲私有"),
        _doc("b_private", "u_b", public=False, title="乙私有"),
        _doc("b_public", "u_b", public=True, title="乙公开"),
        Tag(id="t1", name="共同标签", pinned=False, creator_id="u_a"),
        DocumentTag(document_id="b_private", tag_id="t1"),
        DocumentTag(document_id="b_public", tag_id="t1"),
    ])
    db.commit()

    filtered = client.get(
        "/api/v1/documents/filter",
        params={"user_id": "u_a", "owner_id": "u_b"},
    ).json()
    assert {d["id"] for d in filtered} == {"b_public"}

    by_tag = client.get(
        "/api/v1/tags/共同标签/documents",
        params={"user_id": "u_a"},
    ).json()
    assert {d["id"] for d in by_tag} == {"b_public"}


def test_user_id_error_codes_and_route_freeze(ctx):
    """模拟用户契约 422/400/404 与 39 条冻结路由均保持不变。"""
    client, _ = ctx
    assert client.get("/api/v1/folders").status_code == 422
    assert client.get("/api/v1/folders", params={"user_id": "bad-id"}).status_code == 400
    assert client.get("/api/v1/folders", params={"user_id": "u_ghost"}).status_code == 404

    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    with TestClient(app):
        actual = {
            path: {m.upper() for m in ops}
            for path, ops in app.openapi()["paths"].items()
        }
    assert actual == EXPECTED_ROUTES
