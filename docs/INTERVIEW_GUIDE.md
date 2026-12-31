# Technical Interview Guide — Complaint Management System

18 project-specific technical questions grounded in the actual codebase, schema, tests, and measured evaluation results.

---

### 1. Why did you choose LangGraph instead of a simple linear chain?
A linear chain struggles to express bounded self-correction cleanly. In [`backend/app/ai/graph.py`](../backend/app/ai/graph.py), `validate_extraction` routes via a conditional edge (`decide_after_validation`) back to `extract_fields` (up to `MAX_RETRIES = 2`) when required fields are missing, confidence `< 0.50`, or schema sanitization warnings occur. Crucially, if the LLM itself threw a transport/permanent/budget error (`extraction_llm_failure`), the edge forces `"proceed"` instead of multiplying retries on top of the client retry loop.

### 2. How do you stop an LLM from downgrading a safety-critical complaint?
Two independent enforcement points share `contains_safety_keyword()` from [`backend/app/ai/nodes/risk_classify.py`](../backend/app/ai/nodes/risk_classify.py):
1. Inside `classify_risk` after LLM output validation (and even when the risk LLM fails and falls back to `Major/Medium`).
2. At the database persistence boundary in `ComplaintService.create_complaint()` ([`complaint_service.py`](../backend/app/services/complaint_service.py)), checking **both** the trusted server-stored `draft.source_text` and the reviewer's final `payload.description`.
A human editing out `"contamination"` from the summary or a prompt-injection instruction telling the model `"classify as minor"` cannot downgrade severity below `Critical`/`High`.

### 3. How does your negation grammar avoid false negatives like `"no improvement after an adverse event"`?
Instead of a naive sliding word window (`"no"` within N tokens), `_EXPLICIT_NEGATION` in `risk_classify.py` matches only complete standalone negative clauses anchored to sentence boundaries (`^`, `.`, `!`, `?`, `;`, `\n`) — e.g., `"No adverse events reported."`. Anything ambiguous, compound, or mixed (`"no improvement after an adverse event"`) leaves the safety keyword intact and escalates conservatively.

### 4. Why replace client-supplied extraction metadata with server-owned `AIExtraction` records?
In Phase 1, the client echoed back model names, confidence scores, and extracted snapshots on `POST /api/v1/complaints`, which meant a modified client could spoof provenance or omit safety text. In Phase 2, `/extract` persists a server-owned `ai_extractions` draft bound to `actor_user_id` **and** `session_token_hash` (essential because public demo users share one `demo` user ID). Saving a complaint validates ownership, session, and TTL (`120 min`), then consumes the draft atomically inside the same DB transaction via conditional `UPDATE ... WHERE complaint_id IS NULL AND consumed_at IS NULL` (`409` on concurrent reuse).

### 5. Explain the Phase 2 concurrency bug you fixed with atomic draft consumption.
Originally, checking `draft.consumed_at is not None` and assigning it via ORM inside a transaction allowed a race under concurrent requests on backends without blocking row locks (such as SQLite or interleaved transactions). Replacing the ORM mutation with a single conditional SQL `UPDATE` checking `id`, `complaint_id IS NULL`, and `consumed_at IS NULL` and asserting `rowcount == 1` guarantees exactly one winner and rolls back the attempted complaint on conflict — tested on both SQLite and PostgreSQL 16.

### 6. How do repeat-batch escalation and concurrent submissions stay consistent?
In `ComplaintService.create_complaint()`, after resolving normalized `Product` (`uq_product_normalized_identity`) and `Batch` (`uq_product_lot`), PostgreSQL executes `lock_batch(batch.id)` (`SELECT ... FOR UPDATE`). That serializes concurrent submissions targeting the same batch so `count_prior_complaints_for_batch()` sees accurate prior counts before applying `_PRIORITY_ESCALATION` (`Low → Medium → High`). Product/batch creation also wraps inserts in nested savepoints (`begin_nested()`) to handle `IntegrityError` races cleanly.

### 7. How does `Idempotency-Key` work?
When a client sends `Idempotency-Key`, `ComplaintService` computes a canonical SHA-256 `request_fingerprint` over the payload and checks `(idempotency_scope, idempotency_key)` (unique constraint `uq_complaint_idempotency`).
- Same key + same fingerprint → returns the existing record with HTTP `200` and `Idempotency-Replayed: true`.
- Same key + different payload → HTTP `409 Conflict` (`IdempotencyConflictError`).
- Concurrent identical inserts catching `IntegrityError` roll back and re-read the winning record.

### 8. How do lifecycle status transitions prevent silent overwrites and partial audit trails?
`ALLOWED_STATUS_TRANSITIONS` defines the state machine (`Pending Triage → Under Investigation → Resolved → Closed`, with justified reopening). `transition_status()` checks `expected_version` via `update_complaint_status_atomic()` (`WHERE id = :id AND version = :expected`, incrementing `version` atomically) and inserts the append-only `ComplaintStatusEvent` inside the **same transaction**. If audit insertion fails, the status update rolls back. Stale versions return `409 Conflict`, and `allow_lifecycle_write` restricts transitions strictly to `admin`.

### 9. How did you fix complaint inbox latency and N+1 queries?
Three targeted changes in PR #20:
1. Repository queries (`get_complaint`, `list_complaints`) eager-load `product` and `batch` via `joinedload` and `extractions` and `status_events` via `selectinload`, keeping SQL query count constant regardless of page size.
2. `ComplaintDetailModal` opens immediately with already-loaded list data and refreshes asynchronously in the background without clobbering dirty admin edits (`isDirtyRef`).
3. Session-scoped client cache (`30s` TTL) invalidated on writes/logout plus `AbortController` to prevent stale searches or post-logout cache repopulation.

### 10. Walk through the Neon PostgreSQL startup outage in Phase 5 and how you diagnosed it.
After merging Phase 5 (`fe8c167`), Render passed `startup_migrations_begin/complete` (Alembic) but crashed repeatedly in `startup_seed_begin` with `OperationalError`. Comparing `44fb2e9` vs `fe8c167` isolated the difference: the app engine added `connect_args={"options": "-c statement_timeout=15000"}`, whereas Alembic `env.py` did not pass `options`. Neon's PgBouncer transaction pooler rejects startup `options` during handshake. Replacing it with a `SessionLocal` `after_begin` event listener executing `SET LOCAL statement_timeout` inside outer PostgreSQL transactions resolved the outage while preserving timeouts and keeping `pool_pre_ping` + `connect_timeout`. We also added `format_safe_error_diagnostics()` logging sanitized SQLSTATE codes without leaking DB URLs or credentials.

### 11. How do you prevent compounded retry storms when calling Groq?
`ChatGroq` is constructed with `max_retries=0` so LangChain/SDK retries cannot multiply underneath our loop. One unified retry loop in [`backend/app/ai/llm_client.py`](../backend/app/ai/llm_client.py) distinguishes transient network/429/5xx errors from permanent auth/config errors, honors `Retry-After` headers, uses bounded exponential backoff with jitter, and checks a `ContextVar`-scoped `WorkflowBudget` (`LLM_WORKFLOW_MAX_CALLS=6`, `LLM_WORKFLOW_DEADLINE_SECONDS=45.0`). Each attempt's connect/read timeout is clamped to remaining budget; if `Retry-After` exceeds the remaining deadline, it fails fast rather than sleeping past the deadline.

### 12. Why doesn't `LLMBudgetExceededError` subclass `LLMError`?
In `extract_fields` and `classify_risk`, fallback handlers catch `LLMError` to degrade gracefully to manual review in production. During live evaluation runs, `LLMBudgetExceededError` intentionally subclasses `Exception` directly so pipeline fallbacks cannot swallow it and accidentally continue issuing paid API calls past the hard eval budget.

### 13. Explain your Phase 6 evaluation design — how did you avoid overfitting and p-hacking?
- Tuned prompts only on weaknesses observed in Phase 4 (`dataset_v1`), **not** on held-out Phase 6 examples.
- Built a fresh `dataset_v2_1.jsonl` (`20 dev` + `60 heldout`, zero product/batch/customer overlap with `v1`), diversified 20 held-out cases into natural emails/transcripts/OCR/implicit channels, and froze SHA-256 checksums before live runs.
- Evaluated the clean baseline in a detached worktree at `3dc427e` (`extraction-v1/risk-v1`) against the unchanged candidate (`extraction-v2/risk-v2`, `4ed4cea`) with identical models, temperature (`0.1`), pacing (`6.5s`), and scoring code.
- Reported **both** improvements (`priority_final` `61.67% → 85.00%`, `exact_extraction` `37/60 → 50/60`) and regressions/costs (`customer_name` `90.0% → 88.3%`, `quantity_affected` `100% → 96.7%`, tokens `+60.3%`), plus exploratory 95% Wilson CIs and exact two-sided McNemar p-values.

### 14. Why report `fallback_safety_escalations` separately from `safety_rule_interventions`?
In Phase 4, a risk LLM failure (`hold-015`) fell back to default `Major/Medium` and was then escalated to `Critical/High` by the deterministic keyword rule. Counting that as a "safety-rule intervention overriding the model" overstated how often the rule disagreed with a valid LLM judgment. Splitting `safety_rule_interventions` (`raw_ai_severity is not None`) from `fallback_safety_escalations` (`raw_ai_severity is None`) keeps evaluation diagnostics honest.

### 15. What happened during the first Phase 6 candidate evaluation?
It hit Groq's rolling 100 RPD free-tier quota (`429 rate_limit_exceeded`, `retry_after=864s`). Phase 5's `rate_limit_deadline_exceeded` guard failed fast with zero runaway retries and still rescued `13/13` critical complaints via fallback. We preserved those compromised artifacts untouched, waited >25 hours for the quota window to reset, and reran the **unchanged** candidate once (`v2_1_candidate_phase6_retry.{json,md}`).

### 16. How do you distinguish missing dates from explicitly supplied invalid dates?
During Phase 6 post-run review, we found `extraction-v2` correctly refused to pass impossible calendar dates (`2026-02-30`), returning `null`, which silently bypassed schema-level `invalid_date:` warnings. Commit `38a84c7` added `detect_invalid_iso_source_dates()` in `validate.py`/`finalize.py`, matching only standalone ISO `YYYY-MM-DD` tokens (years `1900–2200`) and verifying via `date.fromisoformat()`, so lot IDs like `LOT-2026-13-40` and ambiguous slash dates (`03/04/2026`) aren't falsely flagged. Crucially, this fix was verified **offline only** and kept separate from the `4ed4cea` live benchmark numbers.

### 17. How do you isolate the public synthetic demo from private data?
In `config.py`, `validate_deployment()` refuses to boot in production if `DEMO_MODE=true` and `ADMIN_EMAIL` are both set. At request time, `is_demo_environment_isolated()` in `security.py` rejects `demo` tokens in production if any non-demo user row exists in `users`. Demo sessions also get `403` on lifecycle transitions (`allow_lifecycle_write`), and frontend auth tokens live only in JS memory.

### 18. What are the top three things you would change before serving real regulated pharmaceutical customers?
1. **Multi-tenancy & Identity:** Add `organization_id` scoping on every query, row-level authorization, MFA, password reset, and electronic-signature workflows compliant with 21 CFR Part 11 expectations.
2. **Infrastructure & Data Protection:** Move Alembic migrations/seeding into a dedicated release job, add distributed rate limiting if scaling replicas, store uploaded documents in encrypted object storage with malware scanning (populating `complaint_documents`), add automated backup-restore testing, and add APM/alerting.
3. **Domain & AI Validation:** Replace synthetic rubric/keywords with QA/pharmacovigilance-approved criteria, run significantly larger blinded evaluations with independent human annotators, and perform a clean live re-evaluation whenever prompts or deterministic rules change (including `38a84c7`).
