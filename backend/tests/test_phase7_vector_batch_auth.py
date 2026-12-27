"""Phase 7：向量存储协议、批量并发上限与鉴权双轨开关离线单测。

覆盖：
- VectorStore / VectorRepository 协议与 SQLiteJsonVectorStore 默认实现（可见性、坏向量、排序）；
- search.py 经注入 VectorStore 运行与异常降级；
- batch_get_embeddings 默认顺序契约、受控窗口并发、fail-fast 取消与最小间隔限流；
- shared 层零反向依赖与模块级无循环依赖守卫；
- 鉴权 Feature Flag、公开只读白名单、审计事件与 Token 撤销/过期契约钩子。

全部使用内存 SQLite 与 monkeypatch，不触碰真实 backend/pkb.db 与外网。
"""

import ast
import asyncio
import json
import logging
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import shared.auth_policy as auth_policy
import shared.embedding as embedding_mod
from modules.ingest.domain.models import Chunk, Document, User
from modules.retrieve.contracts import CandidateChunk, RecallHit
from modules.retrieve.repository.vector_store import (
    SQLiteJsonVectorStore,
    VectorRepository,
    VectorStore,
    get_vector_store,
    set_vector_store,
)
from modules.retrieve.service import search as search_service
from shared.db import Base
from shared.document_visibility import UserScopeRequiredError, visible_document_condition

BACKEND_ROOT = Path(__file__).resolve().parents[1]
VEC_ONES = [1.0] * 1024
VEC_HALF_A = [1.0] * 512 + [0.0] * 512
VEC_HALF_B = [0.0] * 512 + [1.0] * 512


@pytest.fixture
def vector_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    db.add_all(
        [
            User(id="u_owner", nickname="所有者"),
            User(id="u_other", nickname="其他人"),
            Document(id="d_public", title="公开", source_type="markdown", is_public=True, owner_id="u_owner"),
            Document(id="d_private", title="私有", source_type="markdown", is_public=False, owner_id="u_owner"),
            Document(id="d_other_private", title="他人私有", source_type="markdown", is_public=False, owner_id="u_other"),
            Document(id="d_deleted", title="软删", source_type="markdown", is_public=True, is_deleted=True, owner_id="u_owner"),
        ]
    )
    db.add_all(
        [
            Chunk(id="c_best", document_id="d_public", content="高相关", chunk_index=0, embedding=json.dumps(VEC_ONES)),
            Chunk(id="c_second", document_id="d_private", content="次相关", chunk_index=0, embedding=json.dumps(VEC_HALF_A)),
            Chunk(id="c_bad_json", document_id="d_public", content="坏向量", chunk_index=1, embedding="not-json"),
            Chunk(id="c_bad_dim", document_id="d_public", content="错维度", chunk_index=2, embedding="[0.1, 0.2]"),
            Chunk(id="c_other_hidden", document_id="d_other_private", content="他人私有向量", chunk_index=0, embedding=json.dumps(VEC_ONES)),
            Chunk(id="c_deleted_hidden", document_id="d_deleted", content="软删向量", chunk_index=0, embedding=json.dumps(VEC_ONES)),
        ]
    )
    db.commit()
    yield db
    db.close()
    engine.dispose()


# ---------- VectorStore 协议与默认实现 ----------


def test_vector_store_protocol_and_injection():
    """默认实现满足协议；注入非法实现 fail-fast 且恢复原实现。"""
    original = get_vector_store()
    assert isinstance(original, VectorStore)
    assert isinstance(original, VectorRepository)
    assert isinstance(original, SQLiteJsonVectorStore)
    assert original.name == "sqlite-json-scan"

    replacement = SQLiteJsonVectorStore()
    try:
        assert set_vector_store(replacement) is replacement
        assert get_vector_store() is replacement
        with pytest.raises(TypeError, match="协议成员"):
            set_vector_store(object())  # type: ignore[arg-type]
        assert get_vector_store() is replacement
    finally:
        set_vector_store(original)
    assert get_vector_store() is original


def test_sqlite_json_store_ranks_and_respects_visibility(vector_db):
    """默认存储按余弦排序，跳过坏向量并严格过滤他人私有与软删文档。"""
    store = SQLiteJsonVectorStore()
    hits = asyncio.run(
        store.search_similar(
            vector_db,
            VEC_ONES,
            user_id="u_owner",
            top_k=10,
            doc_condition=visible_document_condition("u_owner"),
        )
    )
    assert all(isinstance(hit, RecallHit) and hit.channel == "semantic" for hit in hits)
    assert [hit.candidate.chunk_id for hit in hits] == ["c_best", "c_second"]
    assert hits[0].score == pytest.approx(1.0)
    assert hits[1].score == pytest.approx(1.0 / (2 ** 0.5))
    assert hits[0].candidate.document_id == "d_public"

    limited = asyncio.run(
        store.search_similar(vector_db, VEC_ONES, user_id="u_owner", top_k=1)
    )
    assert [hit.candidate.chunk_id for hit in limited] == ["c_best"]

    other_hits = asyncio.run(
        store.search_similar(vector_db, VEC_ONES, user_id="u_other", top_k=10)
    )
    assert {hit.candidate.chunk_id for hit in other_hits} == {
        "c_best", "c_other_hidden"
    }


def test_sqlite_json_store_fail_closed_without_user(vector_db):
    """缺少有效 user_id 时 fail-closed，绝不扫描全局向量。"""
    with pytest.raises(UserScopeRequiredError):
        asyncio.run(
            SQLiteJsonVectorStore().search_similar(
                vector_db, VEC_ONES, user_id=None, top_k=5
            )
        )


def test_search_uses_injected_vector_store_and_degrades(vector_db, monkeypatch):
    """search() 走注入的 VectorStore；存储异常时降级关键词路且 JSON 契约不变。"""
    events = []

    class StubStore:
        name = "stub-vector-store"

        async def search_similar(self, db, query_vector, *, user_id, top_k, doc_condition=None):
            events.append(("called", user_id, top_k))
            return [
                RecallHit(
                    candidate=CandidateChunk.from_chunk(
                        db.query(Chunk).filter(Chunk.id == "c_best").one()
                    ),
                    channel="semantic",
                    score=0.8,
                )
            ]

    async def fake_embedding(text):
        return VEC_ONES

    monkeypatch.setattr(search_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(search_service, "vector_store", StubStore())

    result = asyncio.run(
        search_service.search(vector_db, "高相关", user_id="u_owner", top_k=3)
    )
    assert events == [("called", "u_owner", 9)]
    assert result["results"][0]["chunk_id"] == "c_best"
    assert result["results"][0]["semantic_score"] == pytest.approx(0.8)
    assert set(result["results"][0]) == {
        "chunk_id", "document_id", "content", "chunk_index",
        "semantic_score", "keyword_score", "retrieval_score",
    }

    class BrokenStore:
        name = "broken"

        async def search_similar(self, *args, **kwargs):
            raise RuntimeError("向量存储不可用")

    monkeypatch.setattr(search_service, "vector_store", BrokenStore())
    degraded = asyncio.run(
        search_service.search(vector_db, "高相关", user_id="u_owner", top_k=3)
    )
    assert degraded["results"][0]["chunk_id"] == "c_best"


# ---------- 批量向量化受控并发与限流 ----------


def test_batch_default_concurrency_is_sequential(monkeypatch):
    """默认配置严格顺序执行，保持既有 fail-fast 与单条 mock 契约。"""
    calls = []
    active = 0
    peak = 0

    async def fake_get_embedding(text):
        nonlocal active, peak
        calls.append(text)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return [float(len(text))] * 1024

    monkeypatch.setattr(embedding_mod, "EMBEDDING_BATCH_CONCURRENCY", 1)
    monkeypatch.setattr(embedding_mod, "EMBEDDING_BATCH_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(embedding_mod, "get_embedding", fake_get_embedding)

    vectors = asyncio.run(embedding_mod.batch_get_embeddings(["a", "bb", "ccc"]))
    assert calls == ["a", "bb", "ccc"]
    assert peak == 1
    assert [v[0] for v in vectors] == [1.0, 2.0, 3.0]


def test_batch_bounded_concurrency_preserves_order(monkeypatch):
    """显式并发上限按窗口调度，结果顺序与输入严格一致且不超过上限。"""
    calls = []
    active = 0
    peak = 0

    async def fake_get_embedding(text):
        nonlocal active, peak
        calls.append(text)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return [float(text)] * 1024

    monkeypatch.setattr(embedding_mod, "get_embedding", fake_get_embedding)

    texts = ["1", "2", "3", "4", "5"]
    vectors = asyncio.run(
        embedding_mod.batch_get_embeddings(texts, concurrency=2, min_interval=0.0)
    )
    assert [v[0] for v in vectors] == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert peak == 2
    assert set(calls) == set(texts)


def test_batch_fails_fast_and_cancels_pending_tasks(monkeypatch):
    """窗口内失败立即取消同窗口任务，且不提交后续窗口。"""
    calls = []
    canceled = []

    async def fake_get_embedding(text):
        calls.append(text)
        if text == "2":
            raise embedding_mod.EmbeddingError("模拟供应商不可用")
        try:
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            canceled.append(text)
            raise
        return [0.1] * 1024

    monkeypatch.setattr(embedding_mod, "get_embedding", fake_get_embedding)

    with pytest.raises(embedding_mod.EmbeddingError, match="模拟供应商不可用"):
        asyncio.run(
            embedding_mod.batch_get_embeddings(
                ["1", "2", "3", "4"], concurrency=2, min_interval=0.0
            )
        )
    assert set(calls) == {"1", "2"}
    assert "1" in canceled


def test_batch_min_interval_throttles_windows(monkeypatch):
    """窗口间最小启动间隔生效，默认不引入任何等待。"""
    starts = []

    async def fake_get_embedding(text):
        return [float(text)] * 1024

    monkeypatch.setattr(embedding_mod, "get_embedding", fake_get_embedding)
    original_sleep = asyncio.sleep

    async def spy_sleep(delay, *args, **kwargs):
        if delay > 0:
            starts.append(delay)
        return await original_sleep(delay, *args, **kwargs)

    monkeypatch.setattr(embedding_mod.asyncio, "sleep", spy_sleep)

    vectors = asyncio.run(
        embedding_mod.batch_get_embeddings(
            ["1", "2", "3"], concurrency=1, min_interval=0.02
        )
    )
    assert [v[0] for v in vectors] == [1.0, 2.0, 3.0]
    assert len(starts) >= 2
    assert all(delay > 0 for delay in starts)


def test_batch_config_values_are_clamped_to_safe_defaults(monkeypatch):
    """并发下限钳制为 1、间隔下限钳制为 0，不产生忙等或负间隔。"""
    calls = []

    async def fake_get_embedding(text):
        calls.append(text)
        return [0.1] * 1024

    monkeypatch.setattr(embedding_mod, "EMBEDDING_BATCH_CONCURRENCY", 0)
    monkeypatch.setattr(embedding_mod, "EMBEDDING_BATCH_MIN_INTERVAL", -1.0)
    monkeypatch.setattr(embedding_mod, "get_embedding", fake_get_embedding)

    assert asyncio.run(embedding_mod.batch_get_embeddings(["a", "b"])) == [
        [0.1] * 1024,
        [0.1] * 1024,
    ]
    assert calls == ["a", "b"]


# ---------- 架构依赖守卫 ----------


def test_shared_zero_reverse_dependency_and_no_module_cycles():
    """Phase 5 零反向依赖守卫在 Phase 7 新增 shared 模块后仍然成立。"""
    shared_files = list((BACKEND_ROOT / "shared").glob("*.py"))
    for py in shared_files:
        tree = ast.parse(py.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                targets = [node.module]
            hits = [n for n in targets if n == "modules" or n.startswith("modules.")]
            assert not hits, f"shared/{py.name} 出现反向依赖: {hits}"

    files = [
        p for p in BACKEND_ROOT.rglob("*.py")
        if ".venv" not in p.parts and "__pycache__" not in p.parts and "tests" not in p.parts
    ]
    graph = {}
    for p in files:
        tree = ast.parse(p.read_text(encoding="utf-8-sig"))
        mod = ".".join(p.with_suffix("").parts)
        deps = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                deps.add(node.module)
            elif isinstance(node, ast.Import):
                deps.update(alias.name for alias in node.names)
        graph[mod] = {d for d in deps if d.startswith(("shared", "modules", "api", "migrations"))}

    def find_cycles():
        out = set()

        def dfs(start, cur, path):
            for nxt in sorted(graph.get(cur, ())):
                if nxt == start:
                    out.add(" -> ".join(path + [nxt]))
                elif nxt not in path and len(path) < 12:
                    dfs(start, nxt, path + [nxt])

        for m in sorted(graph):
            dfs(m, m, [m])
        return out

    assert find_cycles() == set()


# ---------- 鉴权双轨开关契约 ----------


def test_resolve_auth_mode_and_public_whitelist():
    """Feature Flag 默认 mock，非法值 fail-fast；白名单锁定 3 条公开只读路由。"""
    assert auth_policy.resolve_auth_mode("MOCK") == "mock"
    assert auth_policy.resolve_auth_mode("dual") == "dual"
    assert auth_policy.resolve_auth_mode("jwt") == "jwt"
    with pytest.raises(auth_policy.AuthPolicyError):
        auth_policy.resolve_auth_mode("oauth2")

    expected = {
        ("GET", "/api/v1/tags"),
        ("GET", "/api/v1/square/folders/{folder_id}/docs"),
        ("GET", "/api/v1/users/{author_id}/docs"),
    }
    assert auth_policy.PUBLIC_READONLY_ROUTES == expected
    for method, path in expected:
        assert auth_policy.is_public_readonly_route(method, path)
    assert not auth_policy.is_public_readonly_route("POST", "/api/v1/tags")
    assert not auth_policy.is_public_readonly_route("GET", "/api/v1/folders")


@pytest.mark.parametrize(
    "header,expected",
    [
        (None, None),
        ("", None),
        ("Bearer ", None),
        ("Basic abc", None),
        ("bearer raw-token-123", "raw-token-123"),
        ("BEARER   raw-token-123  ", "raw-token-123"),
    ],
)
def test_extract_bearer_token(header, expected):
    assert auth_policy.extract_bearer_token(header) == expected


def test_mock_mode_keeps_simulated_identity_and_audits(caplog):
    """mock 模式不改变模拟用户语义，并记录 auth.mock_used。"""
    with caplog.at_level(logging.INFO, logger=auth_policy.AUDIT_LOGGER_NAME):
        decision = auth_policy.evaluate_auth_context(
            mode="mock",
            query_user_id="u_owner",
            authorization="Bearer ignored-token",
        )
    assert decision.mode == "mock"
    assert decision.principal_id == "u_owner"
    assert decision.source == "mock"
    assert decision.event == "auth.mock_used"
    assert "ignored-token" not in caplog.text


def test_dual_mode_token_priority_fallback_and_rejection(vector_db, caplog):
    """dual 模式 Token 优先；校验失败不回退；无 Token 才回退模拟用户。"""
    verifier = lambda token: {"sub": "u_owner"}  # noqa: E731

    with caplog.at_level(logging.INFO, logger=auth_policy.AUDIT_LOGGER_NAME):
        accepted = auth_policy.evaluate_auth_context(
            mode="dual",
            query_user_id="u_other",
            authorization="Bearer valid-token",
            db=vector_db,
            token_verifier=verifier,
            path="/api/v1/documents/all",
        )
    assert accepted.source == "jwt"
    assert accepted.principal_id == "u_owner"
    assert accepted.event == "auth.jwt_accepted"
    assert "valid-token" not in caplog.text

    fallback = auth_policy.evaluate_auth_context(
        mode="dual",
        query_user_id="u_other",
        authorization=None,
        db=vector_db,
        token_verifier=verifier,
    )
    assert fallback.source == "mock"
    assert fallback.principal_id == "u_other"
    assert fallback.event == "auth.mock_fallback"

    with pytest.raises(HTTPException) as exc:
        auth_policy.evaluate_auth_context(
            mode="dual",
            query_user_id="u_other",
            authorization="Bearer expired-token",
            db=vector_db,
            token_verifier=lambda token: (_ for _ in ()).throw(ValueError("expired")),
        )
    assert exc.value.status_code == 401

    with pytest.raises(HTTPException) as exc:
        auth_policy.evaluate_auth_context(
            mode="dual",
            query_user_id=None,
            authorization=None,
            db=vector_db,
            token_verifier=verifier,
        )
    assert exc.value.status_code == 401


@pytest.mark.parametrize("sub", ["", "not-u-id", "u_nonexistent", None])
def test_jwt_mode_rejects_invalid_or_revoked_subject(vector_db, sub):
    """jwt 模式拒绝模拟旁路及非法/已失效主体，统一 401。"""
    with pytest.raises(HTTPException) as exc:
        auth_policy.evaluate_auth_context(
            mode="jwt",
            query_user_id="u_owner",
            authorization="Bearer any-token",
            db=vector_db,
            token_verifier=lambda token: {"sub": sub},
        )
    assert exc.value.status_code == 401


def test_jwt_mode_blocks_mock_bypass_and_missing_verifier(vector_db):
    """jwt 模式禁止 Query user_id 旁路；缺校验器时 Token 一律 401。"""
    with pytest.raises(HTTPException) as exc:
        auth_policy.evaluate_auth_context(
            mode="jwt",
            query_user_id="u_owner",
            authorization=None,
            db=vector_db,
            token_verifier=lambda token: {"sub": "u_owner"},
        )
    assert exc.value.status_code == 401

    with pytest.raises(HTTPException) as exc:
        auth_policy.evaluate_auth_context(
            mode="jwt",
            query_user_id="u_owner",
            authorization="Bearer any-token",
            db=vector_db,
            token_verifier=None,
        )
    assert exc.value.status_code == 401

    ok = auth_policy.evaluate_auth_context(
        mode="jwt",
        query_user_id=None,
        authorization="Bearer any-token",
        db=vector_db,
        token_verifier=lambda token: {"sub": "u_owner"},
    )
    assert ok.principal_id == "u_owner"
    assert ok.source == "jwt"


def test_audit_events_do_not_leak_raw_token(caplog):
    """审计日志只输出固定原因枚举，不泄漏 Token 原文。"""
    secret = "super-secret-jwt-value-999"
    with caplog.at_level(logging.INFO, logger=auth_policy.AUDIT_LOGGER_NAME):
        with pytest.raises(HTTPException):
            auth_policy.evaluate_auth_context(
                mode="dual",
                query_user_id="u_owner",
                authorization=f"Bearer {secret}",
                token_verifier=lambda token: (_ for _ in ()).throw(ValueError("revoked")),
            )
    assert "auth.jwt_rejected" in caplog.text
    assert secret not in caplog.text


def test_auth_policy_has_no_reverse_module_dependency():
    """新增 auth_policy 不引入 shared -> modules 直接导入。"""
    src = (BACKEND_ROOT / "shared" / "auth_policy.py").read_text(encoding="utf-8-sig")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            targets = [node.module]
        else:
            continue
        assert not [n for n in targets if n == "modules" or n.startswith("modules.")]
