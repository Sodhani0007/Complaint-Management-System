# Final Technical Audit — Phase 7

- **Audited commit / branch:** `main` @ `15256c8` (reviewed on branch `docs/final-audit-and-portfolio`)
- **Audit type:** Independent code, schema, security, test, CI, evaluation-artifact, and live read-only review
- **Production code changes during Phase 7:** **None** (documentation/review phase only)
- **Critical release blockers for the public synthetic demo:** **None verified**

---

## 1. Executive Summary & Dual Verdict

| Dimension | Verdict | Explanation |
| --- | --- | --- |
| **Portfolio / Engineering Maturity** | **84 / 100** | Strong modular monolith with real transactional integrity, server-owned AI provenance, reproducible paired AI evaluation, disciplined CI (SQLite + PostgreSQL 16 + Playwright + audits), and verified Neon/Render deployment. Remaining gaps are mostly intentional free-tier constraints, one unused schema table, transitive unfixed `orjson`, and small synthetic eval scope. |
| **Real Pharmaceutical Production Readiness (GxP / 21 CFR Part 11 / Multi-Tenant)** | **NOT READY** | Explicitly lacks multi-tenant `organization_id` isolation, electronic-signature/compliance controls, MFA/account management, malware-scanned durable upload storage, distributed rate limiting, automated backup-restore drills, APM/alerting, and independent QA/pharmacovigilance validation. |

---

## 2. Transparent Weighted Scorecard (Portfolio / Engineering Maturity)

| Category | Weight | Score | Key Evidence & Deductions |
| --- | ---: | ---: | --- |
| Architecture & system design | 15 | **13** | Clean `router → service → repository → models` layering; thin LangGraph nodes; shared deterministic safety logic across intake/save/reassess; zero over-engineering. *(-2: unused `complaint_documents`/`UPLOAD_STORAGE_DIR`; single-tenant only.)* |
| Code quality & maintainability | 10 | **9** | Clear typing, zero Ruff errors, clean `tsc -b`, well-scoped exceptions & docstrings. *(-1: minor dead config, older baseline metadata quirk, `complaint_service.py` at 517 lines combining lifecycle + bonus tools.)* |
| Security | 15 | **12** | PBKDF2-SHA256 (`600k`), hashed opaque sessions, `is_demo_environment_isolated()`, server-owned provenance bound to actor+session, atomic conditional updates, security headers, log redaction, parser encryption/zip-bomb bounds, backend safety floor, prompt-injection cues. *(-3: 4 unfixed transitive `orjson==3.13.0` CVEs ignored; no app-level CSP/HSTS; no org isolation/MFA/malware scanning.)* |
| Database & API engineering | 10 | **9** | Normalized 9-table schema, Alembic `0001`–`0004` (`alembic check` clean), unique normalized product/batch/idempotency constraints, PG `FOR UPDATE`, optimistic `version` locking, append-only `complaint_status_events`, `X-Total-Count`, `/summary` SQL aggregates, `SET LOCAL statement_timeout`. *(-1: unused `complaint_documents` table; `/ready` uses raw `engine.connect()`.)* |
| Performance & scalability | 10 | **7** | Eager-loaded relations (N+1 eliminated), indexed filters/sorts, instant modal + 30s session-scoped cache, `AbortController`, bounded pool + recycle. *(-3: free-tier cold starts, in-process-only LLM semaphore, global demo quotas, `difflib` top-20 duplicate scan.)* |
| Testing & verification | 10 | **9** | `149` PG16 CI tests (`0` skip), `147` SQLite tests (`2` intentional PG-only skips), **94%** measured backend statement coverage (`1,989` stmts, `125` missed), migration + real PG concurrency tests, Playwright smoke CI, `pip-audit` + `npm audit`. *(-1: no frontend unit/component suite beyond Playwright smoke, hardcoded Windows `.venv` in `playwright.config.ts`, `start.py` at 59%.)* |
| Deployment & operational reliability | 10 | **8** | Declarative `render.yaml`, CI-gated deploys, `/health` & `/ready`, unified LLM retry/deadline/`Retry-After`/budget loop, JSON structured logs + `X-Request-ID`, sanitized SQLSTATE startup logs, Neon pooler fix verified live, `OPERATIONS_RUNBOOK.md`. *(-2: single-process `app.start`, no automated backup-restore drill or external alerting/APM, free-tier sleep.)* |
| AI implementation & evaluation | 10 | **9** | LangGraph retry loop, strict Pydantic validation, dual-layer deterministic safety, human-in-the-loop cues, frozen versioned datasets, clean paired baseline vs. candidate eval, preserved quota-compromised run, McNemar + Wilson CIs. *(-1: small `n=60` synthetic set, `+60.3%` token increase, post-eval fix `38a84c7` offline-only, no clinical validation.)* |
| UI/UX & accessibility | 5 | **4** | Accessible responsive `ComplaintDetailModal` (focus trap, Escape, restore focus, scroll lock, unsaved-note preservation), skeletons, search/filter/sort/pagination, KPI bar, review alerts; fresh desktop/mobile/admin screenshots captured. *(-1: refresh signs out due to in-memory token trade-off, no automated axe audit.)* |
| Documentation & developer experience | 5 | **4** | Thorough phase/eval/ops docs plus Phase 7 README, Mermaid `ARCHITECTURE.md`, `ENGINEERING_DECISIONS.md`, `FINAL_TECHNICAL_AUDIT.md`, and `INTERVIEW_GUIDE.md`. *(-1: initial `architecture.md` moved to `ARCHITECTURE_INITIAL_DESIGN.md` for traceability, hardcoded Windows `.venv` in Playwright config.)* |
| **Total** | **100** | **84** | **Honest portfolio score: 84 / 100** |

### Comparison vs. Original Pre-Hardening Baseline (`70 / 100`)

The original independent audit scored the earlier baseline commit (`3fdb9a4`) at **`70 / 100`** (57 passing backend tests, 90% coverage, no server-owned provenance, discarded low-confidence error, missing lifecycle/modal/pagination, no formal AI eval, no operational hardening).

**Methodology difference disclosure:** This Phase 7 scorecard uses the 10 explicit rubric weights above and evaluates the full deployed system after Phases 1–6 (security, provenance, concurrency, lifecycle, responsiveness, Phase 4/6 benchmarks, Phase 5 reliability/Neon recovery). The `+14` point delta is **not** a strictly identical re-grading instrument, and no category is awarded full points where real engineering or operational gaps remain.

---

## 3. Verified Remaining Issues & Risks

> Every item below was verified against repository code, CI logs, or live read-only probes. "Verified Issue" means directly confirmed in code/assets; "Potential Risk" means residual runtime exposure depending on scale or inputs.

| # | Severity | Status | File / Location | Finding & Technical Implication | Recommended Fix | Impact / Effort |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | **High** *(real multi-tenant prod only)* | Verified Design Boundary | `backend/app/core/security.py`, `backend/app/models/` | No `organization_id` tenant column or row-level authorization; public demo intentionally shares synthetic records. Safe *only* because `is_demo_environment_isolated()` blocks non-demo accounts in prod demo mode. | Add tenant scoping, org RBAC, MFA, and password reset before handling private multi-tenant data. | High / Large |
| 2 | **Medium** | Potential Risk | `backend/requirements.txt`, `.github/workflows/ci.yml` | Transitive dependency `orjson==3.13.0` (pulled via LangChain/LangSmith) has 4 unfixed upstream advisories (`PYSEC-2026-4403..4406`), explicitly ignored in CI `pip-audit`. | Re-check upstream `orjson` release periodically and bump once patched; remove ignore flags in CI. | Medium / Low |
| 3 | **Medium** | Verified Limitation | `backend/app/start.py`, `render.yaml` | Single-process launcher runs Alembic migrations, seed, and Uvicorn in one container. Unsafe if scaled to multiple concurrent replicas (migration race). | Move `alembic upgrade head` and bootstrap seed into a dedicated release command/job before scaling replicas > 1. | Medium / Low–Med |
| 4 | **Medium** | Verified Trade-off | `backend/evals/reports/v2_1_candidate_phase6_retry.json` | Phase 6 Candidate uses **`153,213` tokens** vs. Baseline **`95,594` tokens** (`+60.3%`, driven by longer rubric/untrusted-data input prompts: `52,289 → 103,025`). | Monitor token cost under real load; consider compacting repeated rubric phrasing only with a fresh held-out re-evaluation. | Medium / Low |
| 5 | **Low–Med** | Potential Risk | `backend/app/ai/llm_client.py` | `LLM_MAX_CONCURRENT_REQUESTS=4` is an in-process `BoundedSemaphore` — does **not** enforce distributed RPM across replicas. | Introduce Redis/gateway rate limiting only when scaling horizontally or approaching provider RPM limits. | Low–Med / Med |
| 6 | **Low–Med** | Potential Risk | `backend/app/services/document_service.py` | Parser checks encrypted PDFs, 50-page limit, 500 DOCX entries, 25 MB uncompressed, 100:1 ratio, and 20k chars, but cannot fully block single-page vector/image bombs, deeply nested XML in small DOCX, or large EML headers. | Add OS/subprocess CPU/memory caps or async sandboxed scanning if accepting untrusted public uploads at scale. | Low–Med / Med |
| 7 | **Low** | Verified Issue | `backend/app/models/complaint_document.py`, `backend/app/config.py` | `complaint_documents` table (from migration `0001`) and `UPLOAD_STORAGE_DIR` exist, but uploads are parsed in memory and discarded; zero code writes to this table. | Either drop unused config/plan object-storage attachment feature in a future migration, or document explicitly as reserved. | Low / Low |
| 8 | **Low** | Verified Issue | `backend/app/main.py#L117` | `/ready` uses raw `engine.connect()`, bypassing `SessionLocal` `after_begin` `SET LOCAL statement_timeout` (relies on `connect_timeout` + `pool_pre_ping`). | Optionally execute `SET LOCAL` inside an explicit transaction block on `/ready`. | Low / Low |
| 9 | **Low** | Verified Limitation | `backend/app/ai/llm_client.py` | Synchronous `httpx`/socket reads cap per-attempt timeouts against remaining `WorkflowBudget` deadline, but cannot guarantee millisecond-strict wall-clock preemption on stalled I/O. | Accept for sync threadpool, or migrate to async I/O + task cancellation if strict SLAs are required. | Low / Med |
| 10 | **Low** | Resolved in Phase 7 | `docs/images/*.png` | Previously stale `demo-inbox.png` has been replaced with authentic current captures of the inbox/KPIs/filters, intake review form, complaint-detail modal, mobile modal (`390×844`, no overflow), and isolated local admin lifecycle/audit timeline. | Recapture only after future UI changes. | Low / Done |
| 11 | **Low** | Verified Issue | `backend/evals/reports/v2_1_baseline_3dc427e.json` | Older `3dc427e` harness wrote `"dataset_version": "1.0.0"` in metadata even though `dataset_sha256` (`0302336ddd29...`) and `heldout_sha256` (`31544dbadec1...`) prove it evaluated `dataset_v2_1.jsonl` (`v2.1.0`). | Preserve untouched as historical evidence; disclosed here and in `AI_QUALITY_PHASE6.md`. | Low / None |
| 12 | **Low** | Verified Limitation | `backend/app/ai/nodes/validate.py` (`38a84c7`) | Post-eval deterministic invalid ISO source-date review check was verified **offline only**; live Phase 6 benchmark numbers strictly describe pre-fix commit `4ed4cea`. | Re-evaluate on a fresh held-out set when next running paid live benchmarks. | Low / Low |
| 13 | **Low** | Verified Issue | `frontend/playwright.config.ts#L10-L12` | Hardcodes `..\.venv\Scripts\python.exe` on Windows; fails locally if venv lives elsewhere (CI Linux uses `python -m app.start` and passes). | Allow env override (`PLAYWRIGHT_PYTHON`) in a future DX pass. | Low / Low |
| 14 | **Low** | Verified Limitation | `backend/app/services/complaint_service.py#L430` | Duplicate check uses `difflib.SequenceMatcher` over latest 20 same-product records; misses heavily paraphrased complaints or older records on high-volume products. | Move to embeddings/search index only if justified by production duplicate volume. | Low / Med |
| 15 | **Low** | Verified Issue | `backend/app/core/security.py#L94` | Global daily demo buckets (`30` AI, `100` writes) are shared across all visitors, and failed requests consume quota intentionally. | Intentional free-tier cost cap; acceptable for shared demo. | Low / None |
| 16 | **Low** | Verified Notice | `.github/workflows/ci.yml` | GitHub Actions `checkout@v4`, `setup-node@v4`, `setup-python@v5` emit Node 20 runner deprecation warnings (non-failing). | Upgrade actions versions when GitHub publishes Node 24 majors. | Low / Low |

---

## 4. Phase 7 Release Verification Results

| Check | Scope / Environment | Result |
| --- | --- | --- |
| **Python Lint** | `ruff check app evals` | `All checks passed!` |
| **Backend Tests + Coverage** | Local SQLite, Python 3.14.2 (`pytest tests/ -q --cov=app`) | **`147 passed, 2 skipped, 1 warning` (`19.21s`)**, **`94%` coverage** (`1,989` stmts, `125` missed; lowest: `start.py` `59%` `__main__`, `document_service.py` `89%`) |
| **Alembic Schema Consistency** | Fresh SQLite temp DB (`upgrade head`, `check`, `current`) | `No new upgrade operations detected.`, `0004 (head)` |
| **Backend Dependency Audit** | `pip-audit -r backend/requirements.txt` (4 documented unfixed `orjson` ignores) | `No known vulnerabilities found, 8 ignored` (4 duplicated IDs) |
| **Frontend Type Check & Build** | `npx tsc -b && npm run build` | Clean (`vite v6.4.6`, `117` modules, `284.02 kB` JS / `93.47 kB` gzip, `9.00 kB` CSS / `2.71 kB` gzip, `1.21s`) |
| **Frontend Dependency Audit** | `npm audit --omit=dev --audit-level=high` | `found 0 vulnerabilities` |
| **GitHub Actions CI (`main` @ `15256c8`, run `52926543961`)** | Ubuntu, Python 3.12, Node 22, PostgreSQL 16, Chromium | **6 / 6 `success`**: `Python Lint`, `Backend Tests (sqlite)`, `Backend Tests (postgres)` (`149 passed, 0 skipped` reported at merge), `Frontend Build`, `Frontend Type Check`, `Browser Smoke Test` (`2 passed`) |
| **Local Playwright** | Windows host | Skipped locally — `playwright.config.ts` expects `..\.venv\Scripts\python.exe`; verified on CI Linux (`Browser Smoke Test`: `success`). |
| **Dataset Checksums & Report Math** | Local Python verification script | Verified `dataset_v1/v2/v2_1` split checksums, raw `v2_1_baseline_3dc427e.json` & `v2_1_candidate_phase6_retry.json` counts, `v2_1_comparison_retry.json` deltas, and exact two-sided McNemar p-values (`exact_extraction`: `p=0.00235`, `priority_final`: `p=0.00131`, `manual_review`: `p=0.21875`, `severity_final`: `p=1.00000`). |
| **Live Read-Only Check** *(0 AI calls, 0 writes)* | Render Frontend & Backend | FE `200` (`assets/index-Dj6BtDJ5.js`), `/health` `200` + `X-Request-ID`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`; `/ready` `200`; `auth/config` `{"demo_enabled":true,"live_ai_enabled":true}`; demo login `role=demo` (`3600s`); `complaints` `TOTAL=3` (`id=1..3`, `Pending Triage`, `v=1`, `hist=0`); `summary` matches; `logout` `204` → post-logout `401`. |

---

## 5. Evaluation Artifact Integrity Note

- All historical Phase 4 (`dataset_v1.jsonl`, `live_heldout_v1*`, corrected summary) and Phase 6 (`dataset_v2.jsonl`, `dataset_v2_1.jsonl`, `v2_1_baseline_3dc427e`, quota-compromised `v2_1_candidate_phase6`, clean retry `v2_1_candidate_phase6_retry`, paired comparisons) artifacts remain intact and unmodified.
- Phase 6 live headline numbers (`588/600` = `98%` field-level accuracy, `51/60` = `85%` priority, `13/13` critical recall, `0/144` null-GT hallucinations, `0.8889` manual-review F1) are attributed strictly to evaluated pre-fix commit **`4ed4cea`**, **not** post-eval fix `38a84c7`.
- **Note on `dataset_v2_1` per-field regressions:** While `complaint_source` (`0.7000 → 0.9833`), `complaint_type` (`0.9167 → 1.0000`), `batch_lot_number` (`0.9667 → 1.0000`), and `product_strength_grade` (`0.9833 → 1.0000`) improved, `customer_name` dipped slightly (`0.9000 → 0.8833`, `7` missed vs `6`) and `quantity_affected` dipped (`1.0000 → 0.9667`, `2` missed vs `0`).

---

## 6. Screenshot Status & Reproduction Instructions

### Updated Authentic Repository Screenshots (Synthetic Local Data Only)

Captured in Phase 7 against isolated local SQLite instances with `GROQ_API_KEY=""` (zero paid AI calls, zero production writes, zero real credentials):

- [`docs/images/demo-desktop.png`](images/demo-desktop.png) — Current landing / sign-in page (`1280×800`).
- [`docs/images/demo-intake.png`](images/demo-intake.png) — Complaint intake & synthetic sample loaded into the editable review form (`1280×800`).
- [`docs/images/demo-inbox.png`](images/demo-inbox.png) — Current Saved complaints inbox with KPI cards, search/filter/sort toolbar, and repeat-batch priority escalation (replaces stale pre-Phase 3 inline detail screenshot).
- [`docs/images/demo-detail-modal.png`](images/demo-detail-modal.png) — Accessible `ComplaintDetailModal` open over dimmed backdrop showing provenance label, read-only demo notice, and status history.
- [`docs/images/demo-modal-mobile.png`](images/demo-modal-mobile.png) — Mobile responsive modal viewport (`390×844`, zero horizontal overflow verified programmatically).
- [`docs/images/admin-lifecycle-modal.png`](images/admin-lifecycle-modal.png) — Isolated local admin view (`DEMO_MODE=false`, synthetic `owner@example.com`) showing lifecycle controls, resolution summary, and immutable timestamped `complaint_status_events` audit timeline.

No screenshots were fabricated or synthetically edited.

### How to Recapture Screenshots Locally

1. **Public demo mode** (`DEMO_MODE=true`, `GROQ_API_KEY=""`): start the backend on a temporary SQLite DB and frontend on `http://localhost:5173`, then capture landing, synthetic intake, inbox/KPIs, open modal, and `390×844` mobile modal.
2. **Admin-only lifecycle controls** *(isolated local environment only — never create admin accounts on public Render)*:
   ```bash
   cd backend
   DATABASE_URL=sqlite:///./screenshot_demo.db DEMO_MODE=false \
     ADMIN_EMAIL=owner@example.com ADMIN_PASSWORD='LocalOnlyStrongPassword123!' \
     python -m app.start
   ```
   Sign in via *Owner sign-in* on `http://localhost:5173`, load/save a synthetic sample, transition it (`Pending Triage → Under Investigation → Resolved`), capture the modal with `Status History`, and delete `screenshot_demo.db` afterward.

---

## 7. 60–90-Second Recruiter Demo Script

1. **0:00–0:15 — Problem & Landing Page:** Open https://complaints-demo.onrender.com/. *"This is a pharmaceutical-style complaint desk built with React, FastAPI, PostgreSQL, and LangGraph. It turns unstructured complaints into reviewed, auditable records — using synthetic data only."* Click **Enter demo**.
2. **0:15–0:35 — Intake & Human-in-the-Loop:** Click **Load synthetic sample** (or paste a short synthetic complaint containing `"contamination"` if Live AI quota is open). Point out structured fields, editable review form, and safety-keyword escalation. Mention: *"AI output never writes directly to the database — deterministic safety rules run inside the graph and again at the persistence boundary against the trusted server-stored source text."*
3. **0:35–0:55 — Searchable Inbox & Instant Modal:** Switch to **Saved complaints**. Highlight server-side KPI summary cards, search/filter controls, and pagination. Click **Complaint #3** to show the accessible `ComplaintDetailModal` opening immediately with backdrop, keyboard focus trap, `Escape` support, provenance label, and repeat-batch escalation (`Minor/Low → Minor/Medium → Major/High` on seeded complaints).
4. **0:55–1:15 — Security & Engineering Rigor:** Show the read-only lifecycle notice (*"Shared demo accounts cannot mutate saved workflow states; admins get optimistic version locking and append-only audit events."*). Mention the `149` passing PostgreSQL CI tests, `94%` backend coverage, Neon PgBouncer `SET LOCAL` pooler fix, and Phase 6 frozen benchmark (`94.5% → 98.0%` field accuracy, `61.7% → 85.0%` priority accuracy, `13/13` critical recall on 60 synthetic held-out cases).
5. **1:15–1:25 — Close:** Mention `docs/ARCHITECTURE.md`, `docs/FINAL_TECHNICAL_AUDIT.md`, and `docs/AI_QUALITY_PHASE6.md` for full evidence and honest limitations.
