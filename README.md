# AI Complaint Management System

A full-stack pharmaceutical-style complaint intake, triage, and lifecycle management application built with **React**, **TypeScript**, **FastAPI**, **PostgreSQL**, **SQLAlchemy**, **Alembic**, and **LangGraph** (Groq).

Unstructured complaint reports (`.pdf`, `.docx`, `.eml`, `.txt`, or pasted text) are parsed into structured fields, assessed for severity and priority, checked by deterministic safety rules, reviewed by a human operator, and persisted with server-owned AI provenance, repeat-batch escalation, idempotency protection, and an auditable workflow lifecycle.

- **Live Demo:** https://complaints-demo.onrender.com/ *(shared synthetic sandbox; free-tier cold starts take ~30–60s)*
- **API:** https://complaints-api-jxuj.onrender.com (`/health`, `/ready`, `/docs`)
- **Repository:** https://github.com/Sodhani0007/Complaint-Management-System
- **Docs:** [Architecture](docs/ARCHITECTURE.md) · [Engineering Decisions](docs/ENGINEERING_DECISIONS.md) · [Final Audit](docs/FINAL_TECHNICAL_AUDIT.md) · [Operations Runbook](docs/OPERATIONS_RUNBOOK.md) · [AI Evaluation (v1)](docs/AI_EVALUATION.md) · [AI Quality (Phase 6)](docs/AI_QUALITY_PHASE6.md) · [Interview Guide](docs/INTERVIEW_GUIDE.md)

> **Important Scope Notice:** This is an engineering portfolio application using **synthetic data only**. It is **not** a validated clinical, pharmacovigilance, or GxP/21 CFR Part 11 regulatory system.

![Complaint Desk landing page](docs/images/demo-desktop.png)

<details>
<summary><strong>More screenshots</strong> (synthetic local capture: intake, inbox, detail modal, mobile, and isolated admin lifecycle)</summary>

| Intake & Synthetic Sample Review | Saved Complaints Dashboard & Filters |
| :---: | :---: |
| ![Intake and review form](docs/images/demo-intake.png) | ![Saved complaints inbox with KPIs and filters](docs/images/demo-inbox.png) |

| Accessible Detail Modal (Demo Read-Only) | Mobile Responsive Modal (`390×844`) |
| :---: | :---: |
| ![Complaint detail modal](docs/images/demo-detail-modal.png) | ![Mobile complaint detail modal](docs/images/demo-modal-mobile.png) |

**Admin Lifecycle Controls & Immutable Status History** *(captured in an isolated local environment with `DEMO_MODE=false`; public demo remains read-only for workflow transitions)*:

![Admin lifecycle controls and audit timeline](docs/images/admin-lifecycle-modal.png)

</details>

---

## Key Capabilities

- **Document & Text Intake:** Parses `.pdf`, `.docx`, `.eml`, and `.txt` in memory with bounded streaming reads, encrypted-PDF rejection, page/text caps, and DOCX zip-bomb checks (`pypdf`, `python-docx`).
- **AI Extraction & Risk Pipeline (LangGraph + Groq):** `extract_fields → validate_extraction → (bounded retry) → classify_risk → finalize` with strict Pydantic output validation, split timeouts, `Retry-After`-aware backoff, workflow-wide call budget (`6` calls) and deadline (`45s`), and an in-process concurrency semaphore (`4`).
- **Deterministic Safety Net & Human-in-the-Loop:** Keyword-based safety escalation with conservative negation handling runs inside the graph **and** again at the database persistence boundary against both server-stored original source text and final reviewer-edited descriptions. Low confidence, schema warnings, hedged safety wording, prompt-injection cues, vague descriptions, and explicitly supplied invalid ISO calendar dates trigger explicit manual-review flags.
- **Server-Owned AI Provenance:** `/api/v1/complaints/extract` stores drafts (`AIExtraction`) bound to the authenticated actor and session token hash. Saving a complaint atomically consumes the draft via conditional `UPDATE`, preventing client spoofing, expired references, cross-session reuse, and double-attachment.
- **Data Integrity & Concurrency:** Normalized product identity (`uq_product_normalized_identity`), batch conflict protection (`uq_product_lot`), PostgreSQL `FOR UPDATE` row locking for repeat-batch priority escalation, and `Idempotency-Key` request fingerprinting (`uq_complaint_idempotency`).
- **Complaint Lifecycle & Audit History:** Admin-enforced state machine (`Pending Triage → Under Investigation → Resolved → Closed`, with justified reopening), optimistic `version` locking (`409 Conflict`), and atomic `complaint_status_events` audit trail. Shared demo accounts are read-only for saved complaint lifecycle transitions.
- **Searchable Inbox & Accessible Modal:** Server-side search, severity/priority/status filters, sorting, pagination (`X-Total-Count`), and SQL-aggregated `/api/v1/complaints/summary` KPIs. `ComplaintDetailModal` opens immediately from loaded list data, syncs in the background without overwriting unsaved notes, traps keyboard focus, closes on `Escape`, and restores focus.
- **Observability & Hardening:** Single-line JSON structured logs in production with secret/URL redaction, `X-Request-ID` correlation, security headers (`X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`), PBKDF2-SHA256 passwords (`600k` iterations), hashed opaque bearer sessions, and Neon PgBouncer-compatible `SET LOCAL statement_timeout`.

---

## System Overview

```mermaid
flowchart LR
    U[Browser / User] --> FE["React 18 + Redux Toolkit<br/>TypeScript + Vite 6"]
    FE -- "HTTPS REST + Bearer + X-Request-ID" --> API["FastAPI Backend<br/>Auth / Security / Logging"]
    API --> SVC["Services & Repositories<br/>SQLAlchemy 2.0 + Alembic 0004"]
    SVC --> DB[("Neon PostgreSQL 16")]
    API --> LG["LangGraph Pipeline<br/>Extract / Validate / Risk / Finalize"]
    LG --> LLM["Groq API<br/>gpt-oss-20b / gpt-oss-120b"]
    LG --> RULES["Deterministic Safety &<br/>Review-Cue Rules"]
```

Full diagrams (AI workflow state machine and 9-table database ER diagram) are in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Tech Stack

| Layer | Stack |
| --- | --- |
| Frontend | React 18, TypeScript 5.5, Redux Toolkit 2, Axios, Vite 6 |
| Backend | FastAPI 0.142, Starlette 1.7, Pydantic v2, SQLAlchemy 2.0, Alembic 1.13, Python 3.12 |
| AI / Orchestration | LangGraph 1.2, `langchain-groq` (`openai/gpt-oss-20b` extraction, `openai/gpt-oss-120b` reasoning) |
| Database | PostgreSQL 16 (Neon serverless in prod; SQLite supported for local tests) |
| Document Parsing | `pypdf` 7.4, `python-docx` 1.1, Python stdlib `email` |
| Hosting & CI/CD | Render (static site + Python web service), GitHub Actions (6 checks) |

---

## Measured AI Evaluation Results (Phase 6)

Evaluated on a frozen, version-controlled **60-case synthetic held-out benchmark** (`backend/evals/dataset_v2_1.jsonl`, `v2.1.0`, `heldout_sha256: 31544dbadec1...`) comparing clean baseline commit `3dc427e` (`extraction-v1/risk-v1`) against Phase 6 candidate commit `4ed4cea` (`extraction-v2/risk-v2`), identical models (`openai/gpt-oss-20b` / `openai/gpt-oss-120b`, `temperature=0.1`), and `6.5s` pacing.

| Metric | Baseline (`v1`) | Candidate (`v2`, `4ed4cea`) | Change |
| --- | ---: | ---: | ---: |
| **Field-level extraction accuracy** | 567 / 600 (94.50%) | **588 / 600 (98.00%)** | +3.50 pp |
| **Hallucinated fields (null GT only)** | 8 / 144 (5.56%) | **0 / 144 (0.00%)** | -5.56 pp |
| Missing fields (non-null GT) | 7 / 456 (1.54%) | 11 / 456 (2.41%) | +0.87 pp |
| Exact extraction (freeform, `n=20`) | 4 / 20 (20.0%) | **11 / 20 (55.0%)** | +35.0 pp |
| **Severity accuracy / Macro F1 (final)** | 49 / 60 (81.67%) / 0.8233 | **50 / 60 (83.33%) / 0.8443** | +1.66 pp |
| **Priority accuracy / Macro F1 (final)** | 37 / 60 (61.67%) / 0.6161 | **51 / 60 (85.00%) / 0.8492** | +23.33 pp |
| **Critical safety recall** | **13 / 13 (100%)** | **13 / 13 (100%)** | 0 FN |
| **Manual-review P / R / F1** | 1.00 / 0.5333 / 0.6957 | **1.00 / 0.8000 / 0.8889** | +0.1932 F1 |
| Total tokens (60 cases) | 95,594 | 153,213 | +60.3% |
| Evaluation latency p50 | 13,097 ms | 13,060 ms | -0.3% |

**Qualifications:**
- `98%` is **field-level accuracy on this 60-case synthetic held-out set** (not document-level accuracy or real-world clinical accuracy). `0/144` hallucinations covers null-ground-truth comparisons on this synthetic dataset only, **not** universal hallucination prevention.
- A subsequent deterministic fix for explicitly supplied invalid ISO source dates (`38a84c7`) was verified **offline only** and is not reflected in the `4ed4cea` live benchmark numbers above.
- An earlier candidate run hit Groq's 100 RPD free-tier quota; those raw artifacts remain preserved alongside the clean retry (`v2_1_candidate_phase6_retry.{json,md}`). Full methodology, confusion matrices, McNemar tests, and Wilson 95% CIs are in [`docs/AI_QUALITY_PHASE6.md`](docs/AI_QUALITY_PHASE6.md).

---

## Verification & CI Status

GitHub Actions (run [`52926543961`](https://github.com/Sodhani0007/Complaint-Management-System/actions/runs/52926543961) on `main` @ `15256c8`) passes all **6 checks**:

- **Python Lint:** `ruff check app evals` — passing
- **Backend Tests (PostgreSQL 16):** `149 passed, 0 failed, 0 skipped` (includes Alembic `0002 → 0003 → 0004` migrations & real concurrent transactions)
- **Backend Tests (SQLite):** `147 passed, 0 failed, 2 intentional PG-only skips` — **`94%` statement coverage** measured locally (`1,989` stmts, `125` missed)
- **Dependency Audits:** `npm audit --omit=dev --audit-level=high` (`0` vulnerabilities); `pip-audit` passing with 4 documented unfixed upstream `orjson==3.13.0` advisories ignored (`PYSEC-2026-4403..4406`)
- **Frontend Build & Type Check:** `tsc -b` & Vite `6.4.6` production build clean
- **Browser Smoke Test:** Playwright Chromium (`2 passed`)

---

## Local Quickstart

```bash
# Backend (Python 3.12+)
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env       # Set DATABASE_URL (PostgreSQL or sqlite:///./dev.db) and optional GROQ_API_KEY
python -m app.start        # Runs Alembic upgrade head, idempotent seed, then Uvicorn on :8000

# Frontend (Node 22+)
cd ../frontend
npm ci
npm run dev                # http://localhost:5173
```

Run tests without external API keys:

```bash
cd backend && ruff check app evals && pytest tests/ -q
cd frontend && npx tsc -b && npm run build
```

Without `GROQ_API_KEY`, the **Load synthetic sample** and manual complaint intake flows work end-to-end. For an isolated local admin account to exercise complaint lifecycle transitions, set `DEMO_MODE=false`, `ADMIN_EMAIL`, and a 16+ char `ADMIN_PASSWORD` in `backend/.env`.

---

## Demo Constraints & Known Limitations

- **Public Demo Isolation:** The live demo runs with `DEMO_MODE=true` against a dedicated synthetic-only Neon database with no admin account. `is_demo_environment_isolated()` blocks demo tokens in production if any non-demo user exists or `ADMIN_EMAIL` is set.
- **Shared Quotas & Read-Only Lifecycle:** Daily demo limits (`30` AI calls, `100` complaint saves) are global across visitors to protect free-tier resources, and `demo` sessions cannot execute lifecycle status transitions (`403 Forbidden`).
- **In-Memory Sessions:** Auth tokens live only in React memory to avoid `localStorage` XSS exposure and cross-origin cookie issues; refreshing the page signs you out.
- **Not Production-Ready for Regulated Pharma Use:** No multi-tenant `organization_id` isolation, no password reset/MFA, no malware scanning or durable object storage for uploaded files (the `complaint_documents` table exists in schema but is currently unused), in-process-only LLM concurrency limits, `difflib`-based duplicate heuristic (top 20 same-product records), and no independent QA/regulatory validation.

---

## License

Portfolio/demonstration repository. See repository settings for licensing details.
