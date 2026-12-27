"""Phase 6：mistake 领域下沉与前端去硬编码的离线契约测试。

覆盖：
- mistake_service CRUD / 状态流转 / 复习记录写入与单事务回滚；
- 用户隔离、无效状态领域错误与 HTTP 错误文案兼容；
- Router 薄层守卫（不直接持有 ORM/UUID/datetime）与 39 条路由冻结；
- 前端源码无可执行 localhost:8000 硬编码、基址解析导出存在。

全部使用内存 SQLite 与 monkeypatch，不触碰真实 backend/pkb.db 与外网。
"""

import ast
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.router import api_router
from modules.ingest.domain.models import User
from modules.mistake.controller import router as mistake_router
from modules.mistake.domain.models import Mistake, MistakeReviewRecord
from modules.mistake.service import mistake_service
from shared.db import Base, get_db
from test_issue54_structure import EXPECTED_ROUTES

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_ROOT = BACKEND_ROOT.parent / "frontend"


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


# ==================== Service 层行为 ====================

def test_service_create_list_and_status_filter(ctx):
    """创建错题初始字段正确，列表仅返回本人数据且支持状态筛选。"""
    _, db = ctx
    created = mistake_service.create_mistake(
        db, "u_a",
        question="什么是缓存？", correct_answer="高速存储",
        wrong_answer="磁盘", error_reason="概念混淆", knowledge_points="缓存",
    )
    assert set(created) == {"id", "message"}
    assert created["message"] == "错题添加成功"
    other = mistake_service.create_mistake(db, "u_b", question="乙的题目")

    listed = mistake_service.list_mistakes(db, "u_a")
    assert [item["id"] for item in listed] == [created["id"]]
    assert set(listed[0]) == {
        "id", "question", "correct_answer", "wrong_answer", "error_reason",
        "knowledge_points", "status", "review_count", "last_reviewed_at",
        "created_at",
    }
    assert listed[0]["status"] == "pending"
    assert listed[0]["review_count"] == 0
    assert listed[0]["last_reviewed_at"] is None
    assert listed[0]["created_at"] is not None
    assert other["id"] not in {item["id"] for item in listed}

    assert mistake_service.list_mistakes(db, "u_a", "pending")[0]["id"] == created["id"]
    assert mistake_service.list_mistakes(db, "u_a", "mastered") == []


def test_service_update_delete_and_status_transition(ctx):
    """更新与状态流转只作用于本人记录，删除同步级联复习记录。"""
    _, db = ctx
    mid = mistake_service.create_mistake(db, "u_a", question="旧题")["id"]
    updated = mistake_service.update_mistake(
        db, "u_a", mid, question="新题", knowledge_points="网络"
    )
    assert updated == {"id": mid, "message": "错题更新成功"}

    status = mistake_service.update_mistake_status(db, "u_a", mid, "reviewing")
    assert status == {"id": mid, "status": "reviewing", "message": "复习状态更新成功"}
    assert db.query(MistakeReviewRecord).count() == 0

    deleted = mistake_service.delete_mistake(db, "u_a", mid)
    assert deleted == {"id": mid, "message": "错题删除成功"}
    assert db.query(Mistake).count() == 0


def test_service_complete_review_atomic_record_and_fields(ctx):
    """完成复习同步更新状态/次数/时间并新增独立历史记录，字段契约不变。"""
    _, db = ctx
    mid = mistake_service.create_mistake(db, "u_a", question="复习题")["id"]
    first = mistake_service.complete_mistake_review(db, "u_a", mid, "reviewing")
    assert set(first) == {
        "id", "status", "review_count", "last_reviewed_at",
        "review_record_id", "message",
    }
    assert first["id"] == mid
    assert first["status"] == "reviewing"
    assert first["review_count"] == 1
    assert first["last_reviewed_at"] is not None
    assert first["message"] == "复习记录成功"

    second = mistake_service.complete_mistake_review(db, "u_a", mid, "mastered")
    assert second["review_count"] == 2
    assert second["status"] == "mastered"
    records = db.query(MistakeReviewRecord).filter(
        MistakeReviewRecord.mistake_id == mid
    ).all()
    assert len(records) == 2
    assert {r.id for r in records} == {first["review_record_id"], second["review_record_id"]}
    assert {r.status for r in records} == {"reviewing", "mastered"}


def test_service_ownership_isolation(ctx):
    """跨用户访问一律视为未找到，所有写操作不产生越权副作用。"""
    _, db = ctx
    mid = mistake_service.create_mistake(db, "u_a", question="甲的题")["id"]

    for action in (
        lambda: mistake_service.update_mistake(db, "u_b", mid, question="篡改"),
        lambda: mistake_service.delete_mistake(db, "u_b", mid),
        lambda: mistake_service.update_mistake_status(db, "u_b", mid, "mastered"),
        lambda: mistake_service.complete_mistake_review(db, "u_b", mid, "mastered"),
    ):
        with pytest.raises(mistake_service.MistakeServiceError, match="未找到错题"):
            action()

    item = db.query(Mistake).filter(Mistake.id == mid).one()
    assert item.user_id == "u_a"
    assert item.question == "甲的题"
    assert item.status == "pending"
    assert item.review_count == 0
    assert db.query(MistakeReviewRecord).count() == 0


@pytest.mark.parametrize("status", ["done", "PENDING"])
def test_service_invalid_status_fail_fast(ctx, status):
    """非法只读状态在列表筛选、状态更新、复习完成时统一报「无效的复习状态」。"""
    _, db = ctx
    mid = mistake_service.create_mistake(db, "u_a", question="题")["id"]
    for action in (
        lambda: mistake_service.list_mistakes(db, "u_a", status),
        lambda: mistake_service.update_mistake_status(db, "u_a", mid, status),
        lambda: mistake_service.complete_mistake_review(db, "u_a", mid, status),
    ):
        with pytest.raises(mistake_service.MistakeServiceError, match="无效的复习状态"):
            action()


@pytest.mark.parametrize("status", ["", None])
def test_service_missing_status_rejected_on_write(ctx, status):
    """状态更新与复习完成不接受空状态；列表筛选中空状态等价于不筛选。"""
    _, db = ctx
    mid = mistake_service.create_mistake(db, "u_a", question="题")["id"]
    assert len(mistake_service.list_mistakes(db, "u_a", status)) == 1
    for action in (
        lambda: mistake_service.update_mistake_status(db, "u_a", mid, status),
        lambda: mistake_service.complete_mistake_review(db, "u_a", mid, status),
    ):
        with pytest.raises(mistake_service.MistakeServiceError, match="无效的复习状态"):
            action()


@pytest.mark.parametrize("operation", ["create", "update", "delete", "status", "review"])
def test_service_commit_failure_rolls_back(ctx, monkeypatch, operation):
    """所有写事务提交失败均 rollback，Session 保持可用且数据不落库。"""
    _, db = ctx
    mid = mistake_service.create_mistake(db, "u_a", question="原始题")["id"]
    def failing_commit():
        raise RuntimeError("模拟提交失败")

    monkeypatch.setattr(db, "commit", failing_commit)

    actions = {
        "create": lambda: mistake_service.create_mistake(db, "u_a", question="新题"),
        "update": lambda: mistake_service.update_mistake(db, "u_a", mid, question="篡改"),
        "delete": lambda: mistake_service.delete_mistake(db, "u_a", mid),
        "status": lambda: mistake_service.update_mistake_status(db, "u_a", mid, "mastered"),
        "review": lambda: mistake_service.complete_mistake_review(db, "u_a", mid, "reviewing"),
    }
    with pytest.raises(RuntimeError, match="模拟提交失败"):
        actions[operation]()

    items = db.query(Mistake).all()
    assert len(items) == 1
    assert items[0].question == "原始题"
    assert items[0].status == "pending"
    assert items[0].review_count == 0
    assert db.query(MistakeReviewRecord).count() == 0


# ==================== HTTP 契约兼容 ====================

def test_http_contract_messages_and_codes_unchanged(ctx):
    """HTTP 层保持既有 200 + message 业务响应与 400/404 用户错误语义。"""
    client, _ = ctx
    created = client.post(
        "/api/v1/mistakes",
        params={"user_id": "u_a"},
        json={"question": "HTTP 题"},
    )
    assert created.status_code == 200
    mid = created.json()["id"]
    assert created.json()["message"] == "错题添加成功"

    assert client.get("/api/v1/mistakes", params={"user_id": "u_a", "status": "bad"}).json() == {
        "message": "无效的复习状态"
    }
    assert client.put(
        f"/api/v1/mistakes/{mid}",
        params={"user_id": "u_b"},
        json={"question": "越权"},
    ).json() == {"message": "未找到错题"}
    assert client.patch(
        f"/api/v1/mistakes/{mid}/status",
        params={"user_id": "u_a"},
        json={"status": "invalid"},
    ).json() == {"message": "无效的复习状态"}
    assert client.post(
        f"/api/v1/mistakes/{mid}/review",
        params={"user_id": "u_a"},
        json={"status": "reviewing"},
    ).json()["message"] == "复习记录成功"
    assert client.delete(
        f"/api/v1/mistakes/{mid}",
        params={"user_id": "u_a"},
    ).json() == {"id": mid, "message": "错题删除成功"}

    assert client.post("/api/v1/mistakes", json={"question": "缺用户"}).status_code == 422
    assert client.post(
        "/api/v1/mistakes", params={"user_id": "u_missing"}, json={"question": "不存在"}
    ).status_code == 404
    assert client.get(
        "/api/v1/mistakes/analytics/trends",
        params={"user_id": "u_a", "granularity": "month"},
    ).status_code == 400


def test_route_freeze_and_router_thin_layer():
    """39 条路由冻结不变；mistake router 不直接持有 ORM/时间/UUID 实现。"""
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    actual = {
        path: {method.upper() for method in ops}
        for path, ops in app.openapi()["paths"].items()
    }
    assert actual == EXPECTED_ROUTES

    src = Path(mistake_router.__file__).read_text(encoding="utf-8-sig")
    tree = ast.parse(src)
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
    assert "mistake_service" in imported and "modules.mistake.service" in imported
    assert "modules.mistake.domain.models" not in imported
    assert "Mistake" not in imported
    assert "MistakeReviewRecord" not in imported
    assert "uuid4" not in imported
    assert "datetime" not in imported


# ==================== 前端去硬编码守卫 ====================

def test_frontend_has_no_hardcoded_backend_origin():
    """前端源码无可执行 localhost:8000 硬编码，且导出统一基址解析能力。"""
    src_files = [p for p in (FRONTEND_ROOT / "src").rglob("*") if p.is_file()]
    assert src_files
    for py in src_files:
        if py.suffix not in (".ts", ".tsx", ".css"):
            continue
        assert "localhost:8000" not in py.read_text(encoding="utf-8"), (
            f"{py.name} 存在硬编码后端地址"
        )

    api_src = (FRONTEND_ROOT / "src" / "api.ts").read_text(encoding="utf-8")
    assert "VITE_API_BASE_URL" in api_src
    assert "VITE_STATIC_BASE_URL" in api_src
    assert "export const resolveMediaUrl" in api_src
    assert "export const extractApiError" in api_src
