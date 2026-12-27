"""Phase 1（底座收敛与契约冻结）离线 mock 单测。

覆盖范围：
- shared.embedding：统一错误类型、可控超时重试、维度/数值校验、批处理辅助；
- 底座边界：shared/embedding.py 与 shared/config.py 无 modules/* 反向依赖，
  modules/* 无第二套供应商 HTTP 向量请求实现；
- 模拟用户错误码契约：422 / 400 / 404，以及服务层 fail-closed 与空查询短路；
- api/router.py 汇总冻结与路由清单冻结。

全部使用内存 SQLite 与离线 mock，不触碰真实数据库或外部服务。
"""

import asyncio
import ast
import inspect
import pathlib

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shared import embedding
from shared.db import Base, get_db
from shared.document_visibility import (
    UserScopeRequiredError,
    require_user_id,
    visible_document_condition,
)
from modules.ingest.domain.models import User
from modules.retrieve.service.search import search
from api import router as api_router_module
from api.router import api_router
from test_issue54_structure import EXPECTED_ROUTES


BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[1]
VENDOR_MARKER = "embeddings/text-embedding/text-embedding"


def _ok_payload(vector=None):
    return {
        "output": {
            "embeddings": [
                {"embedding": vector if vector is not None else [0.1] * 1024}
            ]
        }
    }


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self.is_success = 200 <= status_code < 300
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json body")
        return self._payload


def _install_fake_client(
    monkeypatch,
    *,
    responses=None,
    client_errors=None,
):
    """安装可控 FakeAsyncClient，返回请求记录与 AsyncClient 构造参数记录。"""
    calls = []
    client_kwargs = []
    response_iter = iter(responses or [])
    error_iter = iter(client_errors or [])

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            client_kwargs.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, headers, json):
            calls.append({"url": url, "headers": headers, "json": json})
            err = next(error_iter, None)
            if err is not None:
                raise err
            item = next(response_iter, None)
            if item is None:
                return _FakeResponse(status_code=500, text="unexpected no response")
            if isinstance(item, BaseException):
                raise item
            return item

    monkeypatch.setattr(embedding, "EMBEDDING_API_KEY", "test-api-key")
    monkeypatch.setattr(embedding, "EMBEDDING_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(embedding, "EMBEDDING_RETRY_BACKOFF", 0)
    monkeypatch.setattr(embedding, "EMBEDDING_TIMEOUT", 12.5)
    monkeypatch.setattr(embedding.httpx, "AsyncClient", FakeAsyncClient)
    return calls, client_kwargs


# ---------- 向量化：超时重试 ----------


def test_get_embedding_retries_transient_http_status(monkeypatch):
    """429 / 5xx 触发退避重试，成功后返回 1024 维 float 向量。"""
    calls, client_kwargs = _install_fake_client(
        monkeypatch,
        responses=[
            _FakeResponse(429, {"error": "rate limit"}),
            _FakeResponse(503, text="service unavailable"),
            _FakeResponse(200, _ok_payload()),
        ],
    )

    vector = asyncio.run(embedding.get_embedding("知识库检索测试"))

    assert len(calls) == 3
    assert len(vector) == 1024
    assert all(isinstance(v, float) for v in vector)
    assert client_kwargs[0]["timeout"] == 12.5
    assert calls[0]["json"]["parameters"]["dimension"] == 1024
    assert calls[0]["json"]["input"] == "知识库检索测试"


def test_get_embedding_retries_transport_error(monkeypatch):
    """网络超时/传输异常触发重试，统一抛出 EmbeddingError（耗尽时）。"""
    calls, _ = _install_fake_client(
        monkeypatch,
        responses=[_FakeResponse(200, _ok_payload())],
        client_errors=[httpx.TimeoutException("read timeout"), None],
    )

    vector = asyncio.run(embedding.get_embedding("超时重试测试"))

    assert len(calls) == 2
    assert len(vector) == 1024


def test_get_embedding_retry_exhausted_raises_unified_error(monkeypatch):
    """重试耗尽抛出统一 EmbeddingError，携带状态码与尝试次数。"""
    calls, _ = _install_fake_client(
        monkeypatch,
        responses=[
            _FakeResponse(503, text="down"),
            _FakeResponse(503, text="down"),
            _FakeResponse(503, text="down"),
        ],
    )

    with pytest.raises(embedding.EmbeddingError) as exc:
        asyncio.run(embedding.get_embedding("持续失败测试"))

    assert isinstance(exc.value, RuntimeError)
    assert exc.value.status_code == 503
    assert exc.value.attempts == 3
    assert "HTTP 503" in str(exc.value)
    assert len(calls) == 3


@pytest.mark.parametrize("attempts_limit", [1, 2, 4])
def test_get_embedding_max_attempts_is_controllable(monkeypatch, attempts_limit):
    """最大尝试次数可控，不因配置变化产生额外请求。"""
    calls, _ = _install_fake_client(
        monkeypatch,
        responses=[_FakeResponse(500, text="down") for _ in range(attempts_limit)],
    )
    monkeypatch.setattr(embedding, "EMBEDDING_MAX_ATTEMPTS", attempts_limit)

    with pytest.raises(embedding.EmbeddingError) as exc:
        asyncio.run(embedding.get_embedding("可控重试测试"))

    assert len(calls) == attempts_limit
    assert exc.value.attempts == attempts_limit


# ---------- 向量化：维度/数值校验与 fail-fast ----------


@pytest.mark.parametrize(
    "response,expected_message",
    [
        (_FakeResponse(400, {"error": "bad request"}), "HTTP 400"),
        (_FakeResponse(200, _ok_payload([0.1] * 1023)), "维度不正确"),
        (_FakeResponse(200, _ok_payload([0.1] * 1025)), "维度不正确"),
        (_FakeResponse(200, _ok_payload([float("nan")] + [0.1] * 1023)), "无效数值"),
        (_FakeResponse(200, _ok_payload([float("inf")] + [0.1] * 1023)), "无效数值"),
        (_FakeResponse(200, _ok_payload([True] + [0.1] * 1023)), "无效数值"),
        (_FakeResponse(200, _ok_payload(["x"] + [0.1] * 1023)), "无效数值"),
        (_FakeResponse(200, {"output": {}}), "数据格式不正确"),
    ],
)
def test_get_embedding_fail_fast_without_retry(
    monkeypatch, response, expected_message
):
    """参数/鉴权/格式/维度/数值错误一律不重试，统一抛 EmbeddingError。"""
    calls, _ = _install_fake_client(monkeypatch, responses=[response])

    with pytest.raises(embedding.EmbeddingError) as exc:
        asyncio.run(embedding.get_embedding("校验测试"))

    assert expected_message in str(exc.value)
    assert exc.value.attempts == 1
    assert len(calls) == 1


def test_get_embedding_input_validation_makes_no_request(monkeypatch):
    """缺少密钥或空文本直接抛 ValueError，不发任何 HTTP 请求。"""
    calls, _ = _install_fake_client(monkeypatch)
    monkeypatch.setattr(embedding, "EMBEDDING_API_KEY", "")

    with pytest.raises(ValueError, match="EMBEDDING_API_KEY"):
        asyncio.run(embedding.get_embedding("非空文本"))

    monkeypatch.setattr(embedding, "EMBEDDING_API_KEY", "test-api-key")
    with pytest.raises(ValueError, match="不能为空"):
        asyncio.run(embedding.get_embedding("   "))

    assert calls == []


# ---------- 向量化：批处理辅助 ----------


def test_batch_get_embeddings_preserves_order(monkeypatch):
    """批处理复用唯一 get_embedding，保持输入顺序与返回结构。"""
    seen = []

    async def fake_get_embedding(text):
        seen.append(text)
        return [float(len(text))] * 1024

    monkeypatch.setattr(embedding, "get_embedding", fake_get_embedding)

    vectors = asyncio.run(
        embedding.batch_get_embeddings(["短", "中等文本", "更长的文本内容"])
    )

    assert seen == ["短", "中等文本", "更长的文本内容"]
    assert [v[0] for v in vectors] == [1.0, 4.0, 7.0]
    assert all(len(v) == 1024 for v in vectors)


def test_batch_get_embeddings_empty_and_validation(monkeypatch):
    """空列表返回空结果；非列表或含空文本时 fail-fast，不发请求。"""
    called = []

    async def fake_get_embedding(text):
        called.append(text)
        return [0.1] * 1024

    monkeypatch.setattr(embedding, "get_embedding", fake_get_embedding)

    assert asyncio.run(embedding.batch_get_embeddings([])) == []

    with pytest.raises(embedding.EmbeddingError):
        asyncio.run(embedding.batch_get_embeddings("not-a-list"))

    with pytest.raises(ValueError, match="不能为空"):
        asyncio.run(embedding.batch_get_embeddings(["有效", "  "]))

    assert called == []


def test_batch_get_embeddings_fails_fast_on_embedding_error(monkeypatch):
    """批处理任一向量化失败即终止，不继续处理后续文本。"""
    calls = []

    async def fake_get_embedding(text):
        calls.append(text)
        if text == "第二条":
            raise embedding.EmbeddingError("供应商不可用", attempts=1)
        return [0.1] * 1024

    monkeypatch.setattr(embedding, "get_embedding", fake_get_embedding)

    with pytest.raises(embedding.EmbeddingError, match="供应商不可用"):
        asyncio.run(embedding.batch_get_embeddings(["第一条", "第二条", "第三条"]))

    assert calls == ["第一条", "第二条"]


# ---------- 底座边界守卫 ----------


def _imported_roots(src: str) -> list[str]:
    """基于 AST 提取真实 import 目标，避免文档字符串造成误判。"""
    names = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def test_shared_base_has_no_new_reverse_module_dependency():
    """向量化与配置底座不依赖 modules/*；shared 层仅有历史 ORM 白名单引用。"""
    for name in ("embedding.py", "config.py"):
        src = (BACKEND_ROOT / "shared" / name).read_text(encoding="utf-8-sig")
        hits = [n for n in _imported_roots(src) if n == "modules" or n.startswith("modules.")]
        assert not hits, f"shared/{name} 出现反向依赖: {hits}"

    assert embedding.get_embedding.__module__ == "shared.embedding"
    assert embedding.batch_get_embeddings.__module__ == "shared.embedding"

    # 历史遗留的 ORM 模型引用白名单（#54 之前已存在，本轮不扩大）
    legacy_orm_imports = {
        "db.py": (
            "modules.ingest.domain",
            "modules.manage.domain",
            "modules.mistake.domain",
        ),
        "document_visibility.py": ("modules.ingest.domain.models",),
        "user_context.py": ("modules.ingest.domain.models",),
    }
    for py in (BACKEND_ROOT / "shared").glob("*.py"):
        src = py.read_text(encoding="utf-8-sig")
        hits = [
            n for n in _imported_roots(src)
            if n == "modules" or n.startswith("modules.")
        ]
        if py.name in legacy_orm_imports:
            allowed = legacy_orm_imports[py.name]
            assert hits, f"shared/{py.name} 历史 ORM 引用不应被静默移除"
            assert all(
                any(n.startswith(prefix) for prefix in allowed) for n in hits
            ), f"shared/{py.name} 出现白名单外的反向依赖: {hits}"
        else:
            assert not hits, f"shared/{py.name} 新增反向依赖: {hits}"


def test_no_second_vendor_embedding_request_in_modules():
    """modules/* 中不得出现第二套供应商 Embedding HTTP 请求实现。"""
    hits = []
    for py in (BACKEND_ROOT / "modules").rglob("*.py"):
        if VENDOR_MARKER in py.read_text(encoding="utf-8-sig"):
            hits.append(str(py.relative_to(BACKEND_ROOT)))
    assert hits == []
    assert VENDOR_MARKER in (BACKEND_ROOT / "shared" / "embedding.py").read_text(
        encoding="utf-8-sig"
    )


# ---------- 模拟用户错误码契约与 fail-closed ----------


@pytest.fixture
def mock_client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    db.add(User(id="u_zhangsan", nickname="张三"))
    db.commit()

    def override_get_db():
        yield db

    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client

    db.close()
    engine.dispose()


@pytest.mark.parametrize(
    "method,path,extra",
    [
        ("get", "/api/v1/folders", {}),
        ("get", "/api/v1/search", {"params": {"q": "知识"}}),
        ("post", "/api/v1/agent/ask", {"json": {"question": "知识"}}),
    ],
)
def test_user_id_missing_returns_422(mock_client, method, path, extra):
    """缺失 user_id -> 422，不得静默退回默认用户。"""
    resp = mock_client.request(method, path, **extra)
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "method,path,extra",
    [
        ("get", "/api/v1/folders", {}),
        ("get", "/api/v1/search", {"params": {"q": "知识"}}),
        ("post", "/api/v1/agent/ask", {"json": {"question": "知识"}}),
    ],
)
def test_user_id_invalid_format_returns_400(mock_client, method, path, extra):
    """格式错误的 user_id -> 400，detail 保持契约文案。"""
    kwargs = dict(extra)
    params = dict(kwargs.get("params", {}))
    params["user_id"] = "invalid-id"
    kwargs["params"] = params
    resp = mock_client.request(method, path, **kwargs)
    assert resp.status_code == 400
    assert resp.json()["detail"] == "用户 ID 格式无效"


@pytest.mark.parametrize(
    "method,path,extra",
    [
        ("get", "/api/v1/folders", {}),
        ("get", "/api/v1/search", {"params": {"q": "知识"}}),
        ("post", "/api/v1/agent/ask", {"json": {"question": "知识"}}),
    ],
)
def test_user_id_nonexistent_returns_404(mock_client, method, path, extra):
    """格式合法但数据库中不存在的用户 -> 404，detail 保持契约文案。"""
    kwargs = dict(extra)
    params = dict(kwargs.get("params", {}))
    params["user_id"] = "u_nobody"
    kwargs["params"] = params
    resp = mock_client.request(method, path, **kwargs)
    assert resp.status_code == 404
    assert resp.json()["detail"] == "用户不存在"


@pytest.mark.parametrize("bad_id", [None, "", "   ", "zhangsan", "u_", 123])
def test_require_user_id_fail_closed(bad_id):
    """服务层守卫拒绝缺失/非法 user_id，绝不退化为无范围查询。"""
    with pytest.raises(UserScopeRequiredError):
        require_user_id(bad_id)
    with pytest.raises(UserScopeRequiredError):
        visible_document_condition(bad_id)


def test_empty_query_short_circuit_preserves_fail_closed():
    """空查询短路保留，但 fail-closed 守卫在短路之前生效。"""
    with pytest.raises(UserScopeRequiredError):
        asyncio.run(search(db=None, query="", user_id=None))

    result = asyncio.run(search(db=None, query="   ", user_id="u_zhangsan"))
    assert result == {"query": "   ", "keywords": [], "results": []}


# ---------- 路由汇总冻结 ----------


def test_api_router_aggregation_freeze():
    """api/router.py 只做五个域 router 汇总，路由清单与冻结快照一致。"""
    src = inspect.getsource(api_router_module)
    for forbidden in ("BaseModel", "Depends(", "Query(", "db.query", "HTTPException"):
        assert forbidden not in src
    for name in (
        "ingest_router", "retrieve_router", "agent_router",
        "manage_router", "mistake_router",
    ):
        assert name in src and hasattr(api_router_module, name)

    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    with TestClient(app):
        spec = app.openapi()
    actual = {
        path: {m.upper() for m in ops}
        for path, ops in spec["paths"].items()
    }
    assert actual == EXPECTED_ROUTES
