# Operations Runbook

Concise operational reference for the **AI Complaint Management System** running on Render (static frontend + Python web service) and Neon PostgreSQL.

> **Disclaimer:** This runbook documents operational procedures and known limitations for the current free-tier public synthetic demo deployment. Disaster recovery and pharmaceutical regulatory compliance have **not** been independently certified or tested under production SLAs.

## 1. Environments & Deployment Topology

| Environment | Frontend | Backend | Database | `DEMO_MODE` | Admin Account |
| --- | --- | --- | --- | --- | --- |
| Local Dev | `http://localhost:5173` | `http://localhost:8000` | Local SQLite or PostgreSQL 16 | `true` (optional) | Optional via `.env` |
| Public Demo (Prod) | `https://complaints-demo.onrender.com` | `https://complaints-api-jxuj.onrender.com` | Synthetic-only Neon branch | `"true"` | **Forbidden** (must be unset) |
| Private Prod (future) | Separate static site | Separate Render service | Separate Neon database | `"false"` | Required (`ADMIN_EMAIL` + >=16-char `ADMIN_PASSWORD`) |

Production startup enforces isolation: `ENVIRONMENT=production` + `DEMO_MODE=true` + `ADMIN_EMAIL` fails fast on boot, and `is_demo_environment_isolated()` blocks demo sessions if non-demo users exist in the database.

## 2. Environment Variables

**Required (backend):**
- `DATABASE_URL` — Neon PostgreSQL connection string (`postgres://` normalized to `postgresql://`). Never commit or log.
- `CORS_ORIGINS` — JSON array of allowed origins (e.g., `["https://complaints-demo.onrender.com"]`).
- `ENVIRONMENT` — `production` in Render.
- `DEBUG` — must be `false` in production.
- `DEMO_MODE` — `true` on public demo only; `false` on private deployments.

**Optional / tuned defaults (`backend/app/config.py`):**
- `GROQ_API_KEY` — if unset, `/api/v1/auth/config` reports `live_ai_enabled: false` and AI endpoints return `503`; manual complaint entry remains operational.
- `GROQ_EXTRACTION_MODEL` (`openai/gpt-oss-20b`), `GROQ_REASONING_MODEL` (`openai/gpt-oss-120b`).
- `LLM_TIMEOUT_SECONDS` (`30.0`), `LLM_CONNECT_TIMEOUT_SECONDS` (`5.0`), `LLM_MAX_RETRIES` (`2`), `LLM_BACKOFF_BASE_SECONDS` (`0.5`), `LLM_BACKOFF_MAX_SECONDS` (`8.0`), `LLM_WORKFLOW_MAX_CALLS` (`6`), `LLM_WORKFLOW_DEADLINE_SECONDS` (`45.0`), `LLM_MAX_CONCURRENT_REQUESTS` (`4`).
- `DB_POOL_SIZE` (`5`), `DB_MAX_OVERFLOW` (`5`), `DB_POOL_RECYCLE_SECONDS` (`300`), `DB_POOL_TIMEOUT_SECONDS` (`10`), `DB_CONNECT_TIMEOUT_SECONDS` (`10`), `DB_STATEMENT_TIMEOUT_MS` (`15000`).
- `MAX_UPLOAD_SIZE_MB` (`10`), `MAX_PDF_PAGES` (`50`), `MAX_DOCX_UNCOMPRESSED_BYTES` (`26214400`), `MAX_DOCX_ARCHIVE_ENTRIES` (`500`), `MAX_TEXT_LENGTH` (`20000`).
- `AI_REQUESTS_PER_DAY` (`30`), `COMPLAINTS_PER_DAY` (`100`).
- `LOG_FORMAT` — empty defaults to `json` in production and `text` in development.

**Frontend:**
- `VITE_API_BASE_URL` — backend origin URL.

## 3. Deployment Workflow

1. Open a pull request into `main`. All six GitHub Actions checks must pass (`Python Lint`, `Backend Tests (sqlite)`, `Backend Tests (postgres)`, `Frontend Build`, `Frontend Type Check`, `Browser Smoke Test`).
2. Before merging any PR with an Alembic migration:
   - Create a recovery branch in Neon from production (e.g., `phaseN-backup`).
   - Run read-only pre-flight checks in Neon SQL Editor (current revision, row counts, constraint conflicts).
3. Merge into `main`. Render's `autoDeployTrigger: checksPass` deploys both services automatically once `main` CI succeeds.
4. Backend startup (`python -m app.start`) runs `alembic upgrade head`, idempotent `seed()`, then `uvicorn`.
5. Verify post-deploy health (Section 4).

## 4. Health & Readiness Verification

- **Liveness:** `GET /health` → HTTP `200` (`{"status":"ok",...}`). Intentionally does not call Neon or Groq.
- **Readiness:** `GET /ready` → HTTP `200` (`{"status":"ready"}`). Checks DB connectivity, `alembic_version == "0004"`, and `users` table readability; returns safe `503` if unavailable or unmigrated.
- **Smoke check (read-only, no AI calls):** `POST /api/v1/auth/demo`, `GET /api/v1/complaints?page=1&page_size=10`, `GET /api/v1/complaints/summary`, `POST /api/v1/auth/logout`, confirm reused token returns `401`.

## 5. Logs & Troubleshooting

Production emits single-line JSON logs to stdout (`ts`, `level`, `logger`, `request_id`, `message`). Every API response returns `X-Request-ID` (propagated if caller supplies a safe value, else generated).

Key events to filter in Render logs:
- `http_request` — method, route template, status code, elapsed ms.
- `llm_call_succeeded`, `llm_call_invalid_json`, `llm_call_failed` — model, attempt, category (`rate_limit`, `timeout`, `network_error`, `provider_5xx`, `auth_error`, `permanent_client_error`), status code, `retry_after`, latency.
- `extraction_llm_fallback`, `risk_classification_fallback`, `summary_llm_fallback` — degraded AI outcomes routed to manual review.
- `database_error`, `readiness_check_failed`, `startup_migrations_failed`, `startup_seed_failed`.
- `pdf_parse_failed`, `docx_parse_failed` — rejected untrusted uploads.

Logs automatically strip control characters and redact `Bearer` tokens, `gsk_*` keys, DB URLs, and credential assignments. Raw complaint text, customer names, and file contents are never logged.

## 6. AI Provider Outage & Rate-Limit Handling

- **Unified retry controller:** `ChatGroq` SDK retries are disabled (`max_retries=0`) so `call_llm_for_json` enforces all retry/backoff rules without compounding retries.
- **Retry policy:** Retries `429`, `408`, `5xx`, timeouts, network errors, and malformed JSON using bounded exponential backoff with jitter, honoring `Retry-After` when larger. Permanent errors (`400`/`401`/`403`/`404`/`422`) fail fast without retrying.
- **Workflow caps:** `LLM_WORKFLOW_MAX_CALLS` (`6`), `LLM_WORKFLOW_DEADLINE_SECONDS` (`45.0`), and in-process concurrency cap (`LLM_MAX_CONCURRENT_REQUESTS=4`). Graph validation retries are skipped after `extraction_llm_failure:*`.
- **Degraded behavior:** Extraction/risk failures fall back to manual review (`requires_manual_review=True`) while preserving deterministic safety-keyword escalation on original source text. Manual complaint entry continues working during Groq outages.
- **Evaluation pacing:** Local live evaluation supports `--min-interval-seconds` (e.g., `6.5` for Groq's 10 RPM tier). Never run live evaluations against production Neon or public demo quotas.

## 7. Database Migrations, Backups & Rollback

- **Current head revision:** `0004` (`complaint_lifecycle_and_history`).
- **Backups:** Create a named Neon branch before every schema change or destructive maintenance.
- **Migration failure:** Do **not** auto-downgrade production blindly. Check `startup_migrations_failed` in Render logs, verify `SELECT version_num FROM alembic_version;` in Neon, roll back the Render deploy to the prior commit, or restore from the pre-migration Neon branch if data was altered.
- **Application rollback:** In Render, redeploy the last known good commit. Because Phase 5 introduces no schema migration, rollback requires zero database changes.

## 8. Known Infrastructure Limitations

- **Free-tier cold starts:** Render sleeps idle web services; the first request after sleep incurs cold-start latency unrelated to SQL query performance.
- **Neon pooler startup compatibility:** Do not pass PostgreSQL startup `options` (e.g., `-c statement_timeout=...`) in `connect_args` or `DATABASE_URL` — Neon pooled endpoints (PgBouncer transaction mode) reject them with `OperationalError`. Instead, `backend/app/db/session.py` applies `SET LOCAL statement_timeout` inside each PostgreSQL `Session` outer transaction via `after_begin` (automatically reset on commit/rollback). Raw `engine.connect()` probes (such as `/ready`) rely on client-side `connect_timeout` and `pool_pre_ping`.
- **Single-worker launcher:** `app.start` runs migrations + seed + `uvicorn` in one process. Multi-replica deployments must move migrations and seeding into a dedicated release job.
- **In-process concurrency cap:** `LLM_MAX_CONCURRENT_REQUESTS` protects one worker process; multi-replica burst control would require upstream or shared throttling.
- **Groq on-demand rate limit:** Observed at **10 RPM** during Phase 4 evaluation; bursts across shared demo users can trigger `429` fallbacks to manual review.
- **Unresolved upstream dependency advisory:** `orjson==3.13.0` (transitive via LangGraph/LangSmith) has no published fix yet on PyPI (`PYSEC-2026-4403..4406` / `CVE-2026-111182`, `CVE-2026-111186`, `CVE-2026-111189`, `CVE-2026-120506`). Direct HTTP JSON parsing uses Python's standard `json` module, reducing exposure. CI explicitly ignores **only** those 4 IDs so any new CVE fails the build.
- **Deadline enforcement caveat:** `LLM_WORKFLOW_DEADLINE_SECONDS` (`45.0s`) is checked before each call, after eval pacing sleeps, after semaphore waits, and before retry sleeps, and caps per-call `httpx.Timeout`. However, synchronous socket/TLS/body-read behavior inside the HTTP client means a slow trickling response is **not** guaranteed to abort at the exact millisecond the deadline expires.
- **Document parser resource limits:** Page counts (`50`), DOCX archive entries (`500`), uncompressed DOCX bytes (`25 MB`), compression ratio (`100:1`), and extracted text length (`20,000` chars) defend against common zip bombs and oversized documents, but cannot fully prevent CPU/memory spikes from complex vector/image streams inside a single PDF page, malicious XML nesting inside a small DOCX entry, or large multipart headers inside an EML file before plain-text body extraction.
- **Concurrency vs. RPM rate limiting:** `LLM_MAX_CONCURRENT_REQUESTS` (`4`) caps simultaneous in-flight LLM calls per worker process; it is **not** a requests-per-minute (RPM) limiter. Shared bursts across users or multiple replicas can still trigger Groq's RPM cap (`429`).

## 9. Local Performance Benchmark Baseline

Reproducible script: `backend/benchmarks/bench_complaints.py` (never targets Render or Neon).

- **Environment:** `AMD64 Family 25 Model 68 Stepping 1`, Windows 11, Python `3.14.2`, isolated temp SQLite file
- **Workload:** `40` read iterations at `concurrency=4`; `20` write iterations at `concurrency=1`

| Endpoint | SQL Queries (`n=200` / `n=500`) | `n=200` p50 / p95 (rps, errors) | `n=500` p50 / p95 (rps, errors) |
| --- | --- | --- | --- |
| `GET /api/v1/complaints?page=1&page_size=20` | `6` / `6` | `53.7ms` / `61.56ms` (`74.2`, `0/40`) | `51.26ms` / `61.01ms` (`76.3`, `0/40`) |
| `GET /api/v1/complaints?page=1&page_size=50` | `6` / `6` | *(N+1 check only)* | *(N+1 check only)* |
| `GET /api/v1/complaints/{id}` | `5` / `5` | `30.37ms` / `35.8ms` (`125.4`, `0/40`) | `43.34ms` / `52.87ms` (`88.8`, `0/40`) |
| `GET /api/v1/complaints?q=Clinic+5&severity=Major` | `6` / `6` | `49.48ms` / `66.77ms` (`75.0`, `0/40`) | `54.06ms` / `73.82ms` (`70.4`, `0/40`) |
| `GET /api/v1/complaints/summary` | `3` / `3` | `26.29ms` / `29.27ms` (`149.3`, `0/40`) | `25.58ms` / `29.67ms` (`151.9`, `0/40`) |
| `POST /api/v1/complaints` | — | `29.39ms` / `42.64ms` (`30.9`, `0/20`) | `29.8ms` / `34.16ms` (`32.5`, `0/20`) |
| `POST /api/v1/complaints/{id}/transitions` | — | `21.1ms` / `27.99ms` (`45.1`, `0/20`) | `21.01ms` / `28.89ms` (`45.6`, `0/20`) |

*Note:* Query counts include 2 authentication queries (`AuthSession` + `User`) and stay constant between `page_size=20` and `page_size=50`, confirming no N+1 regression. Local SQLite numbers measure application/ORM overhead only and do **not** represent Neon network latency or Render free-tier cold starts.
