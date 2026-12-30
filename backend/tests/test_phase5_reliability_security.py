"""Phase 5 regression tests: AI retry/backoff/budget/deadline hardening,
structured logging & redaction, correlation IDs, security headers, DB error
handling & pooling config, upload parser bounds (including pypdf 7.4.2),
and evaluation pacing. Zero live AI calls.
"""

import io
import json
import logging
import zipfile
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.ai.graph import run_extraction_pipeline
from app.ai.llm_client import (
    LLMProviderPermanentError,
    LLMProviderTransientError,
    LLMWorkflowBudgetError,
    call_llm_for_json,
    classify_provider_exception,
    compute_backoff_seconds,
    get_llm_client,
    workflow_budget,
)
from app.ai.nodes.validate import decide_after_validation
from app.config import settings
from app.core.exceptions import DocumentParseError, FileTooLargeError
from app.core.logging import JsonLogFormatter, RequestContextRedactingFilter, sanitize_log_text
from app.db.session import build_engine_kwargs
from app.main import app
from app.services.document_service import parse_docx, parse_eml, parse_pdf, parse_txt
from evals.run_eval import CallObserver


class _FakeResponse:
    def __init__(self, status_code: int, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self.headers = headers or {}


class _FakeHTTPError(Exception):
    def __init__(self, status_code: int, headers: dict[str, str] | None = None):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.response = _FakeResponse(status_code, headers)


def test_classify_provider_exceptions():
    assert classify_provider_exception(_FakeHTTPError(429)) == ("rate_limit", True)
    assert classify_provider_exception(_FakeHTTPError(408)) == ("timeout", True)
    assert classify_provider_exception(_FakeHTTPError(503)) == ("provider_5xx", True)
    assert classify_provider_exception(_FakeHTTPError(500)) == ("provider_5xx", True)
    assert classify_provider_exception(httpx.ReadTimeout("timeout")) == ("timeout", True)
    assert classify_provider_exception(httpx.ConnectError("refused")) == ("network_error", True)
    assert classify_provider_exception(_FakeHTTPError(401)) == ("auth_error", False)
    assert classify_provider_exception(_FakeHTTPError(403)) == ("auth_error", False)
    assert classify_provider_exception(_FakeHTTPError(400)) == ("permanent_client_error", False)
    assert classify_provider_exception(_FakeHTTPError(404)) == ("permanent_client_error", False)
    assert classify_provider_exception(_FakeHTTPError(422)) == ("permanent_client_error", False)


def test_backoff_respects_retry_after_and_bounds():
    d = compute_backoff_seconds(0, retry_after=3.5, base_seconds=0.5, max_seconds=8.0)
    assert 3.5 <= d <= 8.0
    capped = compute_backoff_seconds(5, retry_after=99.0, base_seconds=0.5, max_seconds=8.0)
    assert capped == 8.0
    jittered = compute_backoff_seconds(1, base_seconds=1.0, max_seconds=8.0)
    assert 1.0 <= jittered <= 2.0


def test_permanent_error_fails_fast_without_retry():
    calls = 0

    class _AuthFailLLM:
        def invoke(self, _messages):
            nonlocal calls
            calls += 1
            raise _FakeHTTPError(401)

    with (
        patch("app.ai.llm_client.get_llm_client", return_value=_AuthFailLLM()),
        patch("app.ai.llm_client.time.sleep") as sleep_mock,
    ):
        with pytest.raises(LLMProviderPermanentError):
            call_llm_for_json("sys", "user", max_retries=2)

    assert calls == 1
    sleep_mock.assert_not_called()


def test_rate_limit_retries_with_retry_after_delta_and_http_date():
    calls = 0
    future_hdr = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=2), usegmt=True)

    class _FlakyLLM:
        def invoke(self, _messages):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise _FakeHTTPError(429, {"Retry-After": "1.5"})
            if calls == 2:
                raise _FakeHTTPError(429, {"Retry-After": future_hdr})

            class _Ok:
                content = '{"ok": true}'
                usage_metadata = None

            return _Ok()

    sleeps: list[float] = []
    with (
        patch("app.ai.llm_client.get_llm_client", return_value=_FlakyLLM()),
        patch("app.ai.llm_client.time.sleep", side_effect=lambda s: sleeps.append(s)),
    ):
        out = call_llm_for_json("sys", "user", max_retries=2)

    assert out == {"ok": True}
    assert calls == 3
    assert len(sleeps) == 2
    assert sleeps[0] >= 1.5
    assert 0.0 <= sleeps[1] <= settings.LLM_BACKOFF_MAX_SECONDS


def test_retry_after_exceeding_workflow_deadline_fails_fast():
    class _LongRetryLLM:
        def invoke(self, _messages):
            raise _FakeHTTPError(429, {"Retry-After": "30"})

    with (
        workflow_budget(max_calls=5, deadline_seconds=5.0),
        patch("app.ai.llm_client.get_llm_client", return_value=_LongRetryLLM()),
        patch("app.ai.llm_client.time.sleep") as sleep_mock,
    ):
        with pytest.raises(LLMWorkflowBudgetError) as exc_info:
            call_llm_for_json("sys", "user", max_retries=2)

    assert exc_info.value.category == "rate_limit_deadline_exceeded"
    sleep_mock.assert_not_called()


def test_workflow_budget_caps_calls_and_transient_error_typed():
    calls = 0

    class _Always503LLM:
        def invoke(self, _messages):
            nonlocal calls
            calls += 1
            raise _FakeHTTPError(503)

    with (
        workflow_budget(max_calls=2, deadline_seconds=30.0),
        patch("app.ai.llm_client.get_llm_client", return_value=_Always503LLM()),
        patch("app.ai.llm_client.time.sleep", return_value=None),
    ):
        with pytest.raises(LLMWorkflowBudgetError):
            call_llm_for_json("sys", "user", max_retries=5)
    assert calls == 2

    calls = 0
    with (
        patch("app.ai.llm_client.get_llm_client", return_value=_Always503LLM()),
        patch("app.ai.llm_client.time.sleep", return_value=None),
    ):
        with pytest.raises(LLMProviderTransientError) as exc_info:
            call_llm_for_json("sys", "user", max_retries=1)
    assert calls == 2
    assert exc_info.value.category == "provider_5xx"


def test_sdk_retries_disabled_globally():
    client = get_llm_client(settings.GROQ_EXTRACTION_MODEL)
    assert client.max_retries == 0


def test_graph_does_not_retry_after_extraction_llm_failure():
    state = {
        "validation_errors": ["product_name", "batch_lot_number"],
        "low_confidence": True,
        "extraction_warnings": ["extraction_llm_failure", "error_category:rate_limit"],
        "retry_count": 1,
    }
    assert decide_after_validation(state) == "proceed"


def test_pipeline_preserves_safety_escalation_and_manual_review_when_provider_down():
    calls = 0

    class _DownLLM:
        def invoke(self, _messages):
            nonlocal calls
            calls += 1
            raise _FakeHTTPError(429)

    with (
        patch("app.ai.llm_client.get_llm_client", return_value=_DownLLM()),
        patch("app.ai.llm_client.time.sleep", return_value=None),
    ):
        result = run_extraction_pipeline(
            raw_input="Batch LOT-77 shows visible contamination inside unopened sterile vial.",
            input_type="text",
        )

    assert result["fields"]["initial_severity"] == "Critical"
    assert result["fields"]["priority"] == "High"
    assert result["requires_manual_review"] is True
    assert any("error_category:rate_limit" in r for r in result["review_reasons"])
    assert any("Risk classification fell back" in r for r in result["review_reasons"])
    assert calls <= settings.LLM_WORKFLOW_MAX_CALLS


def test_manual_complaint_intake_works_when_groq_key_unset(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    ai_resp = client.post("/api/v1/complaints/extract", data={"text": "test"})
    assert ai_resp.status_code == 503

    create_resp = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Manual Recovery Tabs",
            "batch_lot_number": "MAN-001",
            "description": "Manual entry during provider outage.",
            "severity": "Minor",
            "priority": "Low",
        },
    )
    assert create_resp.status_code == 201


def test_log_redaction_and_json_formatter():
    raw = (
        "auth=Bearer secret-token-12345 key=gsk_abcdefgh12345678 "
        "db=postgresql+psycopg2://admin:superpass@host.neon.tech/db "
        "password=mysecret\nINJECTED_LINE\r\tEND"
    )
    cleaned = sanitize_log_text(raw)
    assert "secret-token-12345" not in cleaned
    assert "gsk_abcdefgh12345678" not in cleaned
    assert "superpass" not in cleaned
    assert "mysecret" not in cleaned
    assert "\n" not in cleaned
    assert "\r" not in cleaned
    assert "\t" not in cleaned

    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "hello %s", (raw,), None)
    flt = RequestContextRedactingFilter()
    assert flt.filter(record) is True
    formatted = JsonLogFormatter().format(record)
    parsed = json.loads(formatted)
    assert parsed["level"] == "INFO"
    assert "superpass" not in parsed["message"]
    assert "\n" not in parsed["message"]


def test_request_id_and_security_headers(client: TestClient):
    r1 = client.get("/health", headers={"X-Request-ID": "req-abc-123"})
    assert r1.status_code == 200
    assert r1.headers["X-Request-ID"] == "req-abc-123"
    assert r1.headers["X-Content-Type-Options"] == "nosniff"
    assert r1.headers["X-Frame-Options"] == "DENY"
    assert r1.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"

    # Malformed / injection request IDs must be replaced with a fresh safe ID.
    r2 = client.get("/health", headers={"X-Request-ID": "bad id; DROP TABLE users"})
    assert r2.status_code == 200
    assert r2.headers["X-Request-ID"] != "bad id; DROP TABLE users"
    assert len(r2.headers["X-Request-ID"]) == 32


def test_sqlalchemy_error_handler_returns_safe_503():
    tc = TestClient(app, raise_server_exceptions=False)
    with patch("app.main.engine.connect", side_effect=OperationalError("SELECT 1", {}, Exception("secret-dsn"))):
        resp = tc.get("/ready")
    assert resp.status_code == 503
    assert "secret-dsn" not in resp.text


def test_build_engine_kwargs_postgres_vs_sqlite():
    pg = build_engine_kwargs("postgresql+psycopg2://u:p@ep-demo-pooler.neon.tech/db")
    assert pg["pool_pre_ping"] is True
    assert pg["pool_size"] == settings.DB_POOL_SIZE
    assert pg["pool_recycle"] == settings.DB_POOL_RECYCLE_SECONDS
    assert pg["connect_args"]["connect_timeout"] == settings.DB_CONNECT_TIMEOUT_SECONDS
    assert "options" not in pg["connect_args"]

    sq = build_engine_kwargs("sqlite:///:memory:")
    assert sq["pool_pre_ping"] is True
    assert "pool_size" not in sq
    assert "connect_args" not in sq


def _make_minimal_pdf(text: str, *, pages: int = 1) -> bytes:
    """Create a tiny valid uncompressed PDF with ASCII text (no extra libs)."""
    objects: list[bytes] = []
    kids = []
    page_obj_ids = []
    # Obj 1: Catalog, Obj 2: Pages
    for i in range(pages):
        content_id = 3 + i * 2 + 1
        page_id = 3 + i * 2
        page_obj_ids.append(page_id)
        kids.append(f"{page_id} 0 R")
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
        objects.append(
            (
                f"{page_id} 0 obj << /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 612 792] /Contents {content_id} 0 R "
                "/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >> endobj\n"
            ).encode("latin-1")
        )
        objects.append(
            f"{content_id} 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1")
            + stream
            + b"\nendstream endobj\n"
        )
    header = b"%PDF-1.4\n"
    body = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        f"2 0 obj << /Type /Pages /Kids [{' '.join(kids)}] /Count {pages} >> endobj\n".encode("latin-1"),
        *objects,
    ]
    offsets = []
    pos = len(header)
    for obj in body:
        offsets.append(pos)
        pos += len(obj)
    xref = [f"xref\n0 {len(body) + 1}\n0000000000 65535 f \n".encode("latin-1")]
    for off in offsets:
        xref.append(f"{off:010d} 00000 n \n".encode("latin-1"))
    trailer = (
        f"trailer << /Size {len(body) + 1} /Root 1 0 R >>\nstartxref\n{pos}\n%%EOF\n".encode("latin-1")
    )
    return header + b"".join(body) + b"".join(xref) + trailer


def test_parsers_with_pypdf_7_and_resource_bounds(monkeypatch):
    valid_pdf = _make_minimal_pdf("Batch LOT-77 ok", pages=1)
    assert "Batch LOT-77 ok" in parse_pdf(valid_pdf)

    with pytest.raises(DocumentParseError):
        parse_pdf(b"not a real pdf")

    monkeypatch.setattr(settings, "MAX_PDF_PAGES", 2)
    with pytest.raises(FileTooLargeError):
        parse_pdf(_make_minimal_pdf("Page", pages=3))

    # DOCX zip-bomb compression ratio guard
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "A" * 200_000)
    with pytest.raises(FileTooLargeError):
        parse_docx(buf.getvalue())

    with pytest.raises(DocumentParseError):
        parse_docx(b"not a zip file")

    with pytest.raises(FileTooLargeError):
        parse_txt(b"x" * (settings.MAX_TEXT_LENGTH + 1))

    big_eml = b"From: a@example.invalid\nSubject: S\n\n" + b"x" * (settings.MAX_TEXT_LENGTH + 1)
    with pytest.raises(FileTooLargeError):
        parse_eml(big_eml)


def test_eval_observer_min_interval_pacing():
    obs = CallObserver(remaining_budget=5, min_interval_seconds=2.0)
    clock = [100.0]
    sleeps: list[float] = []
    with (
        patch("evals.run_eval.time.monotonic", side_effect=lambda: clock[0]),
        patch("evals.run_eval.time.sleep", side_effect=lambda s: sleeps.append(s)),
    ):
        obs.before_call(model_name="m", attempt=0)
        clock[0] = 100.4
        obs.before_call(model_name="m", attempt=1)  # retry attempt must also be paced

    assert len(sleeps) == 1
    assert abs(sleeps[0] - 1.6) < 1e-6


def test_encrypted_pdf_and_valid_docx_and_archive_bounds(monkeypatch):
    import docx
    from pypdf import PdfReader, PdfWriter

    # Build an encrypted PDF from our minimal valid PDF.
    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(_make_minimal_pdf("Secret text", pages=1))).pages:
        writer.add_page(page)
    writer.encrypt("locked-password")
    enc_buf = io.BytesIO()
    writer.write(enc_buf)
    with pytest.raises(DocumentParseError, match="Encrypted PDFs"):
        parse_pdf(enc_buf.getvalue())

    # Valid DOCX extraction succeeds.
    doc = docx.Document()
    doc.add_paragraph("Product: Amoxicillin 500mg, Batch AMX-42.")
    docx_buf = io.BytesIO()
    doc.save(docx_buf)
    assert "AMX-42" in parse_docx(docx_buf.getvalue())

    # Too many entries inside DOCX archive rejected.
    monkeypatch.setattr(settings, "MAX_DOCX_ARCHIVE_ENTRIES", 5)
    many_buf = io.BytesIO()
    with zipfile.ZipFile(many_buf, "w") as zf:
        for i in range(6):
            zf.writestr(f"entry_{i}.txt", "x")
    with pytest.raises(FileTooLargeError, match="too many entries"):
        parse_docx(many_buf.getvalue())


def test_malformed_pdf_upload_returns_safe_400(client: TestClient):
    resp = client.post(
        "/api/v1/complaints/extract",
        files={"file": ("broken_report.pdf", b"%PDF-1.4\nGARBAGE", "application/pdf")},
    )
    assert resp.status_code == 400
    body = resp.json()["detail"]
    assert "Could not parse PDF" in body
    assert "Traceback" not in body
    assert "broken_report.pdf" not in body


def test_semaphore_released_on_exception_and_times_out_when_exhausted(monkeypatch):
    from app.ai import llm_client

    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 1)
    sem = llm_client._get_concurrency_semaphore()

    # Hold the single permit and verify workflow fails fast with concurrency_timeout.
    assert sem.acquire(blocking=False) is True
    try:
        with workflow_budget(max_calls=2, deadline_seconds=0.1):
            with pytest.raises(LLMWorkflowBudgetError) as exc_info:
                call_llm_for_json("sys", "user", max_retries=0)
        assert exc_info.value.category == "concurrency_timeout"
    finally:
        sem.release()

    # Verify permit is released after an exception inside llm.invoke.
    class _BoomLLM:
        def invoke(self, _messages):
            raise _FakeHTTPError(401)

    with patch("app.ai.llm_client.get_llm_client", return_value=_BoomLLM()):
        with pytest.raises(LLMProviderPermanentError):
            call_llm_for_json("sys", "user", max_retries=0)

    assert sem.acquire(blocking=False) is True
    sem.release()


def test_cors_allows_required_headers_and_exposes_request_id(client: TestClient):
    origin = settings.CORS_ORIGINS[0]
    resp = client.options(
        "/api/v1/complaints",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type, Idempotency-Key, X-Request-ID",
        },
    )
    assert resp.status_code == 200
    allowed = resp.headers.get("access-control-allow-headers", "").lower()
    for hdr in ("authorization", "content-type", "idempotency-key", "x-request-id"):
        assert hdr in allowed
    get_resp = client.get("/api/v1/complaints?page=1&page_size=1", headers={"Origin": origin})
    exposed = get_resp.headers.get("access-control-expose-headers", "").lower()
    for hdr in ("x-total-count", "idempotency-replayed", "x-request-id"):
        assert hdr in exposed


def test_extraction_endpoint_records_accurate_provenance_on_provider_failure(client: TestClient):
    class _AlwaysDownLLM:
        def invoke(self, _messages):
            raise _FakeHTTPError(429)

    with (
        patch("app.ai.llm_client.get_llm_client", return_value=_AlwaysDownLLM()),
        patch("app.ai.llm_client.time.sleep", return_value=None),
    ):
        resp = client.post(
            "/api/v1/complaints/extract",
            data={"text": "Batch LOT-FAIL shows possible contamination in sterile vial."},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["confidence_score"] == 0.0
    assert data["requires_manual_review"] is True
    assert data["fields"]["initial_severity"] == "Critical"
    assert data["fields"]["priority"] == "High"
    assert any("extraction_llm_failure" in r for r in data["review_reasons"])
    assert any("error_category:rate_limit" in r for r in data["review_reasons"])
    assert data["extraction_id"]
