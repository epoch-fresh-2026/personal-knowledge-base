import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import make_url

# backend 目录
BASE_DIR = Path(__file__).resolve().parents[1]

# 固定读取 backend/.env
load_dotenv(BASE_DIR / ".env")

# 数据库配置
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./pkb.db")

# SQLite 相对路径统一转换为 backend 目录下的绝对路径
database_url = make_url(DATABASE_URL)

if (
    database_url.drivername.startswith("sqlite")
    and database_url.database
    and database_url.database != ":memory:"
):
    db_path = Path(database_url.database)

    if not db_path.is_absolute():
        db_path = (BASE_DIR / db_path).resolve()
        database_url = database_url.set(database=str(db_path))

DATABASE_URL = database_url.render_as_string(hide_password=False)

# LLM 配置
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv(
    "LLM_BASE_URL",
    "https://api.deepseek.com"
)

# Embedding 配置
EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", "")
EMBEDDING_BASE_URL = os.getenv(
    "EMBEDDING_BASE_URL",
    "https://dashscope.aliyuncs.com/compatible-mode/v1"
)
EMBEDDING_MODEL = os.getenv(
    "EMBEDDING_MODEL",
    "text-embedding-v3"
)

# Embedding 请求超时与可控重试（Phase 1 底座收敛）
EMBEDDING_TIMEOUT = float(os.getenv("EMBEDDING_TIMEOUT", "60.0"))
EMBEDDING_MAX_ATTEMPTS = max(
    1, int(os.getenv("EMBEDDING_MAX_ATTEMPTS", "3"))
)
EMBEDDING_RETRY_BACKOFF = max(
    0.0, float(os.getenv("EMBEDDING_RETRY_BACKOFF", "0.2"))
)

# 批量向量化受控并发与窗口启动间隔（Phase 7）
# 默认 1 / 0.0：保持顺序执行与既有单条 mock 契约；显式调高才启用低并发窗口。
EMBEDDING_BATCH_CONCURRENCY = max(
    1, int(os.getenv("EMBEDDING_BATCH_CONCURRENCY", "1"))
)
EMBEDDING_BATCH_MIN_INTERVAL = max(
    0.0, float(os.getenv("EMBEDDING_BATCH_MIN_INTERVAL", "0.0"))
)

# 鉴权双轨过渡开关（Phase 7；mock 保持当前模拟用户演示，详见 docs/auth-dual-track-migration.md）
AUTH_MODE = os.getenv("AUTH_MODE", "mock").strip().lower()