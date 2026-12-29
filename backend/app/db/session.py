"""
Database engine and session factory.

Configures conservative pooling, pre-ping stale-connection detection, connection
recycling (aligned with Neon serverless idle disconnects), and PostgreSQL
connect/statement timeouts while staying fully compatible with SQLite tests.
"""

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings


def build_engine_kwargs(database_url: str) -> dict:
    kwargs: dict = {
        "pool_pre_ping": True,
        "echo": settings.DEBUG,
    }
    if not database_url.startswith("sqlite"):
        kwargs.update(
            {
                "pool_size": settings.DB_POOL_SIZE,
                "max_overflow": settings.DB_MAX_OVERFLOW,
                "pool_recycle": settings.DB_POOL_RECYCLE_SECONDS,
                "pool_timeout": settings.DB_POOL_TIMEOUT_SECONDS,
                "connect_args": {
                    "connect_timeout": settings.DB_CONNECT_TIMEOUT_SECONDS,
                    "options": f"-c statement_timeout={settings.DB_STATEMENT_TIMEOUT_MS}",
                },
            }
        )
    return kwargs


engine = create_engine(settings.DATABASE_URL, **build_engine_kwargs(settings.DATABASE_URL))

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
