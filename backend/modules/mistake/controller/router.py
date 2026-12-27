"""错题域 HTTP 路由（Issue #54 拆分，Issue #53 隔离，Phase 6 分层下沉）。

Router 仅负责：
- 参数注入（当前模拟用户、请求体、Query）与 HTTPException 映射；
- 调用 mistake_service / 统计服务，并将领域错误映射为既有 {"message": ...} 响应。

所有路径、状态码、响应字段与错误文案与下沉前完全一致。
"""

from fastapi import APIRouter, Depends, Query, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from shared.db import get_db
from shared.user_context import get_current_user
from modules.ingest.domain.models import User
from modules.mistake.service import mistake_service
from modules.mistake.service.recommendation_service import (
    get_review_recommendations
)
from modules.mistake.service.knowledge_point_service import (
    get_knowledge_point_statistics
)
from modules.mistake.service.analytics_service import (
    get_learning_overview,
    get_learning_trends,
)


router = APIRouter(prefix="/mistakes", tags=["mistakes"])


def _call_service(fn, *args, **kwargs):
    """统一将错题领域错误映射为既有业务响应（HTTP 200 + message）。"""
    try:
        return fn(*args, **kwargs)
    except mistake_service.MistakeServiceError as exc:
        return {"message": exc.message}


# ==================== 请求数据模型 ====================

class MistakeCreate(BaseModel):
    question: str
    correct_answer: str = ""
    wrong_answer: str = ""
    error_reason: str = ""
    knowledge_points: str = ""


class MistakeUpdate(BaseModel):
    question: str
    correct_answer: str = ""
    wrong_answer: str = ""
    error_reason: str = ""
    knowledge_points: str = ""


class MistakeReviewComplete(BaseModel):
    status: str = "reviewing"


class MistakeStatusUpdate(BaseModel):
    status: str


# ==================== 错题管理 ====================

@router.post("")
def create_mistake(
    req: MistakeCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call_service(
        mistake_service.create_mistake,
        db,
        current_user.id,
        question=req.question,
        correct_answer=req.correct_answer,
        wrong_answer=req.wrong_answer,
        error_reason=req.error_reason,
        knowledge_points=req.knowledge_points,
    )


@router.get("")
def list_mistakes(
    current_user: User = Depends(get_current_user),
    status: str = Query(None),
    db: Session = Depends(get_db),
):
    return _call_service(
        mistake_service.list_mistakes,
        db,
        current_user.id,
        status,
    )


@router.put("/{mistake_id}")
def update_mistake(
    mistake_id: str,
    req: MistakeUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call_service(
        mistake_service.update_mistake,
        db,
        current_user.id,
        mistake_id,
        question=req.question,
        correct_answer=req.correct_answer,
        wrong_answer=req.wrong_answer,
        error_reason=req.error_reason,
        knowledge_points=req.knowledge_points,
    )


@router.delete("/{mistake_id}")
def delete_mistake(
    mistake_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call_service(
        mistake_service.delete_mistake,
        db,
        current_user.id,
        mistake_id,
    )


# ==================== 复习状态管理 ====================

@router.patch("/{mistake_id}/status")
def update_mistake_status(
    mistake_id: str,
    req: MistakeStatusUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call_service(
        mistake_service.update_mistake_status,
        db,
        current_user.id,
        mistake_id,
        req.status,
    )


# ==================== 错题复习记录 ====================

@router.post("/{mistake_id}/review")
def complete_mistake_review(
    mistake_id: str,
    req: MistakeReviewComplete,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call_service(
        mistake_service.complete_mistake_review,
        db,
        current_user.id,
        mistake_id,
        req.status,
    )


# ==================== 薄弱知识点分析 ====================

@router.get("/knowledge-points")
def list_knowledge_point_statistics(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    获取当前用户的知识点掌握情况统计。
    """
    return get_knowledge_point_statistics(db, current_user.id)


# ==================== 个性化智能复习建议 ====================

@router.get("/recommendations")
def list_review_recommendations(
    current_user: User = Depends(get_current_user),
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """
    获取当前用户的个性化复习建议。
    """
    return get_review_recommendations(
        db,
        current_user.id,
        limit
    )


# ==================== 学习数据统计与可视化 ====================

@router.get("/analytics/overview")
def learning_analytics_overview(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    获取当前用户的学习数据概览。
    """
    return get_learning_overview(
        db,
        current_user.id,
    )


@router.get("/analytics/trends")
def learning_analytics_trends(
    current_user: User = Depends(get_current_user),
    days: int = Query(30, ge=7, le=365),
    granularity: str = Query("day"),
    db: Session = Depends(get_db),
):
    """
    获取当前用户的每日或每周学习趋势。
    """
    try:
        return get_learning_trends(
            db,
            current_user.id,
            days,
            granularity,
        )

    except ValueError as e:
        raise HTTPException(
            status_code=400,
            detail=str(e),
        )
