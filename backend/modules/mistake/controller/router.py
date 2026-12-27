from uuid import uuid4
from datetime import datetime

from fastapi import APIRouter, Depends, Query, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from shared.db import get_db
from shared.user_context import get_current_user
from modules.ingest.domain.models import User
from modules.mistake.domain.models import Mistake, MistakeReviewRecord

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


def _commit(db: Session) -> None:
    """写事务统一提交边界：提交失败时回滚，避免 Session 停留在失败事务状态。"""
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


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
    mistake = Mistake(
        id=str(uuid4()),
        user_id=current_user.id,
        question=req.question,
        correct_answer=req.correct_answer,
        wrong_answer=req.wrong_answer,
        error_reason=req.error_reason,
        knowledge_points=req.knowledge_points,
        status="pending",
        review_count=0,
        last_reviewed_at=None,
    )

    db.add(mistake)
    _commit(db)
    db.refresh(mistake)

    return {
        "id": mistake.id,
        "message": "错题添加成功",
    }


@router.get("")
def list_mistakes(
    current_user: User = Depends(get_current_user),
    status: str = Query(None),
    db: Session = Depends(get_db),
):
    mistakes_query = db.query(Mistake).filter(
        Mistake.user_id == current_user.id
    )

    if status:
        if status not in ("pending", "reviewing", "mastered"):
            return {"message": "无效的复习状态"}

        mistakes_query = mistakes_query.filter(
            Mistake.status == status
        )

    mistakes = (
        mistakes_query
        .order_by(Mistake.created_at.desc())
        .all()
    )

    return [
        {
            "id": item.id,
            "question": item.question,
            "correct_answer": item.correct_answer,
            "wrong_answer": item.wrong_answer,
            "error_reason": item.error_reason,
            "knowledge_points": item.knowledge_points,
            "status": item.status,
            "review_count": item.review_count,
            "last_reviewed_at": (
                item.last_reviewed_at.isoformat()
                if item.last_reviewed_at else None
            ),
            "created_at": (
                item.created_at.isoformat()
                if item.created_at else None
            ),
        }
        for item in mistakes
    ]


@router.put("/{mistake_id}")
def update_mistake(
    mistake_id: str,
    req: MistakeUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    mistake = (
        db.query(Mistake)
        .filter(
            Mistake.id == mistake_id,
            Mistake.user_id == current_user.id,
        )
        .first()
    )

    if mistake is None:
        return {"message": "未找到错题"}

    mistake.question = req.question
    mistake.correct_answer = req.correct_answer
    mistake.wrong_answer = req.wrong_answer
    mistake.error_reason = req.error_reason
    mistake.knowledge_points = req.knowledge_points

    _commit(db)
    db.refresh(mistake)

    return {
        "id": mistake.id,
        "message": "错题更新成功",
    }


@router.delete("/{mistake_id}")
def delete_mistake(
    mistake_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    mistake = (
        db.query(Mistake)
        .filter(
            Mistake.id == mistake_id,
            Mistake.user_id == current_user.id,
        )
        .first()
    )

    if mistake is None:
        return {"message": "未找到错题"}

    db.delete(mistake)
    _commit(db)

    return {
        "id": mistake_id,
        "message": "错题删除成功",
    }


# ==================== 复习状态管理 ====================

@router.patch("/{mistake_id}/status")
def update_mistake_status(
    mistake_id: str,
    req: MistakeStatusUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if req.status not in ("pending", "reviewing", "mastered"):
        return {"message": "无效的复习状态"}

    mistake = (
        db.query(Mistake)
        .filter(
            Mistake.id == mistake_id,
            Mistake.user_id == current_user.id,
        )
        .first()
    )

    if mistake is None:
        return {"message": "未找到错题"}

    mistake.status = req.status

    _commit(db)
    db.refresh(mistake)

    return {
        "id": mistake.id,
        "status": mistake.status,
        "message": "复习状态更新成功",
    }


# ==================== 错题复习记录 ====================

@router.post("/{mistake_id}/review")
def complete_mistake_review(
    mistake_id: str,
    req: MistakeReviewComplete,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if req.status not in ("pending", "reviewing", "mastered"):
        return {"message": "无效的复习状态"}

    mistake = (
        db.query(Mistake)
        .filter(
            Mistake.id == mistake_id,
            Mistake.user_id == current_user.id,
        )
        .first()
    )

    if mistake is None:
        return {"message": "未找到错题"}

    # 统一记录本次复习时间
    reviewed_at = datetime.utcnow()

    # 更新原有错题数据
    mistake.status = req.status
    mistake.review_count = (mistake.review_count or 0) + 1
    mistake.last_reviewed_at = reviewed_at

    # 新增一条独立复习历史
    review_record = MistakeReviewRecord(
        id=str(uuid4()),
        mistake_id=mistake.id,
        user_id=current_user.id,
        status=req.status,
        reviewed_at=reviewed_at,
    )

    db.add(review_record)

    # 两项修改在同一个事务中提交
    _commit(db)
    db.refresh(mistake)

    return {
        "id": mistake.id,
        "status": mistake.status,
        "review_count": mistake.review_count,
        "last_reviewed_at": (
            mistake.last_reviewed_at.isoformat()
            if mistake.last_reviewed_at else None
        ),
        "review_record_id": review_record.id,
        "message": "复习记录成功",
    }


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