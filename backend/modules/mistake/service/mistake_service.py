"""错题领域服务（Phase 6 分层下沉）。

承载错题 CRUD、复习状态流转、复习记录写入与事务回滚；
不依赖 FastAPI / HTTP 层，领域错误以 MistakeServiceError 表达，
由 controller 统一映射为既有 {"message": ...} 响应契约。
"""

from datetime import datetime
from uuid import uuid4

from sqlalchemy.orm import Session

from modules.mistake.domain.models import Mistake, MistakeReviewRecord

VALID_STATUSES = ("pending", "reviewing", "mastered")


class MistakeServiceError(ValueError):
    """错题领域错误：message 与既有接口错误文案保持一致。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _commit(db: Session) -> None:
    """写事务统一提交边界：提交失败时回滚，避免 Session 停留在失败事务状态。"""
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


def _validate_status(status: str | None) -> None:
    if status not in VALID_STATUSES:
        raise MistakeServiceError("无效的复习状态")


def _find_owned_mistake(
    db: Session,
    mistake_id: str,
    user_id: str,
) -> Mistake:
    """按 ID + 所有者查询，越权或不存在统一为「未找到错题」。"""
    mistake = (
        db.query(Mistake)
        .filter(
            Mistake.id == mistake_id,
            Mistake.user_id == user_id,
        )
        .first()
    )
    if mistake is None:
        raise MistakeServiceError("未找到错题")
    return mistake


def create_mistake(
    db: Session,
    user_id: str,
    *,
    question: str,
    correct_answer: str = "",
    wrong_answer: str = "",
    error_reason: str = "",
    knowledge_points: str = "",
) -> dict:
    """新增一道错题，初始状态 pending、复习次数 0。"""
    mistake = Mistake(
        id=str(uuid4()),
        user_id=user_id,
        question=question,
        correct_answer=correct_answer,
        wrong_answer=wrong_answer,
        error_reason=error_reason,
        knowledge_points=knowledge_points,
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


def list_mistakes(
    db: Session,
    user_id: str,
    status: str | None = None,
) -> list[dict]:
    """列出当前用户的错题，按创建时间倒序；可选状态筛选。"""
    mistakes_query = db.query(Mistake).filter(
        Mistake.user_id == user_id
    )

    if status:
        _validate_status(status)
        mistakes_query = mistakes_query.filter(Mistake.status == status)

    mistakes = mistakes_query.order_by(Mistake.created_at.desc()).all()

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


def update_mistake(
    db: Session,
    user_id: str,
    mistake_id: str,
    *,
    question: str,
    correct_answer: str = "",
    wrong_answer: str = "",
    error_reason: str = "",
    knowledge_points: str = "",
) -> dict:
    """更新本人错题内容，不改动状态与复习统计。"""
    mistake = _find_owned_mistake(db, mistake_id, user_id)

    mistake.question = question
    mistake.correct_answer = correct_answer
    mistake.wrong_answer = wrong_answer
    mistake.error_reason = error_reason
    mistake.knowledge_points = knowledge_points

    _commit(db)
    db.refresh(mistake)

    return {
        "id": mistake.id,
        "message": "错题更新成功",
    }


def delete_mistake(
    db: Session,
    user_id: str,
    mistake_id: str,
) -> dict:
    """删除本人错题；ORM cascade 同步删除复习记录。"""
    mistake = _find_owned_mistake(db, mistake_id, user_id)

    db.delete(mistake)
    _commit(db)

    return {
        "id": mistake_id,
        "message": "错题删除成功",
    }


def update_mistake_status(
    db: Session,
    user_id: str,
    mistake_id: str,
    status: str,
) -> dict:
    """仅更新复习状态，不写复习记录、不增加复习次数。"""
    _validate_status(status)
    mistake = _find_owned_mistake(db, mistake_id, user_id)

    mistake.status = status

    _commit(db)
    db.refresh(mistake)

    return {
        "id": mistake.id,
        "status": mistake.status,
        "message": "复习状态更新成功",
    }


def complete_mistake_review(
    db: Session,
    user_id: str,
    mistake_id: str,
    status: str,
) -> dict:
    """完成一次复习：更新状态/累计次数/最近时间并新增独立复习记录，单事务提交。"""
    _validate_status(status)
    mistake = _find_owned_mistake(db, mistake_id, user_id)

    # 统一记录本次复习时间
    reviewed_at = datetime.utcnow()

    mistake.status = status
    mistake.review_count = (mistake.review_count or 0) + 1
    mistake.last_reviewed_at = reviewed_at

    review_record = MistakeReviewRecord(
        id=str(uuid4()),
        mistake_id=mistake.id,
        user_id=user_id,
        status=status,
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
