"""Retrieve Tool：Agent 侧消费检索能力的稳定边界（Phase 5 强契约）。

约定（消费方定义的协议，不反向依赖 modules.retrieve 实现）：
- retrieve_func(query, top_k) 返回可等待的检索响应字典；
- 响应契约：{"query": str, "keywords": list[str],
             "results": list[{"chunk_id", "document_id", "content",
                              "chunk_index", "semantic_score",
                              "keyword_score", "retrieval_score"}]}；
- 该契约由 modules.retrieve.contracts.SearchResponse.to_dict() 产生，
  由 modules.retrieve.service.adapter.build_retrieve_adapter 注入。
"""

import inspect
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class RetrievalAdapter(Protocol):
    """Agent 对检索能力的唯一接口要求。"""

    async def __call__(self, query: str, top_k: int) -> dict[str, Any]: ...


async def retrieve(
    query: str,
    top_k: int,
    retrieve_func: Callable[[str, int], Any] | RetrievalAdapter,
) -> dict[str, Any]:
    """
    Retrieve Tool：
    通过注入的接口调用检索能力。

    同时兼容同步和异步检索函数。
    """

    result = retrieve_func(query, top_k)

    if inspect.isawaitable(result):
        result = await result

    return result
