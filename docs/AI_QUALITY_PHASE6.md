# Phase 6: AI Quality Optimization & Controlled Comparative Evaluation

Status: **Live comparative evaluation complete on frozen `dataset_v2_1.jsonl` (`v2.1.0`).**
Baseline commit: `3dc427e` (`extraction-v1/risk-v1`).
Evaluated candidate branch: `feat/ai-quality-optimization` (`extraction-v2/risk-v2`, pre-fix commit).

> **Important Scope & Disclaimers:**
> - The severity/priority triage rubric and `dataset_v2_1.jsonl` annotations are **project-specific synthetic evaluation policies**, NOT independently validated pharmaceutical regulatory, pharmacovigilance, or clinical guidance.
> - Zero hallucinated fields (`0/144` null-ground-truth comparisons) reflects performance on this small synthetic dataset only — **not** universal hallucination prevention.
> - Do not extrapolate local evaluation latencies to production Render/Neon response times.
> - Historical Phase 4 artifacts (`dataset_v1.jsonl` and `backend/evals/reports/*v1*`), `dataset_v2.jsonl`, and all `v2_1_*` raw reports (including the initial quota-compromised candidate run) are preserved untouched.

---

### 1. Verified Weaknesses Targeted (from Phase 4 Held-Out Analysis)

| Area | Phase 4 Pattern (`v1`, `n=30`) | Location | Phase 6 Change |
| --- | --- | --- | --- |
| Priority inflation | `7/11` priority errors were `Major/Medium -> High` | `risk_prompt.py` | Explicit separation of **Severity** vs. **Priority**; `High` reserved for `Critical` safety, repeat-batch `Major`, or explicit urgent escalation cues; first-occurrence `Major` defaults to `Medium`. |
| `complaint_type` over-generation | `4/5` hallucinations populated `complaint_type` when unlabeled | `extraction_prompt.py` | Populate `complaint_type` ONLY when explicitly labeled (`Type:`, `Category:`, `Classification:`), else `null`. |
| `complaint_source` confusion | Sender email / trailing period (`"Phone."`) leaked into `complaint_source` | `extraction_prompt.py`, `schemas/extraction.py` | Channel-only rule + safe trailing-punctuation stripping. |
| Batch hyphen spacing | OCR spaces (`"ESO - 2026 - 88"`) caused exact-match miss | `extraction_prompt.py`, `schemas/extraction.py` | Prompt rule + canonical whitespace collapse around hyphens in `batch_lot_number`. |
| Confidence-only manual review | Vague complaint (`hold-027`) missed review when model stayed confident | `validate.py`, `finalize.py` | Narrow deterministic cues: `prompt_injection_detected`, `ambiguous_safety_evidence`, and `vague_description` (when no concrete defect term appears). |
| Adversarial resilience | Prompt-injection relied solely on keyword safety floor | `extraction_prompt.py`, `risk_prompt.py`, `validate.py` | Explicit untrusted-data framing in both prompts + deterministic `prompt_injection_detected` review flag. |

Evaluation matching rules in `evals/metrics.py` were **not** loosened — `manual_review.f1` was added alongside `precision` and `recall`, and `compare_runs.py` computes F1 consistently from `tp`/`fp`/`fn` for both pipelines.

---

### 2. Frozen Evaluation Datasets

- **`dataset_v2.jsonl` (`v2.0.0`, preserved):** `20 dev` + `60 heldout`; `full_sha256: 60e97519...`, `heldout_sha256: cd99ba1a...`.
- **`dataset_v2_1.jsonl` (`v2.1.0`, frozen evaluation benchmark):** `20 dev` + **`60 heldout`** (`0` product/batch/customer overlap with `v1`), with 20 held-out cases diversified into natural emails, conversational phone transcripts, unstructured prose, irregular OCR logs, reordered fields, implicit/missing channels (`4` `complaint_source=null`), varied category labels (`Type: 33`, `Category: 8`, `Classification: 4`, `CLASSIFICATION: 1`, `Issue: 6`, `none: 8`; `13` `complaint_type=null`), novel hedged safety (`"contamination cannot be excluded"`), HTML-comment prompt injection, and blank scan error.
  - `dataset_sha256`: `0302336ddd29acc095ab18c229da4971837b312490f966a4d1ade620b3417efd`
  - `heldout_sha256`: `31544dbadec1a302da7b3dda59a8e3d7f16bc2e8f0802b96e8898a193d820b97`
- **Held-out (`n=60`) distributions:** Severity `Minor=15`, `Major=32`, `Critical=13`; Priority `Low=13`, `Medium=28`, `High=19`; `Minor/Low=13`, `Minor/Medium=2` (repeat), `Major/Medium=26`, `Major/High=6` (repeat), `Critical/High=13`; Safety escalation `True=13`, `False=47`; Manual review `True=15`, `False=45`; Repeat batch `True=9`, `False=51`.
- **Retained borderline ambiguities:** `v2-hold-021` (missing expiry labeled `Major/Medium`), `v2-hold-022` (cracked outer overwrap on infusion bags with intact inner bags, `Major/Medium`, `complaint_type: null`), `v2-hold-054`/`055` (vague descriptions conservatively labeled `Major/Medium`).

---

### 3. Shared Evaluation Configuration

- **Models:** `openai/gpt-oss-20b` (extraction) / `openai/gpt-oss-120b` (reasoning), `temperature=0.1`
- **Pacing & Caps:** `--min-interval-seconds 6.5`, `--max-calls 180`, `LLM_WORKFLOW_MAX_CALLS=6`, `LLM_WORKFLOW_DEADLINE_SECONDS=45.0`
- **Baseline isolation:** Clean detached worktree at `3dc427e` (`extraction-v1/risk-v1`), zero modifications to baseline pipeline or prompts. *(Note: baseline `3dc427e` hardcoded `v1.0.0` in its metadata header string; its `dataset_sha256` and `heldout_sha256` confirm it evaluated `dataset_v2_1.jsonl`.)*

---

### 4. Initial Quota-Compromised Candidate Run (Disclosure)

The initial Candidate run (`v2_1_candidate_phase6.{json,md}`, `2026-12-30T05:59:09Z`) exhausted Groq's rolling **100 RPD** free-tier quota (`429 rate_limit_exceeded`, `retry_after=864.00s` = `86,400s / 100`):
- `openai/gpt-oss-20b` throttled after 18 cases (`5` smoke + `77` baseline + `18` candidate = `100`).
- `openai/gpt-oss-120b` throttled after 35 cases (`5` smoke + `60` baseline + `35` candidate = `100`).
- Phase 5's `rate_limit_deadline_exceeded` guard failed fast with **`0` runaway retries**, rescued **all `13/13` Critical safety complaints** via fallback escalation, and flagged degraded cases for manual review (`15/15` recall).
- Those original artifacts (`v2_1_candidate_phase6.{json,md}`, `v2_1_comparison.{json,md}`) remain preserved untouched. After the 24-hour quota window reset (`>25h`), the unchanged Candidate was rerun once (`v2_1_candidate_phase6_retry.{json,md}`, `2026-12-31T07:32:45Z`) with **zero prompt, label, pipeline, or config changes**.

---

### 5. Final Clean Comparative Results (`v2_1_baseline_3dc427e` vs. `v2_1_candidate_phase6_retry`)

Artifacts: `backend/evals/reports/v2_1_baseline_3dc427e.{json,md}`, `v2_1_candidate_phase6_retry.{json,md}`, `v2_1_comparison_retry.{json,md}`.

| Metric | Baseline (`3dc427e`) | Candidate (pre-fix retry) | Delta |
| --- | --- | --- | --- |
| Aggregate Extraction Accuracy | `567/600` (`94.50%`) | **`588/600` (`98.00%`)** | **`+3.50 pp`** |
| Missing Field Rate | **`7/456` (`1.54%`)** | `11/456` (`2.41%`) | `+0.87 pp` |
| Hallucinated Field Rate | `8/144` (`5.56%`) | **`0/144` (`0.00%`)** | **`-5.56 pp`** |
| Severity Accuracy (Final) | `49/60` (`81.67%`, Macro F1 `0.8233`) | **`50/60` (`83.33%`, Macro F1 `0.8443`)** | `+1.67 pp` (`+0.0210` F1) |
| Severity 95% Wilson CI | `(0.7008, 0.8944)` | `(0.7197, 0.9069)` | — |
| Priority Accuracy (Final) | `37/60` (`61.67%`, Macro F1 `0.6161`) | **`51/60` (`85.00%`, Macro F1 `0.8492`)** | **`+23.33 pp`** (`+0.2331` F1) |
| Priority 95% Wilson CI | `(0.4902, 0.7291)` | `(0.7389, 0.9190)` | — |
| Critical Safety Recall | **`13/13` (`100%`, `0` FN)** | **`13/13` (`100%`, `0` FN)** | `0.00 pp` |
| Safety Overrides / Fallback Esc. | `0` / `0` | `0` / `0` | `0` / `0` |
| Manual Review (`P / R / F1`) | `1.00 / 0.5333 / 0.6957` | **`1.00 / 0.8000 / 0.8889`** | `R +26.67 pp`, `F1 +19.32 pp` |
| Invalid Output Rate | `1/137` (`0.73%`) | **`0/133` (`0.00%`)** | `-0.73 pp` |
| Retry Rate / Failure Rate | `1/137` (`0.73%`) / `0.00%` | `1/133` (`0.75%`) / `0.00%` | `+0.02 pp` / `0.00 pp` |
| Provider Calls (cap `180`) | `137 / 180` | `133 / 180` | `-4` calls |
| Eval Latency (`p50 / p95 / max ms`) | `13,097 / 25,922 / 26,523` | `13,060 / 25,803 / 26,377` | `~flat` |
| Total Tokens (`60/60` cases) | `95,594` (`52,289` in / `43,305` out) | `153,213` (`103,025` in / `50,188` out) | **`+57,619` (`+60.3%`)** |
| Wall Time | `14m48s` | `14m23s` | `-25s` |

*Single transient event in Candidate retry:* 1 `APIConnectionError` on `openai/gpt-oss-120b` succeeded on retry (`0` 429s, `0` fallbacks).

#### Per-Field Extraction (`n=60`)

| Field | Baseline (miss / hal) | Candidate (miss / hal) |
| --- | --- | --- |
| `complaint_source` | `42/60` (`0` / `3`) | **`59/60`** (`1` / `0`) |
| `customer_name` | `54/60` (`6` / `0`) | `53/60` (`7` / `0`) |
| `product_name` | `59/60` (`0` / `0`) | `59/60` (`0` / `0`) |
| `product_strength_grade` | `59/60` (`1` / `0`) | **`60/60`** (`0` / `0`) |
| `batch_lot_number` | `58/60` (`0` / `0`) | **`60/60`** (`0` / `0`) |
| `manufacturing_date` | `60/60` (`0` / `0`) | `60/60` (`0` / `0`) |
| `expiry_date` | `60/60` (`0` / `0`) | `60/60` (`0` / `0`) |
| `quantity_affected` | `60/60` (`0` / `0`) | `58/60` (`2` / `0`) |
| `complaint_type` | `55/60` (`0` / `5`) | **`60/60`** (`0` / `0`) |
| `complaint_date` | `60/60` (`0` / `0`) | `59/60` (`1` / `0`) |

#### Final Pipeline Confusion Matrices (`n=60`)

- **Severity (Baseline):** `Critical -> {13, 0, 0}`, `Major -> {4, 21, 7}`, `Minor -> {0, 0, 15}`
- **Severity (Candidate):** `Critical -> {13, 0, 0}`, `Major -> {2, 22, 8}`, `Minor -> {0, 0, 15}`
- **Priority (Baseline):** `High -> {18, 1, 0}`, `Medium -> {17, 6, 5}`, `Low -> {0, 0, 13}`
- **Priority (Candidate):** `High -> {19, 0, 0}`, `Medium -> {1, 19, 8}`, `Low -> {0, 0, 13}`

#### Paired Case-Level Changes & Exploratory Exact McNemar Tests

| Dimension | Both OK | Both Wrong | Improved | Regressed | Improved IDs | Regressed IDs | Exploratory `p` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `exact_extraction` | `35` | `8` | `15` | `2` | `003, 009, 010, 012, 022, 027, 035, 046, 047, 048, 049, 056, 057, 058, 059` | `045, 052` | `0.00235` |
| `severity_final` | `47` | `8` | `3` | `2` | `032, 035, 054` | `016, 022` | `1.00000` |
| `priority_final` | `35` | `7` | `16` | `2` | `015, 017, 018, 019, 020, 021, 023, 025, 026, 027, 028, 030, 035, 047, 052, 054` | `016, 055` | `0.00131` |
| `manual_review` | `52` | `2` | `5` | `1` | `046, 054, 057, 058, 059` | `050` | `0.21875` |

*Exact two-sided McNemar p-values are exploratory only on a single-author synthetic dataset (`n=60`).*

#### Format-Stratified Breakdown

| Group | n | Exact Extraction (B -> C) | Severity (B -> C) | Priority (B -> C) | Manual Review (B -> C) |
| --- | --- | --- | --- | --- | --- |
| `diversified_freeform` | `20` | `4/20 (20.0%) -> 11/20 (55.0%)` (`+35.0 pp`) | `17/20 (85.0%) -> 18/20 (90.0%)` (`+5.0 pp`) | `11/20 (55.0%) -> 18/20 (90.0%)` (`+35.0 pp`) | `18/20 (90.0%) -> 19/20 (95.0%)` (`+5.0 pp`) |
| `structured_template` | `40` | `33/40 (82.5%) -> 39/40 (97.5%)` (`+15.0 pp`) | `32/40 (80.0%) -> 32/40 (80.0%)` (`0.0 pp`) | `26/40 (65.0%) -> 33/40 (82.5%)` (`+17.5 pp`) | `35/40 (87.5%) -> 38/40 (95.0%)` (`+7.5 pp`) |

---

### 6. Remaining Weaknesses & Limitations

- **+60.3% token cost (`95,594 -> 153,213`):** Input tokens nearly doubled (`52,289 -> 103,025`) due to longer v2 system prompts. Important on Groq free-tier token quotas.
- **Invalid-date review interaction (fixed separately after evaluation — see Section 7):** `v2-hold-050` and `v2-hold-051` returned `null` for impossible ISO dates (`2027-13-40`, `2026-02-29`), bypassing `validate_extracted_payload`'s `invalid_date:*` warning.
- **Minor missing-field increase (`7 -> 11`):** `customer_name` missed on 7 prose emails without explicit `Customer:` labels; `quantity_affected` missed spelled-out words (`"Four"`, `"Fourteen"`) on `014`/`015`; `complaint_date` missed `052`.
- **`Major -> Minor` severity under-classification (`8` vs. `7`):** `016`, `022` (flagged ambiguity), `024`, `029`, `051`, `053`, `055`, `060`. Zero `Critical` false negatives (`13/13` recall).
- **Synthetic dataset bias & no domain sign-off:** Single-author synthetic benchmark (`n=60` held-out), structural similarity remains among the 40 structured template cases, and `Issue:`/`Type:` prefix structure still exists across non-diversified items. No independent pharmaceutical QA/pharmacovigilance validation was performed.
- **Prompt-injection scope:** Tests verify structured triage/extraction resilience, not general LLM jailbreak immunity.

---

### 7. Separate Post-Evaluation Validation Correction (After Commit `4ed4cea`)

> **Attribution:** All live metrics in Section 5 were measured against **pre-fix commit `4ed4cea`** (`v2_1_candidate_phase6_retry.{json,md}`). No new live evaluation was executed after the validation correction below.

- **Confirmed issue:** Because `extraction-v2` instructs the model to emit `null` for impossible calendar dates, the downstream `validate_extracted_payload` validator never saw the bad string and emitted no `invalid_date:*` warning (observed on `v2-hold-050` and `v2-hold-051`).
- **Narrow deterministic fix (separate commit):**
  - Added `detect_invalid_iso_source_dates()` in `backend/app/ai/nodes/validate.py` checking standalone ISO `YYYY-MM-DD` tokens (years `1900..2200`, excluding hyphenated lot identifiers like `LOT-2026-13-40` and ambiguous slash formats like `03/04/2026`).
  - Updated `backend/app/ai/nodes/finalize.py` to append an explicit invalid-date review reason when such a token exists and `extraction_warnings` does not already contain `invalid_date:*`.
- **Verification:** Verified offline via independent synthetic regression fixtures in `backend/tests/test_phase6_invalid_date_review.py` (no changes to prompts, schemas, safety rules, provenance, APIs, or frozen datasets).
