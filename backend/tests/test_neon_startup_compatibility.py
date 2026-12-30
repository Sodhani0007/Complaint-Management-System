"""Regression tests for Neon/PgBouncer startup compatibility and safe diagnostics."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.db.session import SessionLocal, apply_transaction_statement_timeout, build_engine_kwargs, engine
from app.models.auth import User
from app.models.batch import Batch
from app.models.complaint import Complaint
from app.models.product import Product
from app.seed import seed
from app.start import format_safe_error_diagnostics


@pytest.mark.parametrize(
    "db_url",
    [
        "postgresql+psycopg2://user:pass@ep-cool-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require",
        "postgresql+psycopg2://user:pass@localhost:5432/complaints_test",
    ],
)
def test_postgres_engine_kwargs_omit_startup_options_for_pooler_compatibility(db_url):
    kwargs = build_engine_kwargs(db_url)
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_size"] == settings.DB_POOL_SIZE
    assert kwargs["max_overflow"] == settings.DB_MAX_OVERFLOW
    assert kwargs["pool_recycle"] == settings.DB_POOL_RECYCLE_SECONDS
    assert kwargs["pool_timeout"] == settings.DB_POOL_TIMEOUT_SECONDS
    assert kwargs["connect_args"] == {"connect_timeout": settings.DB_CONNECT_TIMEOUT_SECONDS}
    assert "options" not in kwargs["connect_args"]


def test_after_begin_sets_local_statement_timeout_only_for_postgres_outer_tx(monkeypatch):
    monkeypatch.setattr(settings, "DB_STATEMENT_TIMEOUT_MS", 12345)

    # PostgreSQL outer transaction emits SET LOCAL statement_timeout.
    pg_conn = MagicMock()
    pg_conn.dialect.name = "postgresql"
    apply_transaction_statement_timeout(MagicMock(), SimpleNamespace(parent=None), pg_conn)
    assert pg_conn.execute.call_count == 1
    sql = str(pg_conn.execute.call_args[0][0])
    assert sql == "SET LOCAL statement_timeout = 12345"

    # Savepoint (nested transaction) does not re-emit SET LOCAL.
    pg_conn.reset_mock()
    apply_transaction_statement_timeout(MagicMock(), SimpleNamespace(parent=object()), pg_conn)
    pg_conn.execute.assert_not_called()

    # SQLite never receives PostgreSQL SET LOCAL syntax.
    sq_conn = MagicMock()
    sq_conn.dialect.name = "sqlite"
    apply_transaction_statement_timeout(MagicMock(), SimpleNamespace(parent=None), sq_conn)
    sq_conn.execute.assert_not_called()


def test_postgres_set_local_statement_timeout_enforced_and_resets(monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL to verify live SET LOCAL statement_timeout behavior")

    monkeypatch.setattr(settings, "DB_STATEMENT_TIMEOUT_MS", 1000)
    with pytest.raises(OperationalError):
        with SessionLocal.begin() as db:
            db.execute(text("SELECT pg_sleep(2)"))

    # Verify pooled connection is clean and reset after rollback.
    monkeypatch.setattr(settings, "DB_STATEMENT_TIMEOUT_MS", 15000)
    with SessionLocal.begin() as db:
        timeout_val = db.execute(text("SHOW statement_timeout")).scalar()
    assert timeout_val == "15s"


def test_seed_is_idempotent_after_migrations(client):
    # `client` fixture already migrated to head and ran seed() once.
    with SessionLocal() as db:
        before = (
            db.scalar(select(func.count(User.id))),
            db.scalar(select(func.count(Product.id))),
            db.scalar(select(func.count(Batch.id))),
            db.scalar(select(func.count(Complaint.id))),
        )
    seed()
    with SessionLocal() as db:
        after = (
            db.scalar(select(func.count(User.id))),
            db.scalar(select(func.count(Product.id))),
            db.scalar(select(func.count(Batch.id))),
            db.scalar(select(func.count(Complaint.id))),
        )
    assert after == before


def test_format_safe_error_diagnostics_extracts_sqlstate_and_redacts_secrets():
    class _FakePgError(Exception):
        pgcode = "08P01"

    orig = _FakePgError(
        "unsupported startup parameter in options: statement_timeout\n"
        "dsn=postgresql+psycopg2://admin:supersecret@ep-demo-pooler.neon.tech/db"
    )
    err = OperationalError("SELECT * FROM users WHERE email = %(email)s", {"email": "private@example.com"}, orig)
    formatted = format_safe_error_diagnostics(err)

    assert "error_type=OperationalError" in formatted
    assert "orig_type=_FakePgError" in formatted
    assert "sqlstate=08P01" in formatted
    assert "unsupported startup parameter in options" in formatted
    assert "supersecret" not in formatted
    assert "private@example.com" not in formatted
    assert "SELECT * FROM users" not in formatted
    assert "\n" not in formatted
