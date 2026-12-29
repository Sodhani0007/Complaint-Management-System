"""
Application entrypoint. Kept intentionally thin: configure structured logging,
create the app, register request correlation, security headers, body limits,
CORS, routers, and safe exception handlers.
"""

import logging
import re
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.router import api_router
from app.config import settings
from app.core.http_limits import BodyLimitMiddleware
from app.core.logging import configure_logging, reset_request_id, set_request_id
from app.db.session import engine

_log_format = settings.LOG_FORMAT or ("json" if settings.ENVIRONMENT == "production" else "text")
configure_logging(debug=settings.DEBUG, log_format=_log_format)
logger = logging.getLogger(__name__)

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("app_starting | app=%s | environment=%s", settings.APP_NAME, settings.ENVIRONMENT)

    # Register relationships before serving requests. Migration imports also
    # register the full schema independently of application startup.
    from app.models import (  # noqa: F401
        ai_extraction,
        auth,
        batch,
        complaint,
        complaint_document,
        complaint_status_event,
        product,
    )

    yield

    logger.info("app_shutting_down | app=%s", settings.APP_NAME)


app = FastAPI(title=settings.APP_NAME, debug=settings.DEBUG, lifespan=lifespan)

app.add_middleware(BodyLimitMiddleware, max_bytes=(settings.MAX_UPLOAD_SIZE_MB + 1) * 1024 * 1024)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
    expose_headers=["X-Total-Count", "Idempotency-Replayed", "X-Request-ID"],
)

app.include_router(api_router)


@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
    logger.error("database_error | route=%s | error_type=%s", request.url.path, type(exc).__name__)
    return JSONResponse(
        status_code=503,
        content={"detail": "Database temporarily unavailable. Please try again."},
    )


@app.middleware("http")
async def request_context_and_headers(request: Request, call_next):
    inbound_id = request.headers.get("X-Request-ID", "")
    req_id = inbound_id if _SAFE_REQUEST_ID.match(inbound_id) else uuid.uuid4().hex
    token = set_request_id(req_id)
    started = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        route = request.scope.get("route")
        route_path = getattr(route, "path", request.url.path)
        logger.info(
            "http_request | method=%s | route=%s | status=%d | elapsed_ms=%.1f",
            request.method,
            route_path,
            status_code,
            elapsed_ms,
        )
        reset_request_id(token)


@app.get("/health")
def health_check():
    """Liveness probe: intentionally does not touch DB or external AI providers."""
    return {"status": "ok", "app": settings.APP_NAME, "environment": settings.ENVIRONMENT}


@app.get("/ready")
def readiness_check():
    """Readiness probe: checks DB connectivity and expected Alembic revision."""
    try:
        with engine.connect() as connection:
            revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
            connection.execute(text("SELECT id FROM users LIMIT 1"))
        if revision != "0004":
            raise HTTPException(503, "Database migrations are not current")
    except SQLAlchemyError as exc:
        logger.warning("readiness_check_failed | error_type=%s", type(exc).__name__)
        raise HTTPException(503, "Database unavailable or not migrated") from exc
    return {"status": "ready"}
