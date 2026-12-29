"""Phase 2 regression tests: server-owned AI provenance, source-level
persistence safety, product/batch integrity, query correctness, idempotency,
and backward-compatible Alembic migration 0003.
"""

import logging
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text

from app.ai.nodes.completeness import check_completeness
from app.config import settings
from app.core.security import utcnow
from app.db.session import SessionLocal, engine
from app.main import app
from app.models.ai_extraction import AIExtraction
from app.models.batch import Batch
from app.models.complaint import Complaint
from app.models.product import Product
from app.repositories.complaint_repository import ComplaintRepository


def _mock_pipeline(description: str = "Synthetic label scuff.", confidence: float = 0.88):
    return {
        "fields": {
            "product_name": "Phase2 Product",
            "product_strength_grade": "500mg",
            "batch_lot_number": "P2-LOT-001",
            "description": description,
        },
        "extraction_confidence": confidence,
        "requires_manual_review": False,
        "review_reasons": [],
        "missing_required_fields": [],
    }


def _new_demo_client() -> TestClient:
    c = TestClient(app)
    resp = c.post("/api/v1/auth/demo")
    assert resp.status_code == 200
    c.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
    return c


# --- 1. Server-owned AI extraction provenance & session isolation ---


def test_server_owned_extraction_provenance_and_no_reuse(client):
    with patch(
        "app.services.extraction_service.run_extraction_pipeline",
        return_value=_mock_pipeline(confidence=0.81),
    ):
        extracted = client.post("/api/v1/complaints/extract", data={"text": "Batch P2-LOT-001 label scuff"})
    assert extracted.status_code == 200
    extraction_id = extracted.json()["extraction_id"]
    assert extracted.json()["prompt_version"] is not None

    saved = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Phase2 Product",
            "product_strength_grade": "500mg",
            "batch_lot_number": "P2-PROV-001",
            "description": "Reviewed label scuff description.",
            "extraction_id": extraction_id,
            # Attempt to spoof metadata — must be ignored by backend.
            "ai_model_used": "spoofed-model",
            "ai_confidence": 0.99,
            "ai_extraction_snapshot": {"description": "spoofed"},
        },
    )
    assert saved.status_code == 201
    body = saved.json()
    assert body["extraction_id"] == extraction_id
    assert body["provenance_source"] == "server_extraction"
    assert body["ai_model_used"] != "spoofed-model"
    assert float(body["ai_confidence"]) == pytest.approx(0.81, abs=0.001)
    assert body["product_strength_grade"] == "500mg"

    # Reusing the same extraction_id for another complaint must fail with 409.
    reuse = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Phase2 Product",
            "batch_lot_number": "P2-PROV-002",
            "description": "Second complaint trying to reuse draft.",
            "extraction_id": extraction_id,
        },
    )
    assert reuse.status_code == 409


def test_forged_and_expired_extraction_references_rejected(client):
    forged = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Forged Test",
            "batch_lot_number": "FORGED-1",
            "description": "Manual description.",
            "extraction_id": "00000000-0000-0000-0000-000000000000",
        },
    )
    assert forged.status_code == 404

    with patch("app.services.extraction_service.run_extraction_pipeline", return_value=_mock_pipeline()):
        extracted = client.post("/api/v1/complaints/extract", data={"text": "Expiring draft source"})
    assert extracted.status_code == 200
    extraction_id = extracted.json()["extraction_id"]

    with SessionLocal.begin() as db:
        draft = db.scalar(select(AIExtraction).where(AIExtraction.extraction_id == extraction_id))
        draft.expires_at = utcnow() - timedelta(seconds=1)

    expired = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Expired Test",
            "batch_lot_number": "EXPIRED-1",
            "description": "Trying expired draft.",
            "extraction_id": extraction_id,
        },
    )
    assert expired.status_code == 410


def test_demo_sessions_cannot_claim_each_others_extraction_drafts(client):
    with _new_demo_client() as session_a, _new_demo_client() as session_b:
        with patch("app.services.extraction_service.run_extraction_pipeline", return_value=_mock_pipeline()):
            extracted = session_a.post("/api/v1/complaints/extract", data={"text": "Session A private draft"})
        assert extracted.status_code == 200
        draft_id = extracted.json()["extraction_id"]

        stolen = session_b.post(
            "/api/v1/complaints",
            json={
                "product_name": "Demo Hijack",
                "batch_lot_number": "HIJACK-1",
                "description": "Attempting cross-session draft attach.",
                "extraction_id": draft_id,
            },
        )
        assert stolen.status_code == 403


def test_manual_complaint_ignores_spoofed_client_ai_metadata(client):
    resp = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Manual Only Product",
            "product_strength_grade": "250mg",
            "batch_lot_number": "MANUAL-1",
            "description": "Typed manually without AI extraction.",
            "severity": "Minor",
            "priority": "Low",
            "ai_model_used": "fake-llm",
            "ai_confidence": 0.99,
            "ai_extraction_snapshot": {"description": "fake"},
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["extraction_id"] is None
    assert body["provenance_source"] is None
    assert body["ai_confidence"] is None
    assert body["ai_model_used"] is None
    assert body["product_strength_grade"] == "250mg"


def test_expired_unsaved_draft_cleanup_preserves_attached_provenance(client):
    with patch("app.services.extraction_service.run_extraction_pipeline", return_value=_mock_pipeline()):
        draft_resp = client.post("/api/v1/complaints/extract", data={"text": "Draft to attach"})
        stale_resp = client.post("/api/v1/complaints/extract", data={"text": "Stale unsaved draft"})
    attached_id = draft_resp.json()["extraction_id"]
    stale_id = stale_resp.json()["extraction_id"]

    saved = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Retention Product",
            "batch_lot_number": "RET-1",
            "description": "Attached draft.",
            "extraction_id": attached_id,
        },
    )
    assert saved.status_code == 201

    with SessionLocal.begin() as db:
        attached = db.scalar(select(AIExtraction).where(AIExtraction.extraction_id == attached_id))
        stale = db.scalar(select(AIExtraction).where(AIExtraction.extraction_id == stale_id))
        attached.expires_at = utcnow() - timedelta(days=5)
        stale.expires_at = utcnow() - timedelta(days=5)

    # Trigger inline retention cleanup on next extraction.
    with patch("app.services.extraction_service.run_extraction_pipeline", return_value=_mock_pipeline()):
        client.post("/api/v1/complaints/extract", data={"text": "New draft triggering cleanup"})

    with SessionLocal() as db:
        assert db.scalar(select(AIExtraction).where(AIExtraction.extraction_id == stale_id)) is None
        assert db.scalar(select(AIExtraction).where(AIExtraction.extraction_id == attached_id)) is not None


def test_source_text_not_emitted_in_logs(client, caplog):
    secret_phrase = "CONFIDENTIAL_SOURCE_TOKEN_98765"
    with caplog.at_level(logging.INFO):
        with patch("app.services.extraction_service.run_extraction_pipeline", return_value=_mock_pipeline()):
            extracted = client.post("/api/v1/complaints/extract", data={"text": f"Report: {secret_phrase}"})
        assert extracted.status_code == 200
        client.post(
            "/api/v1/complaints",
            json={
                "product_name": "Log Hygiene Product",
                "batch_lot_number": "LOG-1",
                "description": f"Edited text with {secret_phrase}",
                "extraction_id": extracted.json()["extraction_id"],
            },
        )
    assert secret_phrase not in caplog.text


# --- 2. Persistence-boundary safety enforcement from original source ---


def test_safety_enforced_from_server_source_even_when_reviewer_edits_description(client):
    raw_source = "Email: visible fungal contamination found inside blister pack."
    with patch(
        "app.services.extraction_service.run_extraction_pipeline",
        return_value=_mock_pipeline(description="Customer noticed an issue with packaging."),
    ):
        extracted = client.post("/api/v1/complaints/extract", data={"text": raw_source})
    assert extracted.status_code == 200

    # Reviewer omits the word "contamination" and tries to save as Minor/Low.
    saved = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Source Safety Product",
            "batch_lot_number": "SRC-SAFE-1",
            "description": "Minor outer carton scuff only.",
            "severity": "Minor",
            "priority": "Low",
            "extraction_id": extracted.json()["extraction_id"],
        },
    )
    assert saved.status_code == 201
    assert saved.json()["severity"] == "Critical"
    assert saved.json()["priority"] == "High"


# --- 3. Product & batch integrity ---


def test_product_identity_normalization_and_strength_preservation(client):
    first = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "  Ibuprofen  Tablets ",
            "product_strength_grade": " 400mg ",
            "batch_lot_number": "IBU-001",
            "description": "Minor label wrinkle.",
        },
    )
    second = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "ibuprofen tablets",
            "product_strength_grade": "400MG",
            "batch_lot_number": "IBU-002",
            "description": "Minor label wrinkle.",
        },
    )
    different_strength = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Ibuprofen Tablets",
            "product_strength_grade": "600mg",
            "batch_lot_number": "IBU-003",
            "description": "Minor label wrinkle.",
        },
    )
    assert first.status_code == second.status_code == different_strength.status_code == 201
    assert first.json()["product_id"] == second.json()["product_id"]
    assert first.json()["product_id"] != different_strength.json()["product_id"]
    assert first.json()["product_strength_grade"] == "400mg"
    assert different_strength.json()["product_strength_grade"] == "600mg"


def test_conflicting_batch_metadata_rejected_and_missing_dates_backfilled(client):
    first = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Batch Integrity Med",
            "batch_lot_number": "BI-001",
            "manufacturing_date": "2026-01-10",
            "expiry_date": "2028-01-10",
            "description": "Label crease.",
        },
    )
    assert first.status_code == 201

    conflict = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Batch Integrity Med",
            "batch_lot_number": "BI-001",
            "manufacturing_date": "2026-02-01",
            "description": "Different manufacture date on same lot.",
        },
    )
    assert conflict.status_code == 409

    # Filling previously missing batch dates succeeds when consistent.
    no_dates = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Batch Integrity Med",
            "batch_lot_number": "BI-002",
            "description": "No dates supplied initially.",
        },
    )
    assert no_dates.status_code == 201
    with_dates = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Batch Integrity Med",
            "batch_lot_number": "BI-002",
            "manufacturing_date": "2026-03-01",
            "expiry_date": "2027-03-01",
            "description": "Supplied missing dates later.",
        },
    )
    assert with_dates.status_code == 201
    with SessionLocal() as db:
        batch = db.scalar(select(Batch).where(Batch.lot_number == "BI-002"))
        assert batch.manufacture_date.isoformat() == "2026-03-01"
        assert batch.expiry_date.isoformat() == "2027-03-01"


def test_concurrent_product_and_batch_creation_reuse_single_rows(client):
    def create_one(idx: int):
        with _new_demo_client() as c:
            return c.post(
                "/api/v1/complaints",
                json={
                    "product_name": "Concurrent Prod",
                    "product_strength_grade": "100mg",
                    "batch_lot_number": "CONC-LOT-1",
                    "description": f"Concurrent complaint {idx}",
                    "severity": "Minor",
                    "priority": "Low",
                },
            ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(create_one, range(4)))
    assert all(code == 201 for code in statuses)

    with SessionLocal() as db:
        products = db.scalars(select(Product).where(Product.normalized_name == "concurrent prod")).all()
        assert len(products) == 1
        batches = db.scalars(select(Batch).where(Batch.product_id == products[0].id)).all()
        assert len(batches) == 1
        prior_count = ComplaintRepository(db).count_prior_complaints_for_batch(batches[0].id)
        assert prior_count == 4


# --- 4. Query correctness, missing priority, reassessment, zero quantity ---


def test_repeat_batch_escalates_missing_priority_and_reassessment_excludes_self(client):
    first = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Priority Null Product",
            "batch_lot_number": "PN-001",
            "description": "Minor carton scuff.",
        },
    )
    assert first.status_code == 201
    assert first.json()["priority"] is None

    # Reassessment on the sole complaint on this batch must see batch_has_prior_complaints=False.
    with patch(
        "app.ai.nodes.risk_classify.call_llm_for_json",
        return_value={"severity": "Minor", "priority": "Low", "confidence": 0.9, "reasoning": "Single complaint."},
    ) as risk_llm:
        with patch("app.ai.nodes.risk_classify.build_risk_user_prompt") as prompt_builder:
            prompt_builder.return_value = "prompt"
            reassess = client.post(f"/api/v1/complaints/{first.json()['id']}/risk-assessment")
    assert reassess.status_code == 200
    assert prompt_builder.call_args.args[2] is False
    risk_llm.assert_called_once()

    # Second complaint on same batch with omitted priority must escalate to Medium.
    second = client.post(
        "/api/v1/complaints",
        json={
            "product_name": "Priority Null Product",
            "batch_lot_number": "PN-001",
            "description": "Second minor carton scuff.",
        },
    )
    assert second.status_code == 201
    assert second.json()["priority"] == "Medium"


def test_completeness_treats_zero_quantity_as_valid_present_value():
    record = {
        "complaint_source": "Email",
        "customer_name": "Clinic A",
        "product_name": "Product X",
        "batch_lot_number": "LOT-0",
        "manufacturing_date": "2026-01-01",
        "expiry_date": "2027-01-01",
        "quantity_affected": 0,
        "complaint_type": "Labeling",
        "complaint_date": "2026-02-01",
        "description": "Zero units opened; printing typo noticed on box.",
        "severity": "Minor",
        "priority": "Low",
    }
    with patch("app.ai.nodes.completeness.call_llm_for_json", return_value={"warnings": []}):
        result = check_completeness(record)
    assert result["is_complete"] is True
    assert "Quantity Affected" not in result["missing_fields"]


# --- 5. Idempotent complaint creation ---


def test_idempotent_submission_replay_conflict_and_distinct_requests(client):
    payload = {
        "product_name": "Idemp Product",
        "batch_lot_number": "IDEMP-1",
        "description": "Outer box torn.",
        "severity": "Minor",
        "priority": "Low",
    }
    first = client.post("/api/v1/complaints", json=payload, headers={"Idempotency-Key": "key-alpha"})
    assert first.status_code == 201
    assert "idempotency-replayed" not in {k.lower() for k in first.headers}

    replay = client.post("/api/v1/complaints", json=payload, headers={"Idempotency-Key": "key-alpha"})
    assert replay.status_code == 200
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json()["id"] == first.json()["id"]

    # Same key with different payload -> 409 Conflict.
    conflict = client.post(
        "/api/v1/complaints",
        json={**payload, "description": "Different description."},
        headers={"Idempotency-Key": "key-alpha"},
    )
    assert conflict.status_code == 409

    # Different key -> separate legitimate complaint.
    second = client.post("/api/v1/complaints", json=payload, headers={"Idempotency-Key": "key-beta"})
    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]


def test_concurrent_identical_idempotent_requests_create_single_record(client):
    payload = {
        "product_name": "Concurrent Idemp Product",
        "batch_lot_number": "CIDEMP-1",
        "description": "Identical retry storm.",
        "severity": "Minor",
        "priority": "Low",
    }
    auth_header = client.headers["Authorization"]

    def submit_once(_):
        with TestClient(app) as c:
            return c.post(
                "/api/v1/complaints",
                json=payload,
                headers={"Authorization": auth_header, "Idempotency-Key": "storm-key-1"},
            )

    with ThreadPoolExecutor(max_workers=5) as pool:
        responses = list(pool.map(submit_once, range(5)))

    assert all(r.status_code in (200, 201) for r in responses)
    ids = {r.json()["id"] for r in responses}
    assert len(ids) == 1
    with SessionLocal() as db:
        count = db.scalar(
            select(func.count(Complaint.id)).where(Complaint.idempotency_key == "storm-key-1")
        )
        assert count == 1


@pytest.mark.skipif(
    engine.dialect.name != "postgresql",
    reason="Row-level SELECT ... FOR UPDATE serialization for concurrent repeat-batch escalation requires PostgreSQL.",
)
def test_concurrent_repeat_batch_escalation_never_leaves_all_low(client):
    def submit_one(idx: int):
        with _new_demo_client() as c:
            return c.post(
                "/api/v1/complaints",
                json={
                    "product_name": "Concurrent Escalation Med",
                    "product_strength_grade": "250mg",
                    "batch_lot_number": "CONC-ESC-1",
                    "description": f"Concurrent minor label issue {idx}.",
                    "severity": "Minor",
                    "priority": "Low",
                },
            )

    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(submit_one, range(3)))

    assert all(r.status_code == 201 for r in responses)
    priorities = sorted(r.json()["priority"] for r in responses)
    # Exactly one first complaint remains Low; subsequent concurrent ones escalate to Medium.
    assert priorities.count("Low") == 1
    assert priorities.count("Medium") == 2


def test_concurrent_extraction_draft_reuse_allows_only_one_save(client):
    with patch("app.services.extraction_service.run_extraction_pipeline", return_value=_mock_pipeline()):
        extracted = client.post("/api/v1/complaints/extract", data={"text": "Single-use concurrent draft"})
    assert extracted.status_code == 200
    draft_id = extracted.json()["extraction_id"]
    auth_header = client.headers["Authorization"]

    def attempt_save(idx: int):
        with TestClient(app) as c:
            return c.post(
                "/api/v1/complaints",
                json={
                    "product_name": "Concurrent Draft Med",
                    "batch_lot_number": f"CONC-DRF-{idx}",
                    "description": f"Attempt {idx} claiming same draft.",
                    "extraction_id": draft_id,
                },
                headers={"Authorization": auth_header},
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(attempt_save, range(4)))

    statuses = sorted(r.status_code for r in responses)
    assert statuses == [201, 409, 409, 409]
    with SessionLocal() as db:
        saved_count = db.scalar(
            select(func.count(Complaint.id))
            .join(Product, Complaint.product_id == Product.id)
            .where(Product.normalized_name == "concurrent draft med")
        )
        assert saved_count == 1


# --- 6. Migration 0002 -> 0003 upgrade & legacy compatibility ---


def test_migration_0003_preserves_legacy_records_and_labels_legacy_provenance(monkeypatch):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_url = f"sqlite:///{Path(tmp) / 'legacy.db'}"
        monkeypatch.setattr(settings, "DATABASE_URL", db_url)
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "0002")

        eng = create_engine(db_url)
        with eng.begin() as conn:
            conn.execute(text("INSERT INTO products (id, name, strength_grade) VALUES (1, 'Legacy Vit', '500mg')"))
            conn.execute(text("INSERT INTO batches (id, product_id, lot_number) VALUES (1, 1, 'LEG-001')"))
            conn.execute(
                text(
                    "INSERT INTO complaints (id, product_id, batch_id, description, severity, priority, status) "
                    "VALUES (1, 1, 1, 'Legacy complaint', 'Minor', 'Low', 'Pending Triage')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO ai_extractions (id, complaint_id, extracted_json, model_used, confidence_score) "
                    "VALUES (1, 1, '{\"description\":\"Legacy complaint\"}', 'old-model', 0.75)"
                )
            )

        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            prod = conn.execute(text("SELECT normalized_name, normalized_strength FROM products WHERE id=1")).one()
            assert prod == ("legacy vit", "500mg")
            ext = conn.execute(text("SELECT provenance_source, extraction_id FROM ai_extractions WHERE id=1")).one()
            assert ext == ("legacy_client_snapshot", None)
            complaint = conn.execute(text("SELECT description FROM complaints WHERE id=1")).scalar_one()
            assert complaint == "Legacy complaint"
        eng.dispose()


def test_migration_0003_rejects_duplicate_legacy_products_without_deleting(monkeypatch):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_url = f"sqlite:///{Path(tmp) / 'conflict.db'}"
        monkeypatch.setattr(settings, "DATABASE_URL", db_url)
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "0002")

        eng = create_engine(db_url)
        with eng.begin() as conn:
            conn.execute(text("INSERT INTO products (id, name, strength_grade) VALUES (1, 'Dup Med', '10mg')"))
            conn.execute(text("INSERT INTO products (id, name, strength_grade) VALUES (2, ' dup  med ', '10MG')"))

        with pytest.raises(RuntimeError, match="conflicting legacy products"):
            command.upgrade(cfg, "head")

        with eng.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM products")).scalar_one()
            assert count == 2
        eng.dispose()
