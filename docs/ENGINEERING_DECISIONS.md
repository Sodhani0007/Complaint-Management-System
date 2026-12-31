# Engineering Decisions & Trade-Offs

Concise architecture decision record (ADR) summarizing the major choices made across Phases 1–6, why additional infrastructure was deliberately avoided, and the resulting trade-offs. See also [`docs/decisions/0001-free-demo.md`](decisions/0001-free-demo.md) for the original free-demo deployment ADR.

---

## Decision Summary

| # | Decision | Rationale | Key Trade-Off |
| --- | --- | --- | --- |
| 1 | **Modular monolith** (`router → service → repository → models`, thin AI nodes) | Fast local debugging, single deployable service, strict transaction boundaries between DB and HTTP, no RPC serialization overhead. | Scales vertically and via replicas before requiring service extraction. |
| 2 | **PostgreSQL 16 (Neon) in prod; SQLite supported for fast tests** | ACID transactions, `FOR UPDATE` row locking, real Alembic migrations, and serverless Neon free tier; SQLite enables fast offline dev/unit tests while CI runs both SQLite and PostgreSQL 16. | SQLite lacks `FOR UPDATE` row locking; two PG-only concurrency tests are explicitly skipped on SQLite and run on PostgreSQL 16 CI. |
| 3 | **Deterministic safety net layered on top of LLMs** | An LLM must never be the sole gate for safety-critical complaints. `contains_safety_keyword()` (with conservative full-sentence negation grammar) runs inside `classify_risk` **and** again at persistence in `ComplaintService.create_complaint()` against both trusted original source text and final reviewer description. | Simple keyword grammar cannot replace clinical NLP; hedged wording is routed to human review via deterministic cues instead of guessing. |
| 4 | **Human-in-the-loop intake & explicit review cues** | Users review and edit every extracted field before save. `finalize.py` flags missing required fields, confidence `< 0.50`, schema warnings, risk fallbacks, prompt-injection patterns, vague descriptions, hedged safety wording, and explicitly supplied invalid ISO calendar dates (`38a84c7`). | Adds operator friction on ambiguous cases, intentionally favoring safety/accuracy over zero-touch automation. |
| 5 | **Idempotency keys + optimistic concurrency** | `Idempotency-Key` scoped by session/user with SHA-256 request fingerprinting (`uq_complaint_idempotency`) prevents double-submissions on network retries (`200` + `Idempotency-Replayed: true`, `409` on payload mismatch). Lifecycle transitions check `expected_version` atomically in `UPDATE ... WHERE version = :expected` (`409` on race). | Clients must handle `409 Conflict` and prompt refresh; background modal sync intentionally preserves dirty admin edits. |
| 6 | **Server-owned AI provenance + immutable audit history** | Phase 2 replaced client-supplied extraction metadata with server-owned `ai_extractions` drafts bound to `actor_user_id` and `session_token_hash`, consumed via atomic conditional `UPDATE ... WHERE complaint_id IS NULL AND consumed_at IS NULL`. Phase 3 added append-only `complaint_status_events` persisted atomically with status changes. | Unsaved drafts expire (`120 min`) and are cleaned up opportunistically on new extractions rather than via a background cron worker. |
| 7 | **Server-side pagination + SQL aggregation + eager loading** | `list_complaints` filters/sorts/paginates in SQL with `X-Total-Count` and eager-loads `product`, `batch`, `extractions`, and `status_events` (`joinedload`/`selectinload`) to eliminate N+1 queries. `/summary` runs SQL aggregates instead of counting the current page. Frontend opens the modal immediately and caches list results per session (`30s` TTL). | Cache is in-memory per browser session; background refreshes must carefully guard against stale responses and post-logout repopulation. |
| 8 | **Single unified LLM retry loop with workflow budgets** | Disabled SDK hidden retries (`max_retries=0` on `ChatGroq`) to avoid compounded retry storms (`graph retries × SDK retries`). One loop in `llm_client.py` classifies errors, honors `Retry-After`, applies jittered backoff, and enforces `WorkflowBudget` (`6` calls, `45s` deadline) plus a `BoundedSemaphore(4)`. | In-process semaphore does not coordinate RPM across multiple replicas; synchronous socket reads cannot enforce millisecond-exact preemption. |
| 9 | **Transaction-local `SET LOCAL statement_timeout` for Neon PgBouncer** | Phase 5 startup initially failed on Render with `OperationalError` during `seed()` because Neon's PgBouncer transaction pooler rejected libpq startup `options=-c statement_timeout=15000` (while Alembic `env.py` succeeded without `options`). Replaced with a `SessionLocal` `after_begin` listener issuing `SET LOCAL statement_timeout` inside outer PostgreSQL transactions. | Raw `engine.connect()` calls (such as `/ready`) do not run `SessionLocal` listeners and rely on `connect_timeout` + `pool_pre_ping`. |
| 10 | **In-memory opaque bearer sessions (no `localStorage`, no third-party cookies)** | Frontend stores tokens strictly in JS memory, backend persists only SHA-256 `token_hash` in `auth_sessions`. Works cleanly across separate Render frontend/backend origins with instant server-side logout revocation. | Refreshing the browser tab signs the user out — acceptable for a synthetic demo, would move to HttpOnly SameSite cookies on a shared production domain. |

---

## Why Additional Infrastructure Was Deliberately Avoided

| Excluded Tech | Why It Was Not Added | Trigger to Reconsider |
| --- | --- | --- |
| **Microservices** | Single domain with strong cross-entity transactions (`product → batch → complaint → ai_extraction → status_event`). Splitting would add distributed transaction complexity with no benefit at current team/traffic scale. | Independent team ownership or sharply asymmetric compute scaling. |
| **Redis / Distributed Rate Limiter** | Atomic SQL `UPDATE` on `usage_buckets` persists daily demo quotas across restarts with zero extra managed service cost. `BoundedSemaphore(4)` handles single-instance concurrency. | Multi-replica horizontal scaling requiring shared per-tenant RPM/burst control. |
| **Kafka / Celery / Background Queues** | Document parsing (`≤ 10 MB`, bounded in memory) and LangGraph calls run in FastAPI threadpool within a `45s` workflow deadline. Adding brokers adds operational overhead and failure modes. | Durable long-running OCR/batch ingestion, virus scanning pipelines, or async email notifications. |
| **Vector DB / Embeddings** | Duplicate detection uses `difflib.SequenceMatcher` + same-batch boost over the latest `20` same-product complaints — deterministic, free, zero external index. | Thousands of complaints per product or demonstrated need for cross-phrasing semantic deduplication. |
| **Kubernetes** | Declarative `render.yaml` with CI-gated auto-deploys matches single-instance free-tier constraints with minimal ops burden. | Multi-region HA, strict compliance network segmentation, or autoscaling workloads. |

---

## What Remains Intentionally Deferred (Not Built)

- Multi-tenant `organization_id` isolation and row-level authorization.
- Account management (self-signup, password reset, MFA, email verification).
- Durable object storage, malware scanning, and lifecycle retention for uploaded files (`complaint_documents` table exists in schema but is unused).
- Root Cause Analysis (RCA) and CAPA management modules.
- Automated backup-restore drills, OpenTelemetry tracing, and external uptime/error alerting.
- Independent pharmaceutical QA / pharmacovigilance validation of prompts, safety keywords, and rubric.

---

## Resume Bullet Options (Strictly Verified Claims)

> **Accuracy rules:** Do not drop the "60-case synthetic held-out" qualifier from `98%`, do not claim "0% hallucinations globally", and do not claim regulated clinical/GxP readiness. Live Phase 6 metrics apply to evaluated pre-fix commit `4ed4cea`.

### Software Engineering (General)
- Built and deployed a full-stack pharmaceutical-style complaint management platform (React/TypeScript/Redux, FastAPI, PostgreSQL 16, Alembic, LangGraph) with CI-gated Render/Neon deployment, `149` passing PostgreSQL CI tests, and `94%` measured backend statement coverage.
- Eliminated complaint inbox N+1 queries via SQLAlchemy eager loading (`joinedload`/`selectinload`) and server-side pagination/aggregation, cutting list queries to a constant count while adding instant-open modal UX with background sync and dirty-draft protection.
- Diagnosed and fixed a production Neon PgBouncer startup outage (`OperationalError` from libpq startup `options`) by replacing startup flags with transaction-local `SET LOCAL statement_timeout`, adding sanitized SQLSTATE startup diagnostics and regression tests.

### Backend / Full-Stack Engineering
- Designed a normalized 9-table PostgreSQL schema (Alembic `0001`–`0004`) enforcing normalized product identity, batch metadata conflict checks, `Idempotency-Key` SHA-256 request fingerprinting, PostgreSQL `FOR UPDATE` repeat-batch locking, and optimistic `version` concurrency with immutable status audit events.
- Replaced client-supplied AI metadata with server-owned `ai_extractions` drafts bound to actor and session token hash, using an atomic conditional `UPDATE` inside the save transaction to prevent spoofing, cross-session reuse, and concurrent double-attachment.
- Implemented an accessible, responsive React complaint-detail modal (focus trap, `Escape` close, focus restoration, scroll lock, unsaved-note preservation), structured JSON logging with secret redaction, `X-Request-ID` correlation, security headers, and upload parser zip-bomb/encryption bounds.

### AI / ML Engineering
- Engineered a LangGraph extraction and risk-classification pipeline (`openai/gpt-oss-20b` / `openai/gpt-oss-120b`) with strict Pydantic validation, deterministic safety escalation layered on both raw source text and final human-reviewed descriptions, and human-in-the-loop review cues.
- Built a reproducible, version-controlled AI evaluation harness (`backend/evals/`) with frozen synthetic benchmarks, Wilson CIs, exact McNemar tests, and paired baseline-vs-candidate comparisons—preserving quota-compromised runs and separating fallback escalations from raw model overrides.
- Improved field-level extraction accuracy from **94.5% (567/600)** to **98.0% (588/600)**, priority accuracy from **61.7% (37/60)** to **85.0% (51/60)**, manual-review F1 from **0.6957** to **0.8889**, and reduced null-GT hallucinations from **8/144 to 0/144** while maintaining **13/13** critical safety recall on a 60-case synthetic held-out set *(pre-fix commit `4ed4cea`)*.

### Forward-Deployed / Solutions Engineering
- Delivered a live, zero-budget shared demo (Render + Neon + Groq) with strict synthetic-data environment guards (`is_demo_environment_isolated()`), atomic PostgreSQL daily quotas, memory-only bearer sessions, and a sample-driven fallback workflow requiring no API key.
- Hardened LLM provider reliability after diagnosing rate-limit failures in evaluation by disabling hidden SDK retries, enforcing a unified `Retry-After`-aware backoff loop, capping total workflow calls (`6`) and wall-clock deadline (`45s`), and adding sanitized error fallbacks that preserve manual complaint intake during outages.
- Authored an operations runbook, architecture diagrams, comparative evaluation reports, and an independent weighted audit transparently distinguishing portfolio maturity (`84/100`) from regulated pharmaceutical production readiness.
