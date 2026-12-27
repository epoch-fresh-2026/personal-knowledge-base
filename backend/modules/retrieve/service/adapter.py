"""检索域对外适配层（Phase 5：明确 Agent <- Retrieve 接口边界）。

- Agent 服务只依赖形如 (query: str, top_k: int) -> dict 的检索适配器契约，
  不接触 DB、可见性条件或检索模块私有函数/闭包；
- 适配器由组合根（agent controller）调用本工厂创建，负责注入当前用户上下文；
- 默认调用 search_typed 并将 SearchResponse 序列化为 to_dict()；
  可选 search_fn 用于组合根/测试注入等价检索入口（兼容返回 dict 的既有守卫用例）。
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.orm import Session

from modules.retrieve.contracts import SearchResponse
from modules.retrieve.service.search import search_typed


RetrievalResult = dict[str, Any]
RetrievalAdapter = Callable[[str, int], Awaitable[RetrievalResult]]
SearchFn = Callable[..., Any]


def build_retrieve_adapter(
    db: Session,
    user_id: str,
    *,
    search_fn: SearchFn | None = None,
) -> RetrievalAdapter:
    """构造绑定当前用户上下文的检索适配器，供 Agent 各轮检索复用。"""

    invoke = search_fn if search_fn is not None else search_typed

    async def _adapter(query: str, top_k: int) -> RetrievalResult:
        # 所有检索轮次（原始问题/改写/二次检索）共用同一用户上下文，
        # 确保任一 Agent 步骤都无法绕过可见范围。
        response = invoke(db, query, user_id=user_id, top_k=top_k)
        if inspect.isawaitable(response):
            response = await response
        if isinstance(response, SearchResponse):
            return response.to_dict()
        return response

    return _adapter
