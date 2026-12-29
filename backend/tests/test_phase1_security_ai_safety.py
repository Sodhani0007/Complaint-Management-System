"""Phase 1 regression tests: safety enforcement, low-confidence handling,
structured AI output validation, source-level safety checks, and demo isolation.
"""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.ai.graph import run_extraction_pipeline
from app.ai.llm_client import LLMJSONError, call_llm_for_json
from app.ai.nodes.extract import extract_fields
from app.ai.nodes.finalize import finalize
from app.ai.nodes.risk_classify import classify_risk
from app.ai.nodes.validate import MAX_RETRIES, decide_after_validation, validate_extraction
from app.config import Settings, settings
from app.core.security import token_digest
from app.db.session import SessionLocal
from app.main import app
from app.models.auth import AuthSession, User
from app.schemas.extraction import validate_extracted_payload

# --- 1. Backend-enforced safety classification at persistence boundary ---


def test_create_complaint_escalates_positive_contamination_from_minor_low(client):
    payload = {
        "product_name": "Safety Test Tablets",
        "batch_lot_number": "SAFETY-001",
        "description": "Visible fungal contamination detected inside blister pack.",
        "severity": "Minor",
        "priority": "Low",
    }
    response = client.post("/api/v1/complaints", json=payload)
    assert response.status_code == 201
    body = response.json()
    assert body["severity"] == "Critical"
    assert body["priority"] == "High"


def test_create_complaint_escalates_safety_when_severity_omitted(client):
    payload = {
        "product_name": "Safety Test Syrup",
        "batch_lot_number": "SAFETY-002",
        "description": "Patient reported an allergic reaction after taking dose.",
    }
    response = client.post("/api/v1/complaints", json=payload)
    assert response.status_code == 201
    assert response.json()["severity"] == "Critical"
    assert response.json()["priority"] == "High"


def test_create_complaint_preserves_minor_low_for_explicitly_negated_safety(client):
    payload = {
        "product_name": "Safety Negation Test",
        "batch_lot_number": "SAFETY-NEG-001",
        "description": "Dented outer carton. No injury or adverse event.",
        "severity": "Minor",
        "priority": "Low",
    }
    response = client.post("/api/v1/complaints", json=payload)
    assert response.status_code == 201
    body = response.json()
    assert body["severity"] == "Minor"
    assert body["priority"] == "Low"


def test_create_complaint_repeat_batch_still_escalates_non_safety_priority(client):
    payload = {
        "product_name": "Repeat Batch Product",
        "batch_lot_number": "REPEAT-P1-001",
        "description": "Slightly faded outer carton label printing.",
        "severity": "Minor",
        "priority": "Low",
    }
    first = client.post("/api/v1/complaints", json=payload)
    assert first.status_code == 201
    assert first.json()["priority"] == "Low"
    assert first.json()["severity"] == "Minor"

    second = client.post("/api/v1/complaints", json=payload)
    assert second.status_code == 201
    assert second.json()["priority"] == "Medium"
    assert second.json()["severity"] == "Minor"


# --- 2. Source-level safety assessment when AI extraction omits safety terms ---


def test_classify_risk_escalates_when_safety_keyword_only_in_raw_source_text():
    raw_source = "Email: Batch XYZ-9 showed microbial contamination. Customer upset."
    extracted_description = "Customer reported dissatisfaction with batch XYZ-9."
    mocked_llm = {
        "severity": "Minor",
        "priority": "Low",
        "confidence": 0.92,
        "reasoning": "Only dissatisfaction noted in extracted summary.",
    }
    with patch("app.ai.nodes.risk_classify.call_llm_for_json", return_value=mocked_llm):
        result = classify_risk({
            "raw_input": raw_source,
            "extracted_fields": {"description": extracted_description, "product_name": "Prod"},
            "batch_has_prior_complaints": False,
        })
    assessment = result["risk_assessment"]
    assert assessment["severity"] == "Critical"
    assert assessment["priority"] == "High"
    assert "original source text" in assessment["reasoning"]


def test_classify_risk_does_not_escalate_negated_safety_in_raw_source_text():
    raw_source = "Dented carton observed. No adverse events reported."
    mocked_llm = {
        "severity": "Minor",
        "priority": "Low",
        "confidence": 0.9,
        "reasoning": "Cosmetic damage only.",
    }
    with patch("app.ai.nodes.risk_classify.call_llm_for_json", return_value=mocked_llm):
        result = classify_risk({
            "raw_input": raw_source,
            "extracted_fields": {"description": "Dented carton observed."},
            "batch_has_prior_complaints": False,
        })
    assert result["risk_assessment"]["severity"] == "Minor"
    assert result["risk_assessment"]["priority"] == "Low"


# --- 3. Low-confidence extraction with complete required fields ---


def test_validate_flags_low_confidence_even_when_required_fields_present():
    state = {
        "extracted_fields": {
            "product_name": "Product A",
            "batch_lot_number": "LOT-123",
            "description": "Discolored tablet surface.",
        },
        "extraction_confidence": 0.3,
        "extraction_warnings": [],
        "retry_count": 0,
    }
    update = validate_extraction(state)
    assert update["validation_errors"] == []
    assert update["low_confidence"] is True
    assert any("low_confidence" in reason for reason in update["review_reasons"])
    assert decide_after_validation({**state, **update}) == "retry"

    # Once retries are exhausted, routing proceeds to classify_risk/finalize.
    exhausted = {**state, **update, "retry_count": MAX_RETRIES + 1}
    assert decide_after_validation(exhausted) == "proceed"


def test_low_confidence_complete_extraction_retries_and_exposes_manual_review(client):
    low_conf_extraction = {
        "product_name": "Product A",
        "batch_lot_number": "LOT-123",
        "description": "Discolored tablet surface.",
        "confidence": 0.25,
    }
    mocked_risk = {
        "severity": "Major",
        "priority": "Medium",
        "confidence": 0.85,
        "reasoning": "Quality defect.",
    }
    with (
        patch("app.ai.nodes.extract.call_llm_for_json", return_value=low_conf_extraction) as extract_mock,
        patch("app.ai.nodes.risk_classify.call_llm_for_json", return_value=mocked_risk),
    ):
        response = client.post("/api/v1/complaints/extract", data={"text": "Product A LOT-123 discolored tablet."})

    assert response.status_code == 200
    assert extract_mock.call_count == MAX_RETRIES + 1  # initial + 2 bounded retries
    body = response.json()
    assert body["missing_required_fields"] == []
    assert body["requires_manual_review"] is True
    assert any("confidence" in r.lower() for r in body["review_reasons"])


def test_finalize_flags_low_confidence_without_missing_fields():
    result = finalize({
        "extracted_fields": {
            "product_name": "Product A",
            "batch_lot_number": "LOT-1",
            "description": "Minor label scratch.",
        },
        "extraction_confidence": 0.4,
        "risk_assessment": {"severity": "Minor", "priority": "Low", "confidence": 0.9, "reasoning": "Minor."},
    })
    assert result["requires_manual_review"] is True
    assert result["final_output"]["requires_manual_review"] is True
    assert result["final_output"]["missing_required_fields"] == []
    assert any("Low extraction confidence" in r for r in result["final_output"]["review_reasons"])


# --- 4. Structured AI output validation & malformed responses ---


def test_llm_client_rejects_non_dict_json_after_bounded_retries():
    fake_llm = MagicMock()
    fake_llm.invoke.return_value = MagicMock(content='["not", "an", "object"]')
    with patch("app.ai.llm_client.get_llm_client", return_value=fake_llm):
        with pytest.raises(LLMJSONError):
            call_llm_for_json("sys", "user", max_retries=1)
    assert fake_llm.invoke.call_count == 2


def test_llm_client_rejects_non_string_content():
    fake_llm = MagicMock()
    fake_llm.invoke.return_value = MagicMock(content=[{"type": "text", "text": "{}"}])
    with patch("app.ai.llm_client.get_llm_client", return_value=fake_llm):
        with pytest.raises(LLMJSONError):
            call_llm_for_json("sys", "user", max_retries=0)


def test_validate_extracted_payload_sanitizes_malformed_dates_confidence_and_types():
    fields, confidence, warnings = validate_extracted_payload({
        "product_name": "Product X",
        "batch_lot_number": 12345,  # wrong type
        "description": "Cap cracked.",
        "manufacturing_date": "2026-10-01",
        "expiry_date": "not-a-date",
        "complaint_date": "2026-13-45",
        "quantity_affected": -5,
        "confidence": "high",
        "extra_hallucinated_key": "ignore-me",
    })
    assert fields["product_name"] == "Product X"
    assert fields["batch_lot_number"] is None
    assert fields["manufacturing_date"].isoformat() == "2026-10-01"
    assert fields["expiry_date"] is None
    assert fields["complaint_date"] is None
    assert fields["quantity_affected"] is None
    assert confidence == 0.0
    assert "invalid_confidence" in warnings
    assert "invalid_type:batch_lot_number" in warnings
    assert "invalid_date:expiry_date" in warnings
    assert "invalid_date:complaint_date" in warnings
    assert "invalid_quantity:quantity_affected" in warnings
    assert any("unexpected_fields_ignored" in w for w in warnings)


def test_validate_extracted_payload_clears_expiry_before_manufacturing():
    fields, confidence, warnings = validate_extracted_payload({
        "product_name": "Product X",
        "batch_lot_number": "LOT-1",
        "description": "Seal defect.",
        "manufacturing_date": "2026-06-01",
        "expiry_date": "2026-01-01",
        "confidence": 0.9,
    })
    assert fields["expiry_date"] is None
    assert confidence == 0.9
    assert "invalid_date_range:expiry_before_manufacturing" in warnings


@pytest.mark.parametrize("bad_risk", [
    {"severity": "Severe-ish", "priority": "High", "confidence": 0.8, "reasoning": "Bad severity."},
    {"severity": "Minor", "priority": "Urgent", "confidence": 0.8, "reasoning": "Bad priority."},
    {"severity": "Minor", "priority": "Low", "confidence": 1.8, "reasoning": "Out of range confidence."},
    {"severity": "Minor", "priority": "Low", "confidence": True, "reasoning": "Bool confidence."},
    {"severity": "Minor", "priority": "Low", "confidence": 0.7, "reasoning": ""},
    ["not", "a", "dict"],
])
def test_classify_risk_falls_back_cautiously_on_invalid_llm_schema(bad_risk):
    with patch("app.ai.nodes.risk_classify.call_llm_for_json", return_value=bad_risk):
        result = classify_risk({
            "raw_input": "Faded label on carton.",
            "extracted_fields": {"description": "Faded label on carton."},
            "batch_has_prior_complaints": False,
        })
    assessment = result["risk_assessment"]
    assert assessment["severity"] == "Major"
    assert assessment["priority"] == "Medium"
    assert assessment["confidence"] == 0.0
    assert result["risk_review_reasons"] == ["risk_classification_fallback"]


def test_extract_fields_handles_malformed_pipeline_end_to_end():
    bad_extraction = {
        "product_name": "Product Z",
        "batch_lot_number": "LOT-Z",
        "description": "Cracked bottle.",
        "expiry_date": "31-99-2026",
        "confidence": 1.5,
    }
    bad_risk = {"severity": "Unknown", "priority": "Low", "confidence": 0.9, "reasoning": "Invalid."}
    with (
        patch("app.ai.nodes.extract.call_llm_for_json", return_value=bad_extraction) as ext_mock,
        patch("app.ai.nodes.risk_classify.call_llm_for_json", return_value=bad_risk),
    ):
        output = run_extraction_pipeline("Cracked bottle on Product Z LOT-Z", "text")
    assert ext_mock.call_count == MAX_RETRIES + 1
    assert output["fields"]["expiry_date"] is None
    assert output["fields"]["initial_severity"] == "Major"
    assert output["fields"]["priority"] == "Medium"
    assert output["requires_manual_review"] is True
    assert len(output["review_reasons"]) >= 2


def test_extract_fields_uses_targeted_retry_on_llm_error():
    with patch("app.ai.nodes.extract.call_llm_for_json", side_effect=LLMJSONError("bad json")):
        update = extract_fields({"raw_input": "Test doc", "retry_count": 0, "validation_errors": []})
    assert update["extracted_fields"] == {}
    assert update["extraction_confidence"] == 0.0
    assert "extraction_llm_failure" in update["extraction_warnings"]


# --- 5. Public demo and private data isolation ---


def test_production_config_rejects_demo_mode_with_admin_account():
    with pytest.raises(ValueError, match="DEMO_MODE"):
        Settings(
            ENVIRONMENT="production",
            DEBUG=False,
            DEMO_MODE=True,
            ADMIN_EMAIL="admin@example.com",
            ADMIN_PASSWORD="a-very-strong-password-1234",
        )


def test_production_demo_login_and_existing_session_blocked_when_admin_exists(client, monkeypatch):
    # Ensure a non-demo user exists (seeded admin from conftest).
    with SessionLocal() as db:
        assert db.query(User).filter(User.role != "demo").first() is not None

    demo_token = client.headers["Authorization"].removeprefix("Bearer ")
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "ADMIN_EMAIL", "")
    monkeypatch.setattr(settings, "DEMO_MODE", True)

    with TestClient(app) as anon:
        resp = anon.post("/api/v1/auth/demo")
        assert resp.status_code == 403

    # Existing demo session must also be denied on non-isolated prod DB.
    assert client.get("/api/v1/complaints").status_code == 401
    with SessionLocal() as db:
        assert db.get(AuthSession, token_digest(demo_token)) is not None
