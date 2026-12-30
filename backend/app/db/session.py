"""
Database engine and session factory.

Configures conservative pooling, pre-ping stale-connection detection, connection
recycling (aligned with Neon serverless idle disconnects), client-side
connect_timeout, and transaction-local PostgreSQL statement_timeout (`SET LOCAL`)
instead of libpq startup `options`, which Neon's PgBouncer transaction pooler
rejects with OperationalError.
"""

from collections.abc import Generator

from sqlalchemy import create_engine, event, text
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
                # Do NOT pass startup `options` (e.g. `-c statement_timeout=...`):
                # Neon pooled endpoints / PgBouncer reject it during handshake.
                # `connect_timeout` is client-side libpq and safe with poolers.
                "connect_args": {
                    "connect_timeout": settings.DB_CONNECT_TIMEOUT_SECONDS,
                },
            }
        )
    return kwargs


def apply_transaction_statement_timeout(session: Session, transaction, connection) -> None:
    """Apply transaction-local statement_timeout on PostgreSQL outer transactions.

    SET LOCAL is scoped to the current transaction and automatically reset on
    COMMIT/ROLLBACK, making it safe under PgBouncer transaction pooling.
    """
    if transaction.parent is not None:
        return
    if connection.dialect.name == "postgresql":
        timeout_ms = int(settings.DB_STATEMENT_TIMEOUT_MS)
        connection.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))


engine = create_engine(settings.DATABASE_URL, **build_engine_kwargs(settings.DATABASE_URL))

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
event.listen(SessionLocal, "after_begin", apply_transaction_statement_timeout)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
