# Architecture — AI Complaint Management System

Current implemented architecture at `main` @ `15256c8` (Alembic revision `0004`).

> **Note:** The original pre-hardening design document is preserved for historical traceability in [`docs/ARCHITECTURE_INITIAL_DESIGN.md`](ARCHITECTURE_INITIAL_DESIGN.md). See also [`docs/decisions/0001-free-demo.md`](decisions/0001-free-demo.md) and [`docs/OPERATIONS_RUNBOOK.md`](OPERATIONS_RUNBOOK.md).

---

## 1. System Architecture

```mermaid
flowchart TB
    User["Browser User (Desktop / Mobile)"]

    subgraph RenderStatic["Render Static Site (complaints-demo)"]
        SPA["React 18 + TypeScript + Vite 6<br/>Redux Toolkit + Axios<br/>In-Memory Session Token + 30s List Cache"]
    end

    subgraph RenderAPI["Render Web Service (complaints-api · Python 3.12)"]
        MW["Middleware Pipeline<br/>BodyLimit (11 MB) -> CORS -> X-Request-ID<br/>Security Headers + Cache-Control: no-store"]
        Routers["FastAPI /api/v1 Routers<br/>auth.py + complaints.py<br/>/health & /ready"]
        Auth["Security & Quotas<br/>PBKDF2-SHA256 (600k) · SHA-256 Sessions<br/>is_demo_environment_isolated() · UsageBuckets"]
        Svc["Service Layer<br/>ExtractionService · ComplaintService<br/>document_service (pypdf / python-docx / email)"]
        Repo["ComplaintRepository<br/>SQLAlchemy 2.0 Eager Loads (joinedload/selectinload)<br/>FOR UPDATE · Atomic Conditional UPDATEs"]
        Graph["LangGraph Pipeline (compiled singleton)<br/>WorkflowBudget (6 calls / 45s) · Semaphore (4)<br/>Single Retry Loop (ChatGroq max_retries=0)"]
        Safety["Deterministic Safety & Cue Rules<br/>contains_safety_keyword() + negation grammar<br/>Ambiguity / Prompt Injection / Invalid ISO Date"]
        Logs["Structured JSON Logger<br/>Secret & URL Redaction + Control-Char Strip"]
    end

    subgraph DataLayer["Neon PostgreSQL 16 (PgBouncer Transaction Pooler)"]
        DB[("9-Table Normalized Schema<br/>Alembic 0004 · SET LOCAL statement_timeout")]
    end

    subgraph ExternalAI["External LLM Provider"]
        Groq["Groq API<br/>openai/gpt-oss-20b (extraction)<br/>openai/gpt-oss-120b (reasoning)"]
    end

    User --> SPA
    SPA -- "HTTPS REST · Bearer · Idempotency-Key · X-Request-ID" --> MW
    MW --> Routers
    Routers --> Auth
    Routers --> Svc
    Auth --> DB
    Svc --> Repo
    Svc --> Graph
    Svc --> Safety
    Graph --> Safety
    Graph -- "HTTPS (split connect/read timeouts, Retry-After)" --> Groq
    Repo --> DB
    MW -.-> Logs
    Svc -.-> Logs
    Graph -.-> Logs
```

### Auth & Authorization Boundaries

| Role | Access |
| --- | --- |
| **`demo`** *(public synthetic sandbox only)* | Enter demo without password when `DEMO_MODE=true` **and** `is_demo_environment_isolated()` confirms zero non-demo users and empty `ADMIN_EMAIL` in production. Can extract/save complaints up to global daily quotas (`30` AI calls, `100` saves). **Read-only (`403`)** on lifecycle status transitions. |
| **`admin`** *(isolated private/local deployments)* | Password sign-in (`PBKDF2-SHA256`, `600k` iterations, min 16 chars). Full intake, read, and lifecycle transition access (`POST /api/v1/complaints/{id}/transitions`). |
| **`viewer`** | Read-only access to saved complaints and dashboard summary (`403` on writes, AI, and transitions). |

Sessions are opaque 32-byte URL-safe tokens stored **only** as SHA-256 hashes in `auth_sessions` on the server and **only** in JS memory on the client (no `localStorage`, no third-party cookies across Render origins).

---

## 2. AI Extraction, Safety & Provenance Workflow

```mermaid
flowchart TD
    Start["POST /api/v1/complaints/extract<br/>(file upload or raw text)"] --> Parse["Bounded Read (<=10 MB)<br/>document_service.parse_document()<br/>PDF pages<=50 · Encrypted rejected<br/>DOCX entries<=500 · ratio<=100:1 · text<=20k"]
    Parse --> Budget["Open workflow_budget()<br/>max_calls=6 · deadline=45s"]
    Budget --> Extract["Node: extract_fields<br/>openai/gpt-oss-20b (temp/retry prompt)<br/>validate_extracted_payload()"]
    Extract --> Validate["Node: validate_extraction<br/>Required fields · confidence >= 0.50<br/>Schema sanitization warnings"]

    Validate -- "missing / low_conf / warning<br/>AND retry_count <= 2<br/>AND NOT extraction_llm_failure" --> Extract
    Validate -- "valid OR retries exhausted<br/>OR LLM failure" --> Risk["Node: classify_risk<br/>openai/gpt-oss-120b · RiskAssessmentOutput<br/>(fallback Major/Medium on error)"]

    Risk --> Safety1["Deterministic Safety Check #1<br/>contains_safety_keyword(description OR raw_input)<br/>Full-sentence negation grammar"]
    Safety1 -- "hit" --> ForceCrit["Force Critical / High"]
    Safety1 -- "no hit" --> Finalize
    ForceCrit --> Finalize["Node: finalize<br/>Combine missing, low_conf, warnings,<br/>risk fallback, prompt_injection_detected,<br/>ambiguous_safety_evidence, vague_description,<br/>detect_invalid_iso_source_dates() (38a84c7)"]

    Finalize --> Draft["Persist Server-Owned Draft<br/>ai_extractions (provenance_source='server_extraction')<br/>actor_user_id + session_token_hash + source_sha256<br/>source_text + expires_at (120 min)"]
    Draft --> Human["Human Review in ComplaintForm<br/>Edit fields · View manual-review banner"]
    Human --> Save["POST /api/v1/complaints<br/>(+ optional Idempotency-Key)"]

    Save --> Check["Verify idempotency · draft ownership<br/>session_token_hash · TTL · not consumed"]
    Check --> ProdBatch["Get/Create Product & Batch (nested savepoints)<br/>PostgreSQL SELECT ... FOR UPDATE on Batch"]
    ProdBatch --> Safety2["Deterministic Safety Check #2 (Persistence Boundary)<br/>draft.source_text AND payload.description"]
    Safety2 --> Atomic["Single DB Transaction:<br/>1. Insert Complaint (escalate repeat-batch priority)<br/>2. Conditional UPDATE ai_extractions<br/>WHERE id=:id AND complaint_id IS NULL AND consumed_at IS NULL"]
    Atomic -- "rowcount == 1" --> Done["201 Created (or 200 Idempotency-Replayed)"]
    Atomic -- "rowcount != 1" --> Rollback["Rollback + 409 Conflict"]
```

### Failure Handling Highlights
- **Single retry loop:** `ChatGroq` runs with `max_retries=0`. `llm_client.py` retries only transient network, timeout, HTTP `429`, and `5xx` responses, honoring `Retry-After` unless it exceeds the remaining workflow deadline.
- **No swallowed eval caps:** `LLMBudgetExceededError` inherits directly from `Exception` (not `LLMError`) so node fallbacks cannot swallow evaluation budget exhaustion.
- **Manual fallback always works:** If Groq is unconfigured or unavailable, the UI provides **Load synthetic sample** and full manual entry, and persistence-boundary safety checks still run.

---

## 3. Database Entity-Relationship Diagram (Alembic `0004`)

Reflects the exact SQLAlchemy models in [`backend/app/models/`](../backend/app/models/).

```mermaid
erDiagram
    users ||--o{ auth_sessions : "has"
    users ||--o{ ai_extractions : "creates (SET NULL)"
    users ||--o{ complaint_status_events : "performs (SET NULL)"
    products ||--o{ batches : "has"
    products ||--o{ complaints : "referenced by"
    batches ||--o{ complaints : "contains"
    complaints ||--o{ ai_extractions : "provenance for"
    complaints ||--o{ complaint_status_events : "audit trail"
    complaints ||--o{ complaint_documents : "reserved (unused)"

    users {
        int id PK
        varchar_255 email UK
        varchar_255 password_hash "nullable PBKDF2-SHA256"
        varchar_20 role "admin | demo | viewer"
        bool active
    }

    auth_sessions {
        varchar_64 token_hash PK "SHA-256 of opaque token"
        int user_id FK
        datetime expires_at "indexed"
    }

    usage_buckets {
        varchar_100 key PK "scope:iso_window"
        int count
        datetime expires_at "indexed"
    }

    products {
        int id PK
        varchar_255 name
        varchar_100 strength_grade "nullable"
        varchar_255 normalized_name "UQ w/ normalized_strength"
        varchar_100 normalized_strength "UQ w/ normalized_name"
        datetime created_at
    }

    batches {
        int id PK
        int product_id FK "UQ w/ lot_number"
        varchar_100 lot_number "indexed, UQ w/ product_id"
        date manufacture_date "nullable"
        date expiry_date "nullable"
        datetime created_at
    }

    complaints {
        int id PK
        int batch_id FK "indexed"
        int product_id FK "indexed w/ created_at"
        varchar_100 complaint_source "nullable"
        varchar_255 customer_name "nullable"
        varchar_100 complaint_type "nullable"
        date complaint_date "nullable"
        text description "nullable"
        numeric_10_2 quantity_affected "nullable"
        varchar severity "Critical|Major|Minor (indexed)"
        varchar priority "High|Medium|Low (indexed)"
        numeric_4_3 ai_confidence "nullable"
        varchar status "Pending Triage|Under Investigation|Resolved|Closed (indexed)"
        int version "optimistic concurrency, default 1"
        text investigation_notes "nullable"
        text resolution_summary "nullable"
        datetime resolved_at "nullable"
        datetime closed_at "nullable"
        text raw_source_text "nullable"
        varchar_64 idempotency_scope "UQ w/ idempotency_key"
        varchar_128 idempotency_key "UQ w/ idempotency_scope"
        varchar_64 request_fingerprint "SHA-256 canonical payload"
        datetime created_at "indexed"
        datetime updated_at
    }

    ai_extractions {
        int id PK
        varchar_36 extraction_id UK "UUID, indexed"
        int complaint_id FK "nullable until consumed"
        varchar_32 provenance_source "server_extraction | legacy_client_snapshot"
        int actor_user_id FK "nullable, indexed"
        varchar_64 session_token_hash "nullable, indexed"
        json extracted_json
        varchar_100 model_used
        varchar_100 reasoning_model_used "nullable"
        varchar_40 prompt_version "nullable"
        numeric_4_3 confidence_score "nullable"
        varchar_64 source_sha256 "nullable"
        text source_text "nullable"
        bool requires_manual_review
        json review_reasons "nullable"
        datetime created_at
        datetime expires_at "nullable, indexed"
        datetime consumed_at "nullable"
    }

    complaint_status_events {
        int id PK
        int complaint_id FK "indexed"
        varchar_50 previous_status
        varchar_50 new_status
        int actor_user_id FK "nullable"
        varchar_255 actor_email "nullable"
        varchar_20 actor_role "nullable"
        text note "nullable"
        datetime created_at "indexed"
    }

    complaint_documents {
        int id PK
        int complaint_id FK
        varchar_255 file_name
        varchar_500 file_path
        varchar_50 file_type
        datetime uploaded_at
    }
```

### Schema & Transaction Notes
- **`complaint_documents`:** Created in baseline migration `0001` and registered in SQLAlchemy, but currently **unused** (uploads are parsed in memory and discarded after text extraction).
- **Neon PgBouncer compatibility:** Application sessions run `SET LOCAL statement_timeout = 15000` via a `SessionLocal` `after_begin` listener rather than libpq startup `options` (which Neon's transaction pooler rejects).
- **Migration history:** `0001` baseline → `0002` auth/sessions/usage → `0003` AI provenance, normalized product identity, idempotency, indexes → `0004` complaint lifecycle columns & `complaint_status_events`.

---

## 4. API Surface (`/api/v1`)

| Method | Path | Auth / Role | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | Liveness probe (no DB/AI touch) |
| `GET` | `/ready` | Public | Readiness probe (DB connectivity + Alembic revision `0004`) |
| `GET` | `/api/v1/auth/config` | Public | Returns `{demo_enabled, live_ai_enabled}` |
| `POST` | `/api/v1/auth/demo` | Public (demo mode) | Issues shared `demo` opaque bearer session |
| `POST` | `/api/v1/auth/login` | Public | Password sign-in for `admin`/`viewer` |
| `GET` | `/api/v1/auth/me` | Authenticated | Current user info |
| `POST` | `/api/v1/auth/logout` | Authenticated | Revokes session hash in DB (`204`) |
| `POST` | `/api/v1/complaints/extract` | `admin`/`demo` + AI quota | Parses file/text, runs LangGraph, stores `AIExtraction` draft |
| `POST` | `/api/v1/complaints` | `admin`/`demo` + write quota | Saves complaint atomically with safety floor, escalation, idempotency, draft consumption |
| `GET` | `/api/v1/complaints` | Authenticated | Search, filter, sort, paginate (`X-Total-Count`) |
| `GET` | `/api/v1/complaints/summary` | Authenticated | SQL-aggregated KPI metrics |
| `GET` | `/api/v1/complaints/{id}` | Authenticated | Complaint detail + provenance + status history |
| `POST` | `/api/v1/complaints/{id}/transitions` | **`admin` only** | Validated lifecycle transition with optimistic `version` & audit event |
| `POST` | `/api/v1/complaints/{id}/completeness-check` | `admin`/`demo` + AI quota | Checks missing fields on saved complaint |
| `POST` | `/api/v1/complaints/{id}/summary` | `admin`/`demo` + AI quota | Generates concise summary of saved complaint |
| `POST` | `/api/v1/complaints/{id}/duplicate-check` | Authenticated | `difflib.SequenceMatcher` check over latest 20 same-product complaints |
| `POST` | `/api/v1/complaints/{id}/risk-assessment` | `admin`/`demo` + AI quota | Re-runs `classify_risk` against current saved complaint + original source text |

---

## 5. Frontend Structure

- [`frontend/src/App.tsx`](../frontend/src/App.tsx): Session gate, demo landing, top nav (`New complaint` / `Saved complaints` / `Sign out`), expiry timer.
- [`frontend/src/pages/ComplaintIntakePage.tsx`](../frontend/src/pages/ComplaintIntakePage.tsx): Document dropzone, synthetic sample loader, LangGraph extraction status, manual-review alerts, editable confirmation form.
- [`frontend/src/pages/ComplaintInbox.tsx`](../frontend/src/pages/ComplaintInbox.tsx): Server-side KPI summary cards, search/filter/sort/pagination controls, skeleton loading, `AbortController`, session-scoped `30s` cache.
- [`frontend/src/components/ComplaintInbox/ComplaintDetailModal.tsx`](../frontend/src/components/ComplaintInbox/ComplaintDetailModal.tsx): Immediate-open accessible modal (darkened backdrop, focus trap, `Escape` close, focus restoration, body scroll lock, internal scroll, dirty-draft preservation during background refresh, provenance badge, immutable status timeline, read-only demo banner).
- [`frontend/src/api/client.ts`](../frontend/src/api/client.ts): Axios instance attaching in-memory Bearer token, handling `401` session expiry, cache invalidation helpers.
