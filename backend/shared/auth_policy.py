"""真实鉴权双轨过渡契约与最小钩子（Phase 7）。

约束：
- 只提供策略判定、白名单与结构化审计事件，不签发/解析 JWT，不引入新依赖；
- 默认 AUTH_MODE=mock，get_current_user 与 39 条冻结路由行为完全不变；
- 不 import 任何 modules.*，用户存在性通过 shared.model_registry 解析；
- 审计日志严禁记录原始 Token、密钥或请求体。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Literal

from fastapi import HTTPException

from shared.config import AUTH_MODE
from shared.model_registry import get_model

AuthMode = Literal["mock", "dual", "jwt"]
VALID_AUTH_MODES = frozenset(("mock", "dual", "jwt"))
TokenVerifier = Callable[[str], dict[str, Any]]

AUDIT_LOGGER_NAME = "pkb.auth"
_audit_logger = logging.getLogger(AUDIT_LOGGER_NAME)
_USER_ID_PATTERN = re.compile(r"^u_[A-Za-z0-9_]{1,64}$")

# 39 条冻结路由中的公开只读白名单：不接受当前用户身份，且强制公开/未删除过滤。
PUBLIC_READONLY_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/v1/tags"),
        ("GET", "/api/v1/square/folders/{folder_id}/docs"),
        ("GET", "/api/v1/users/{author_id}/docs"),
    }
)


class AuthPolicyError(ValueError):
    """鉴权策略配置或契约错误。"""


@dataclass(frozen=True)
class AuthDecision:
    """一次鉴权判定的最小结构化结果。"""

    mode: AuthMode
    principal_id: str | None
    source: Literal["mock", "jwt", "public"]
    event: str
    detail: str = ""


def resolve_auth_mode(mode: str | None = None) -> AuthMode:
    """解析并校验 Feature Flag；非法值 fail-fast。"""
    value = (AUTH_MODE if mode is None else str(mode)).strip().lower()
    if value not in VALID_AUTH_MODES:
        raise AuthPolicyError(
            f"无效的 AUTH_MODE：{value}（允许 mock / dual / jwt）"
        )
    return value  # type: ignore[return-value]


def is_public_readonly_route(method: str, path: str) -> bool:
    """判断是否为公开只读白名单路由。"""
    return (method.upper(), path) in PUBLIC_READONLY_ROUTES


def extract_bearer_token(authorization: str | None) -> str | None:
    """仅识别标准 Authorization: Bearer <token>；格式不符返回 None。"""
    if not authorization:
        return None
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def audit_auth_event(decision: AuthDecision, *, path: str | None = None) -> None:
    """输出结构化审计事件；不记录原始 Token。"""
    _audit_logger.info(
        "auth_event mode=%s source=%s principal=%s event=%s path=%s detail=%s",
        decision.mode,
        decision.source,
        decision.principal_id,
        decision.event,
        path or "-",
        decision.detail,
    )


def _validate_principal(db: Any, principal_id: str) -> str:
    """校验 Token 映射出的主体 ID 形态及用户当前有效性。"""
    if not isinstance(principal_id, str) or not _USER_ID_PATTERN.match(principal_id):
        raise HTTPException(status_code=401, detail="身份凭证无效")
    if db is not None:
        User = get_model("User")
        if db.query(User).filter(User.id == principal_id).first() is None:
            raise HTTPException(status_code=401, detail="身份凭证对应的用户不存在或已失效")
    return principal_id


def evaluate_auth_context(
    *,
    mode: str | None = None,
    query_user_id: str | None,
    authorization: str | None,
    db: Any = None,
    token_verifier: TokenVerifier | None = None,
    path: str | None = None,
) -> AuthDecision:
    """双轨判定钩子，供后续新依赖注入调用；当前不改动既有 get_current_user。

    - mock：仅记录模拟用户事件，由既有 get_current_user 保持 422/400/404 语义；
    - dual：优先 Bearer Token，校验失败返回 401；无 Token 时回退模拟 user_id；
    - jwt：必须有有效 Bearer Token，禁止模拟 user_id 旁路。
    """
    current_mode = resolve_auth_mode(mode)
    token = extract_bearer_token(authorization)

    if current_mode == "mock":
        decision = AuthDecision(
            mode=current_mode,
            principal_id=query_user_id,
            source="mock",
            event="auth.mock_used",
        )
        audit_auth_event(decision, path=path)
        return decision

    if token is not None:
        if token_verifier is None:
            audit_auth_event(
                AuthDecision(
                    mode=current_mode,
                    principal_id=None,
                    source="jwt",
                    event="auth.jwt_rejected",
                    detail="未配置 Token 校验器",
                ),
                path=path,
            )
            raise HTTPException(status_code=401, detail="未配置真实鉴权校验器")

        try:
            claims = token_verifier(token)
        except Exception as e:
            audit_auth_event(
                AuthDecision(
                    mode=current_mode,
                    principal_id=None,
                    source="jwt",
                    event="auth.jwt_rejected",
                    detail="Token 校验失败",
                ),
                path=path,
            )
            raise HTTPException(status_code=401, detail="身份凭证无效或已过期") from e

        if not isinstance(claims, dict) or not claims.get("sub"):
            audit_auth_event(
                AuthDecision(
                    mode=current_mode,
                    principal_id=None,
                    source="jwt",
                    event="auth.jwt_rejected",
                    detail="Token 缺少 sub",
                ),
                path=path,
            )
            raise HTTPException(status_code=401, detail="身份凭证无效或已过期")

        principal = _validate_principal(db, claims["sub"])
        decision = AuthDecision(
            mode=current_mode,
            principal_id=principal,
            source="jwt",
            event="auth.jwt_accepted",
        )
        audit_auth_event(decision, path=path)
        return decision

    if current_mode == "dual":
        if not query_user_id:
            audit_auth_event(
                AuthDecision(
                    mode=current_mode,
                    principal_id=None,
                    source="mock",
                    event="auth.mock_missing",
                    detail="dual 模式缺少回退身份",
                ),
                path=path,
            )
            raise HTTPException(status_code=401, detail="未提供有效身份凭证")
        decision = AuthDecision(
            mode=current_mode,
            principal_id=query_user_id,
            source="mock",
            event="auth.mock_fallback",
        )
        audit_auth_event(decision, path=path)
        return decision

    audit_auth_event(
        AuthDecision(
            mode=current_mode,
            principal_id=None,
            source="jwt",
            event="auth.jwt_missing",
            detail="jwt 模式禁止模拟用户回退",
        ),
        path=path,
    )
    raise HTTPException(status_code=401, detail="未提供有效身份凭证")
