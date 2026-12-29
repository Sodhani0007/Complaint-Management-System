"""Reproducible local performance benchmark (isolated SQLite or TEST_DATABASE_URL).

Measures p50/p95 latency, throughput, error rate, and SQL query counts for
complaint list, detail, search/filter, summary, creation, and lifecycle
transitions against a seeded synthetic dataset. NEVER target production Neon
or Render deployments.

Usage (from backend/):
  python -m benchmarks.bench_complaints --records 200 --iterations 40 --concurrency 4
"""

import argparse
import os
import platform
import statistics
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

# Configure isolated SQLite before importing app modules (which construct the
# SQLAlchemy engine from settings.DATABASE_URL at import time).
_BENCH_TMP = tempfile.TemporaryDirectory(prefix="complaints-bench-")
_DEFAULT_BENCH_URL = f"sqlite:///{Path(_BENCH_TMP.name) / 'bench.sqlite'}"
_RAW_DB_URL = os.environ.get("TEST_DATABASE_URL") or _DEFAULT_BENCH_URL
if "neon.tech" in _RAW_DB_URL or "onrender.com" in _RAW_DB_URL:
    raise RuntimeError("Refusing to benchmark against remote production hosts")
os.environ["DATABASE_URL"] = _RAW_DB_URL
os.environ["ENVIRONMENT"] = "test"
os.environ["DEBUG"] = "false"
os.environ["GROQ_API_KEY"] = ""
os.environ["COMPLAINTS_PER_DAY"] = "100000"
os.environ["AI_REQUESTS_PER_DAY"] = "100000"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.core.security import hash_password, issue_session  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402, F401
    ai_extraction,
    complaint_document,
    complaint_status_event,
)
from app.models.auth import User  # noqa: E402
from app.models.batch import Batch  # noqa: E402
from app.models.complaint import Complaint, ComplaintStatus, Priority, Severity  # noqa: E402
from app.models.product import Product, normalize_identity_part  # noqa: E402


def _pctl(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int((pct / 100.0) * len(ordered) + 0.9999) - 1))
    return round(ordered[idx], 2)


def _measure(label: str, fn: Callable[[], int], *, iterations: int, concurrency: int) -> dict:
    latencies: list[float] = []
    errors = 0
    started_all = time.perf_counter()

    def _run_one(_i: int) -> tuple[float, bool]:
        t0 = time.perf_counter()
        status = fn()
        return (time.perf_counter() - t0) * 1000.0, (200 <= status < 300)

    if concurrency <= 1:
        results = [_run_one(i) for i in range(iterations)]
    else:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            results = list(pool.map(_run_one, range(iterations)))

    total_s = time.perf_counter() - started_all
    for ms, ok in results:
        latencies.append(ms)
        if not ok:
            errors += 1

    return {
        "operation": label,
        "iterations": iterations,
        "concurrency": concurrency,
        "errors": errors,
        "error_rate": round(errors / iterations, 4),
        "p50_ms": _pctl(latencies, 50),
        "p95_ms": _pctl(latencies, 95),
        "mean_ms": round(statistics.mean(latencies), 2),
        "throughput_rps": round(iterations / total_s, 1) if total_s > 0 else None,
    }


def _seed_synthetic(session_factory, count: int) -> list[int]:
    severities = [Severity.MINOR, Severity.MAJOR, Severity.CRITICAL]
    priorities = [Priority.LOW, Priority.MEDIUM, Priority.HIGH]
    with session_factory() as db:
        admin = User(
            email="bench-admin@example.invalid",
            role="admin",
            password_hash=hash_password("bench-password-16plus-chars"),
            active=True,
        )
        db.add(admin)
        db.flush()
        products = []
        batches = []
        for p in range(10):
            name = f"Synthetic Drug {p}"
            prod = Product(
                name=name,
                strength_grade="500mg",
                normalized_name=normalize_identity_part(name),
                normalized_strength="500mg",
            )
            db.add(prod)
            db.flush()
            products.append(prod)
            batch = Batch(product_id=prod.id, lot_number=f"BENCH-{p:03d}")
            db.add(batch)
            db.flush()
            batches.append(batch)

        ids: list[int] = []
        for i in range(count):
            c = Complaint(
                product_id=products[i % len(products)].id,
                batch_id=batches[i % len(batches)].id,
                customer_name=f"Synthetic Clinic {i % 25}",
                description=f"Synthetic packaging scuff item {i}; no adverse event reported.",
                severity=severities[i % 3],
                priority=priorities[i % 3],
                status=ComplaintStatus.PENDING_TRIAGE,
                complaint_source="Email",
            )
            db.add(c)
            db.flush()
            ids.append(c.id)
        db.commit()
        return ids


def run_benchmark(records: int, iterations: int, concurrency: int) -> None:
    db_url = _RAW_DB_URL
    is_sqlite = db_url.startswith("sqlite")

    engine = create_engine(
        db_url,
        connect_args={"check_same_thread": False} if is_sqlite else {},
    )
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    query_count = 0
    query_lock = threading.Lock()

    @event.listens_for(engine, "before_cursor_execute")
    def _count_sql(*_args, **_kwargs):
        nonlocal query_count
        with query_lock:
            query_count += 1

    def _override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    import logging

    logging.disable(logging.INFO)
    app.dependency_overrides[get_db] = _override_get_db
    try:
        ids = _seed_synthetic(session_factory, records)
        with session_factory() as db:
            admin = db.query(User).filter_by(email="bench-admin@example.invalid").first()
            token = issue_session(db, admin)["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        client = TestClient(app)
        # Measure exact SQL query counts for single requests (N+1 regression check).
        q_results = {}
        for label, url in [
            ("list_page_20", "/api/v1/complaints?page=1&page_size=20"),
            ("list_page_50", "/api/v1/complaints?page=1&page_size=50"),
            ("detail", f"/api/v1/complaints/{ids[-1]}"),
            ("search_filter", "/api/v1/complaints?q=Clinic+5&severity=Major&page=1&page_size=20"),
            ("summary", "/api/v1/complaints/summary"),
        ]:
            query_count = 0
            resp = client.get(url, headers=headers)
            assert resp.status_code == 200, f"{label} failed: {resp.status_code}"
            q_results[label] = query_count

        # Write counter for create + transition
        create_idx = 0
        create_lock = threading.Lock()

        def _create_one() -> int:
            nonlocal create_idx
            with create_lock:
                create_idx += 1
                idx = create_idx
            r = client.post(
                "/api/v1/complaints",
                json={
                    "product_name": f"Bench Write Drug {idx % 5}",
                    "product_strength_grade": "250mg",
                    "batch_lot_number": f"BW-{idx:04d}",
                    "customer_name": "Bench Customer",
                    "description": "Synthetic minor scuff during benchmark.",
                    "severity": "Minor",
                    "priority": "Low",
                },
                headers={**headers, "Idempotency-Key": f"bench-key-{idx}"},
            )
            return r.status_code

        tx_idx = 0
        tx_lock = threading.Lock()

        def _transition_one() -> int:
            nonlocal tx_idx
            with tx_lock:
                cid = ids[tx_idx % len(ids)]
                tx_idx += 1
            r = client.post(
                f"/api/v1/complaints/{cid}/transitions",
                json={
                    "target_status": "Under Investigation",
                    "expected_version": 1,
                    "note": "Benchmark transition",
                },
                headers=headers,
            )
            return r.status_code

        print(f"Hardware: {platform.processor() or platform.machine()} | OS: {platform.system()} {platform.release()}")
        print(f"Python: {platform.python_version()} | DB: {'SQLite (temp file)' if is_sqlite else 'PostgreSQL'}")
        print(f"Dataset size: {records} synthetic complaints | Iterations: {iterations} | Concurrency: {concurrency}")
        print("\nSQL query counts (single request, N+1 check):")
        for k, v in q_results.items():
            print(f"  {k}: {v} queries")

        print("\nEndpoint timings:")
        rows = [
            _measure(
                "GET list (page_size=20)",
                lambda: client.get("/api/v1/complaints?page=1&page_size=20", headers=headers).status_code,
                iterations=iterations,
                concurrency=concurrency,
            ),
            _measure(
                "GET detail",
                lambda: client.get(f"/api/v1/complaints/{ids[-1]}", headers=headers).status_code,
                iterations=iterations,
                concurrency=concurrency,
            ),
            _measure(
                "GET search+filter",
                lambda: client.get(
                    "/api/v1/complaints?q=Clinic+5&severity=Major&page=1&page_size=20", headers=headers
                ).status_code,
                iterations=iterations,
                concurrency=concurrency,
            ),
            _measure(
                "GET summary",
                lambda: client.get("/api/v1/complaints/summary", headers=headers).status_code,
                iterations=iterations,
                concurrency=concurrency,
            ),
            _measure("POST create", _create_one, iterations=min(20, iterations), concurrency=1),
            _measure("POST transition", _transition_one, iterations=min(20, iterations), concurrency=1),
        ]
        for row in rows:
            print(
                f"  {row['operation']}: p50={row['p50_ms']}ms p95={row['p95_ms']}ms "
                f"mean={row['mean_ms']}ms rps={row['throughput_rps']} "
                f"errors={row['errors']}/{row['iterations']} (conc={row['concurrency']})"
            )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        _BENCH_TMP.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local complaint API benchmark")
    parser.add_argument("--records", type=int, default=200)
    parser.add_argument("--iterations", type=int, default=40)
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args()
    run_benchmark(args.records, args.iterations, args.concurrency)
