"""Embedding 供应商调用的唯一入口（Phase 1 底座收敛）。

约束：
- 仅依赖 shared.config，不 import 任何 modules.*，避免新增反向依赖；
- get_embedding(text) 的调用签名与返回结构保持不变（list[float]，1024 维）；
- 仅对瞬时故障（网络超时/传输异常、HTTP 429/5xx）做可控退避重试；
- 参数错误、鉴权错误、响应格式/维度/数值错误一律 fail-fast，不重试；
- 供应商请求与响应异常统一收敛为 EmbeddingError（RuntimeError 子类，兼容既有捕获）。
"""

import asyncio
import math

import httpx

from shared.config import (
    EMBEDDING_API_KEY,
    EMBEDDING_BASE_URL,
    EMBEDDING_BATCH_CONCURRENCY,
    EMBEDDING_BATCH_MIN_INTERVAL,
    EMBEDDING_MAX_ATTEMPTS,
    EMBEDDING_MODEL,
    EMBEDDING_RETRY_BACKOFF,
    EMBEDDING_TIMEOUT,
)

# 单一向量维度常量，供请求参数与响应校验共用
EMBEDDING_DIM = 1024


class EmbeddingError(RuntimeError):
    """Embedding 请求或响应失败的统一错误类型。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        attempts: int = 1,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.attempts = attempts


def _is_retryable_status(status_code) -> bool:
    """仅 429 与 5xx 属于可重试的服务端瞬时错误。"""
    return status_code == 429 or (
        isinstance(status_code, int) and 500 <= status_code < 600
    )


def _error_detail(response) -> str:
    try:
        return response.json()
    except (ValueError, AttributeError):
        return getattr(response, "text", "")


def _is_finite_number(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_embedding_vector(
    vector,
    *,
    expected_dim: int | None = EMBEDDING_DIM,
) -> list[float]:
    """校验向量结构、维度与有限数值；不通过时抛出统一 EmbeddingError。

    expected_dim=None 时只校验数值有限性，供检索侧兼容测试用低维向量。
    """
    if not isinstance(vector, (list, tuple)):
        raise EmbeddingError("Embedding 向量格式不正确")
    if expected_dim is not None and len(vector) != expected_dim:
        raise EmbeddingError(
            f"Embedding 向量维度不正确，预期为 {expected_dim}，实际 {len(vector)}"
        )
    if any(not _is_finite_number(value) for value in vector):
        raise EmbeddingError("Embedding 向量包含无效数值")
    return [float(value) for value in vector]


def _parse_vector(response, *, attempts: int) -> list[float]:
    """解析并校验供应商响应：结构、维度、有限数值，任一不通过即 fail-fast。"""
    try:
        result = response.json()
        vector = result["output"]["embeddings"][0]["embedding"]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise EmbeddingError(
            "Embedding API 返回的数据格式不正确",
            attempts=attempts,
        ) from e

    if not isinstance(vector, list) or len(vector) != EMBEDDING_DIM:
        raise EmbeddingError(
            f"Embedding API 返回的向量维度不正确，预期为 {EMBEDDING_DIM}",
            attempts=attempts,
        )

    if any(not _is_finite_number(value) for value in vector):
        raise EmbeddingError(
            "Embedding API 返回的向量包含无效数值",
            attempts=attempts,
        )

    return [float(value) for value in vector]


def _build_request(text: str) -> tuple[str, dict[str, str], dict]:
    base_url = EMBEDDING_BASE_URL.removesuffix(
        "/compatible-mode/v1"
    ).rstrip("/")

    url = (
        f"{base_url}/api/v1/services/"
        "embeddings/text-embedding/text-embedding"
    )

    headers = {
        "Authorization": f"Bearer {EMBEDDING_API_KEY}",
        "Content-Type": "application/json",
    }

    data = {
        "model": EMBEDDING_MODEL,
        "input": text,
        "parameters": {
            "dimension": EMBEDDING_DIM
        },
    }

    return url, headers, data


async def get_embedding(text: str) -> list[float]:
    """调用阿里云百炼 Embedding API，将文本转换为向量。

    可配置项（模块级常量，支持测试 monkeypatch 或由 shared.config 环境变量注入）：
    - EMBEDDING_TIMEOUT：单次请求超时秒数，默认 60.0；
    - EMBEDDING_MAX_ATTEMPTS：最大尝试次数（含首次），默认 3；
    - EMBEDDING_RETRY_BACKOFF：退避基数秒数，默认 0.2（指数退避）。
    """
    if not EMBEDDING_API_KEY:
        raise ValueError(
            "未配置 EMBEDDING_API_KEY，请检查 backend/.env 文件"
        )

    if not text or not text.strip():
        raise ValueError("待向量化的文本不能为空")

    url, headers, data = _build_request(text)
    max_attempts = max(1, int(EMBEDDING_MAX_ATTEMPTS))

    for attempt in range(1, max_attempts + 1):
        try:
            async with httpx.AsyncClient(timeout=EMBEDDING_TIMEOUT) as client:
                response = await client.post(
                    url,
                    headers=headers,
                    json=data,
                )
        except httpx.TransportError as e:
            if attempt < max_attempts:
                await asyncio.sleep(
                    EMBEDDING_RETRY_BACKOFF * (2 ** (attempt - 1))
                )
                continue
            raise EmbeddingError(
                f"Embedding API 请求失败（网络异常）：{e}",
                attempts=attempt,
            ) from e

        if not response.is_success:
            status_code = getattr(response, "status_code", None)
            if _is_retryable_status(status_code) and attempt < max_attempts:
                await asyncio.sleep(
                    EMBEDDING_RETRY_BACKOFF * (2 ** (attempt - 1))
                )
                continue
            raise EmbeddingError(
                f"Embedding API 请求失败（HTTP {status_code}）："
                f"{_error_detail(response)}",
                status_code=status_code if isinstance(status_code, int) else None,
                attempts=attempt,
            )

        return _parse_vector(response, attempts=attempt)

    raise EmbeddingError("Embedding API 请求失败", attempts=max_attempts)


async def batch_get_embeddings(
    texts: list[str],
    *,
    concurrency: int | None = None,
    min_interval: float | None = None,
) -> list[list[float]]:
    """批量文本向量化：复用唯一 get_embedding，严格保持输入顺序，任一失败即终止。

    受控并发与限流（Phase 7）：
    - 默认 EMBEDDING_BATCH_CONCURRENCY=1、EMBEDDING_BATCH_MIN_INTERVAL=0.0，
      走顺序快路径，与既有 DashScope 请求体及单条 mock 契约完全一致；
    - 显式调高并发后按窗口调度，每窗口最多 concurrency 个请求，窗口启动间隔至少
      min_interval 秒；任一窗口失败立即取消同窗口其余任务并停止提交后续窗口；
    - 不引入半批成功状态，调用方要么得到全部向量，要么收到首个 EmbeddingError。
    """
    if not isinstance(texts, (list, tuple)):
        raise EmbeddingError("批量向量化输入必须为文本列表")
    if not texts:
        return []
    for text in texts:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("待向量化的文本不能为空")

    limit = max(
        1,
        int(
            EMBEDDING_BATCH_CONCURRENCY
            if concurrency is None else concurrency
        ),
    )
    interval = max(
        0.0,
        float(
            EMBEDDING_BATCH_MIN_INTERVAL
            if min_interval is None else min_interval
        ),
    )

    vectors: list[list[float]] = []
    if limit == 1 and interval <= 0:
        for text in texts:
            vectors.append(await get_embedding(text))
        return vectors

    loop = asyncio.get_running_loop()
    last_window_start: float | None = None
    for start in range(0, len(texts), limit):
        if interval > 0 and last_window_start is not None:
            wait = interval - (loop.time() - last_window_start)
            if wait > 0:
                await asyncio.sleep(wait)
        last_window_start = loop.time()

        window = list(texts[start:start + limit])
        tasks = [asyncio.create_task(get_embedding(text)) for text in window]
        try:
            window_vectors = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        vectors.extend(window_vectors)

    return vectors