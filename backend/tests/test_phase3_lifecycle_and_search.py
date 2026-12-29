"""Phase 3 regression tests: complaint lifecycle state machine, authorization,
resolution validation, atomic audit history, optimistic concurrency, search,
filtering, sorting, pagination, summary metrics, and migration 0003 -> 0004.
"""

import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text

from app.config import settings
from app.core.security import issue_session
from app.db.session import SessionLocal
from app.main import app
from app.models.auth import User
from app.models.complaint import Complaint
from app.models.complaint_status_event import ComplaintStatusEvent


def _admin_client() -> TestClient:
    c = TestClient(app)
    resp = c.post(
        "/api/v1/auth/login",
        json={"email": settings.ADMIN_EMAIL, "password": settings.ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    c.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
    return c


def _viewer_client() -> TestClient:
    with SessionLocal() as db:
        viewer = db.scalar(select(User).where(User.email == "p3-viewer@example.invalid"))
        if viewer is None:
            viewer = User(email="p3-viewer@example.invalid", role="viewer", active=True)
            db.add(viewer)
            db.commit()
        token = issue_session(db, viewer)["access_token"]
    c = TestClient(app)
    c.headers["Authorization"] = f"Bearer {token}"
    return c


def _create_complaint(client: TestClient, **overrides) -> dict:
    payload = {
        "product_name": "Lifecycle Med",
        "product_strength_grade": "500mg",
        "batch_lot_number": "LC-LOT-001",
        "customer_name": "Apex Clinic",
        "description": "Minor outer carton scuff.",
        "severity": "Minor",
        "priority": "Low",
    }
    payload.update(overrides)
    resp = client.post("/api/v1/complaints", json=payload)
    assert resp.status_code == 201
    return resp.json()


# --- 1. Lifecycle transitions, authorization & resolution validation ---


def test_lifecycle_demo_and_viewer_cannot_transition_status(client):
    created = _create_complaint(client)
    attempt = client.post(
        f"/api/v1/complaints/{created['id']}/transitions",
        json={"target_status": "Under Investigation", "expected_version": 1, "note": "Demo attempt"},
    )
    assert attempt.status_code == 403

    with _viewer_client() as viewer:
        viewer_attempt = viewer.post(
            f"/api/v1/complaints/{created['id']}/transitions",
            json={"target_status": "Under Investigation", "expected_version": 1},
        )
        assert viewer_attempt.status_code == 403


def test_full_lifecycle_transitions_resolution_validation_and_audit_history(client):
    with _admin_client() as admin:
        created = _create_complaint(
            admin,
            batch_lot_number="LC-FULL-1",
            description="Visible contamination reported inside seal.",
            severity="Minor",
            priority="Low",
        )
        # Safety rule must still have escalated this on create.
        assert created["severity"] == "Critical"
        assert created["priority"] == "High"
        assert created["status"] == "Pending Triage"
        assert created["version"] == 1
        assert created["status_history"] == []
        assert created["allowed_transitions"] == ["Under Investigation"]
        cid = created["id"]

        # Skipping straight to Resolved or Closed is rejected (422).
        skip = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={
                "target_status": "Closed",
                "expected_version": 1,
                "resolution_summary": "Trying to skip investigation.",
            },
        )
        assert skip.status_code == 422

        # Pending Triage -> Under Investigation.
        step1 = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={
                "target_status": "Under Investigation",
                "expected_version": 1,
                "investigation_notes": "Quarantined batch for lab testing.",
                "note": "Assigned to QA investigator.",
            },
        )
        assert step1.status_code == 200
        b1 = step1.json()
        assert b1["status"] == "Under Investigation"
        assert b1["version"] == 2
        assert b1["severity"] == "Critical"  # safety classification untouched
        assert b1["priority"] == "High"
        assert len(b1["status_history"]) == 1
        assert b1["status_history"][0]["previous_status"] == "Pending Triage"
        assert b1["status_history"][0]["new_status"] == "Under Investigation"
        assert b1["status_history"][0]["actor_role"] == "admin"

        # Resolving without resolution_summary is rejected.
        missing_res = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={"target_status": "Resolved", "expected_version": 2},
        )
        assert missing_res.status_code == 422

        # Under Investigation -> Resolved.
        step2 = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={
                "target_status": "Resolved",
                "expected_version": 2,
                "resolution_summary": "Confirmed supplier seal defect; lot recalled and CAPA opened.",
            },
        )
        assert step2.status_code == 200
        b2 = step2.json()
        assert b2["status"] == "Resolved"
        assert b2["version"] == 3
        assert b2["resolved_at"] is not None

        # Resolved -> Closed.
        step3 = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={"target_status": "Closed", "expected_version": 3, "note": "QA Lead approved closure."},
        )
        assert step3.status_code == 200
        b3 = step3.json()
        assert b3["status"] == "Closed"
        assert b3["version"] == 4
        assert b3["closed_at"] is not None
        assert len(b3["status_history"]) == 3

        # Reopening Closed without a note is rejected; with a note succeeds.
        bad_reopen = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={"target_status": "Under Investigation", "expected_version": 4},
        )
        assert bad_reopen.status_code == 422

        reopen = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={
                "target_status": "Under Investigation",
                "expected_version": 4,
                "note": "Follow-up sample arrived from hospital.",
            },
        )
        assert reopen.status_code == 200
        assert reopen.json()["status"] == "Under Investigation"
        assert reopen.json()["closed_at"] is None
        assert len(reopen.json()["status_history"]) == 4


def test_optimistic_concurrency_conflict_prevents_silent_overwrite(client):
    with _admin_client() as admin:
        created = _create_complaint(admin, batch_lot_number="LC-CONC-1")
        cid = created["id"]

        ok = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={"target_status": "Under Investigation", "expected_version": 1},
        )
        assert ok.status_code == 200

        stale = admin.post(
            f"/api/v1/complaints/{cid}/transitions",
            json={"target_status": "Under Investigation", "expected_version": 1},
        )
        assert stale.status_code == 409


def test_concurrent_status_transitions_same_version_allow_only_one(client):
    with _admin_client() as admin:
        created = _create_complaint(admin, batch_lot_number="LC-RACE-1")
        cid = created["id"]
        auth_header = admin.headers["Authorization"]

    def attempt(_):
        with TestClient(app) as c:
            return c.post(
                f"/api/v1/complaints/{cid}/transitions",
                json={"target_status": "Under Investigation", "expected_version": 1, "note": "Race attempt"},
                headers={"Authorization": auth_header},
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(attempt, range(4)))

    assert sorted(r.status_code for r in responses) == [200, 409, 409, 409]
    with SessionLocal() as db:
        row = db.get(Complaint, cid)
        assert row.status.value == "Under Investigation"
        assert row.version == 2
        events = db.scalars(
            select(ComplaintStatusEvent).where(ComplaintStatusEvent.complaint_id == cid)
        ).all()
        assert len(events) == 1


def test_transition_audit_failure_rolls_back_status_change(client):
    with _admin_client() as admin:
        created = _create_complaint(admin, batch_lot_number="LC-ROLLBACK-1")
        cid = created["id"]

        with patch(
            "app.repositories.complaint_repository.ComplaintRepository.create_status_event",
            side_effect=RuntimeError("simulated audit write failure"),
        ):
            with pytest.raises(RuntimeError):
                admin.post(
                    f"/api/v1/complaints/{cid}/transitions",
                    json={"target_status": "Under Investigation", "expected_version": 1},
                )

        with SessionLocal() as db:
            row = db.get(Complaint, cid)
            assert row.status.value == "Pending Triage"
            assert row.version == 1
            events = db.scalars(
                select(ComplaintStatusEvent).where(ComplaintStatusEvent.complaint_id == cid)
            ).all()
            assert events == []


# --- 2. Search, filtering, sorting, pagination & summary metrics ---


def test_search_filter_sort_pagination_and_summary(client):
    with _admin_client() as admin:
        c1 = _create_complaint(
            admin,
            product_name="Alpha Search Drug",
            batch_lot_number="SRCH-ALPHA-01",
            customer_name="Zenith Pharmacy",
            severity="Minor",
            priority="Low",
            description="Minor box dent.",
        )
        c2 = _create_complaint(
            admin,
            product_name="Beta Search Drug",
            batch_lot_number="SRCH-BETA-02",
            customer_name="Orion Hospital",
            severity="Critical",
            priority="High",
            description="Possible allergic reaction reported.",
        )
        # Move c1 to Resolved via Under Investigation.
        admin.post(
            f"/api/v1/complaints/{c1['id']}/transitions",
            json={"target_status": "Under Investigation", "expected_version": 1},
        )
        admin.post(
            f"/api/v1/complaints/{c1['id']}/transitions",
            json={
                "target_status": "Resolved",
                "expected_version": 2,
                "resolution_summary": "Box replaced.",
            },
        )

        # Search by ID, product, batch, customer.
        by_id = admin.get("/api/v1/complaints", params={"q": str(c2["id"])})
        assert by_id.status_code == 200
        assert [r["id"] for r in by_id.json()] == [c2["id"]]
        assert by_id.headers["X-Total-Count"] == "1"

        by_batch = admin.get("/api/v1/complaints", params={"q": "SRCH-ALPHA"})
        assert [r["id"] for r in by_batch.json()] == [c1["id"]]

        by_customer = admin.get("/api/v1/complaints", params={"q": "orion"})
        assert [r["id"] for r in by_customer.json()] == [c2["id"]]

        # Filter by status, severity, priority.
        resolved = admin.get("/api/v1/complaints", params={"status": "Resolved"})
        assert any(r["id"] == c1["id"] for r in resolved.json())

        critical_high = admin.get(
            "/api/v1/complaints",
            params={"severity": "Critical", "priority": "High", "q": "Search Drug"},
        )
        assert [r["id"] for r in critical_high.json()] == [c2["id"]]

        # Sort by severity_desc and verify pagination total header.
        paged = admin.get(
            "/api/v1/complaints",
            params={"q": "Search Drug", "sort": "severity_desc", "page": 1, "page_size": 1},
        )
        assert paged.status_code == 200
        assert paged.headers["X-Total-Count"] == "2"
        assert paged.json()[0]["id"] == c2["id"]

        page2 = admin.get(
            "/api/v1/complaints",
            params={"q": "Search Drug", "sort": "severity_desc", "page": 2, "page_size": 1},
        )
        assert page2.json()[0]["id"] == c1["id"]

        # Summary reflects full DB, not just page_size=1.
        summary = admin.get("/api/v1/complaints/summary")
        assert summary.status_code == 200
        s = summary.json()
        assert s["total"] >= 2
        assert s["resolved"] >= 1
        assert s["critical"] >= 1
        assert s["open_unresolved"] == s["pending_triage"] + s["under_investigation"]
        assert s["total"] == s["open_unresolved"] + s["resolved"] + s["closed"]


# --- 3. Migration 0003 -> 0004 preservation ---


def test_migration_0004_preserves_phase2_records_without_fabricating_history(monkeypatch):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_url = f"sqlite:///{Path(tmp) / 'phase2.db'}"
        monkeypatch.setattr(settings, "DATABASE_URL", db_url)
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "0003")

        eng = create_engine(db_url)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO products (id, name, strength_grade, normalized_name, normalized_strength) "
                    "VALUES (1, 'Legacy P3', '10mg', 'legacy p3', '10mg')"
                )
            )
            conn.execute(text("INSERT INTO batches (id, product_id, lot_number) VALUES (1, 1, 'P3-LEG-1')"))
            conn.execute(
                text(
                    "INSERT INTO complaints (id, product_id, batch_id, description, severity, priority, status) "
                    "VALUES (1, 1, 1, 'Existing Phase 2 record', 'Minor', 'Low', 'Pending Triage')"
                )
            )

        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            row = conn.execute(text("SELECT description, status, version FROM complaints WHERE id=1")).one()
            assert row == ("Existing Phase 2 record", "Pending Triage", 1)
            events = conn.execute(text("SELECT COUNT(*) FROM complaint_status_events")).scalar_one()
            assert events == 0
        eng.dispose()


def test_list_complaints_uses_constant_query_count_without_n_plus_1(client):
    from sqlalchemy import event

    from app.db.session import engine

    with _admin_client() as admin:
        for i in range(5):
            _create_complaint(
                admin,
                product_name=f"Eager Product {i}",
                batch_lot_number=f"EAGER-{i}",
                customer_name=f"Clinic {i}",
            )

        def count_queries(page_size: int) -> int:
            statements: list[str] = []

            def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
                statements.append(statement)

            event.listen(engine, "before_cursor_execute", before_cursor_execute)
            try:
                resp = admin.get("/api/v1/complaints", params={"page": 1, "page_size": page_size})
                assert resp.status_code == 200
                assert len(resp.json()) == page_size
            finally:
                event.remove(engine, "before_cursor_execute", before_cursor_execute)
            # Filter out auth session lookup overhead — only count complaint/relation SELECTs.
            return sum(
                1
                for s in statements
                if s.lstrip().upper().startswith("SELECT")
                and (
                    "complaints" in s.lower()
                    or "ai_extractions" in s.lower()
                    or "complaint_status_events" in s.lower()
                )
            )

        q1 = count_queries(1)
        q5 = count_queries(5)
        assert q1 == q5
        assert q5 <= 4
