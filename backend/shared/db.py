from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

from .config import DATABASE_URL
from .model_registry import get_model

# SQLite 需要 check_same_thread=False，允许多线程访问
connect_args = (
    {"check_same_thread": False}
    if DATABASE_URL.startswith("sqlite")
    else {}
)

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False
)

Base = declarative_base()


def init_db():
    """初始化数据库表，并创建默认测试用户。

    Phase 5：底座不再导入任何 modules.*.domain.models；领域模型通过
    shared.model_registry.register_model 自登记，并由 Base.metadata 建表。
    """

    Base.metadata.create_all(bind=engine)

    User = get_model("User")

    # 初始化虚拟用户，方便测试社交功能
    db = SessionLocal()

    try:
        if db.query(User).count() == 0:
            u1 = User(
                id="u_zhangsan",
                nickname="张三",
                avatar="🧑‍💻"
            )

            u2 = User(
                id="u_lisi",
                nickname="李四",
                avatar="👩‍💻"
            )

            db.add_all([u1, u2])
            db.commit()

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


def get_db():
    """FastAPI 依赖：每个请求一个 session。"""

    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()