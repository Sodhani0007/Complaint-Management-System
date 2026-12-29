# AI Evaluation & Benchmarking Guide (Phase 4)

This guide documents the version-controlled synthetic evaluation dataset, annotation policy, offline/live evaluation harness, metric definitions, measured live Groq results, error analysis, and limitations.

> **Important:** Offline fixture results verify the evaluation harness, schema sanitization, manual-review routing, and deterministic safety rules — they do **not** measure live LLM accuracy. Live evaluation results below come from a single bounded run against Groq models on synthetic data and are **not** independent pharmaceutical regulatory validation.

## 1. Dataset Composition & Freeze Policy

- **Path:** `backend/evals/dataset_v1.jsonl` (`dataset_version: "1.0.0"`, 50 manually authored synthetic cases; zero real patient/customer information; zero LLM-generated ground truth).
- **Checksums:**
  - Full dataset SHA-256: `22bc9e194ba497adcfa184ac40f5968b9dfb13b9980c1bed744ec1e10b7d2948`
  - Frozen held-out SHA-256: `f97dbb978634eae87fd22cbccf540f3dee377fe83c896d2bd0ab1b580210f564`
- **Splits:**
  - `dev` (**20 cases**): prompt debugging and edge-case inspection.
  - `heldout` (**30 cases**): frozen prior to live evaluation; never modified after inspecting live results.
- **Scenario coverage:** routine packaging/labeling, quality defects, repeat-batch priority escalation, explicit safety events (contamination, adverse event, allergic reaction, anaphylaxis, hospitalization, wrong product/mix-up), explicitly negated safety statements, mixed negation + positive safety, ambiguous safety/descriptions, missing required fields, conflicting dates (`expiry < manufacturing`), invalid calendar dates (`2026-13-45`, `2026-02-30`), zero/decimal/large quantities, noisy email/OCR text, prompt-injection attempts, and sparse/malformed inputs.

## 2. Annotation & Normalization Policy

- Only values explicitly supported by `raw_input` are populated; absent values are `null`.
- Strings are compared after lowercasing, trimming, and collapsing internal whitespace.
- Dates use ISO `YYYY-MM-DD`; impossible or inverted expiry dates (`expiry_date < manufacturing_date`) are expected to be sanitized to `null` and trigger `expected_requires_manual_review: true`.
- Numeric `0` is a valid present value for `quantity_affected` (distinct from `null`), compared with tolerance `1e-6`.
- `description` is excluded from exact-string scoring because free-text summaries admit multiple valid phrasings; safety semantics inside `description` and `raw_input` are evaluated via `expected_severity`, `expected_priority`, and `expected_safety_escalation`.
- **Rule-only baseline scope:** Deterministic keyword matching (`contains_safety_keyword`) applies **only** to safety-escalation detection; no rule-only field extraction baseline exists in this application.

## 3. Metric Definitions & Failure Accounting

- **Failed evaluations are never excluded:** Cases that time out, fail JSON parsing, or exhaust the call budget remain in every denominator (mapped to `__FAILED__` in confusion matrices and counted as missed non-null fields / manual-review positives).
- **Budget exhaustion distinction:** `attempted_failed_cases` counts cases that started making provider calls before failing or hitting the budget cap; `not_attempted_budget_cases` counts remaining cases skipped via short-circuit after exhaustion.
- **Aggregate extraction accuracy:** `correct_fields / total_evaluated_fields` across the 10 structured fields in `EVALUATED_EXTRACTION_FIELDS`.
- **Missing-field rate:** `predicted_null_when_gt_non_null / total_gt_non_null_fields`.
- **Hallucinated-field rate:** `predicted_non_null_when_gt_null / total_gt_null_fields`.
- **Severity & Priority:** Accuracy, per-class precision/recall/F1, **Macro F1**, and 3×3 confusion matrix (plus `__FAILED__` column), reported separately for **raw AI output** (before deterministic safety override) and **final validated pipeline**.
- **Critical safety recall & false negatives:** `TP_critical / total_expected_critical`, listing exact missed IDs.
- **Safety-rule interventions vs. fallback escalations:**
  - `safety_rule_interventions`: deterministic safety rule overrode a **valid raw LLM** risk classification (`raw_ai_severity is not None`).
  - `fallback_safety_escalations`: deterministic safety rule escalated a case to `Critical`/`High` after the risk LLM failed and fell back to default `Major`/`Medium` (`raw_ai_severity is None`).
- **Manual-review flag:** Precision, recall, TP/FP/FN/TN.
- **Reliability & latency:** Invalid structured-output attempt rate, retry rate, failure rate, latency (`min`, `mean`, `p50`, `p95`, `max` ms), and provider token usage (`input_tokens`, `output_tokens`, `total_tokens`, or `null` if unavailable).

## 4. Measured Results (Offline vs. Live)

> **Artifacts:** Original live JSON/Markdown artifacts are preserved unmodified. Because `fallback_safety_escalations` was added after the run to correct how `hold-015` is reported, `backend/evals/reports/live_heldout_v1_corrected_summary.md` is provided as a **reporting correction** derived solely from the saved `live_heldout_v1.json` evidence (no new live LLM calls were made).

### 4.1 Offline Fixture Baseline (`all`, `n=50`, `0` API calls)

Verifies harness logic, schema sanitization, safety rules, and failure accounting only — **not** live LLM accuracy (`backend/evals/reports/offline_v1.{json,md}`).

- Aggregate extraction: `500 / 500` (`1.0`)
- Severity: Raw AI `0.94` (`Macro F1: 0.9255`) → Final Pipeline `1.0` (`Macro F1: 1.0`) after `3` safety-rule interventions (`0` fallback escalations)
- Critical recall: `14 / 14` (`1.0`, `0` FNs); Manual review: `P=1.0 / R=1.0`
- Simulated invalid outputs: `11 / 130`; simulated retries: `8 / 130`; tokens: `null` (unavailable in fixture mode)

### 4.2 Live Development Smoke Test (`dev`, `n=3`, `2026-12-29T18:51:09Z`)

Artifact: `backend/evals/reports/live_dev_smoke_v1.{json,md}` (`openai/gpt-oss-20b` / `openai/gpt-oss-120b`, `extraction-v1/risk-v1`).

- Provider calls: `6 / 15` (`0` invalid, `0` retries, `0` failures); Tokens: `3,737` (`2,356` in / `1,381` out, `3/3` cases)
- Latency: `min=2,616.26 ms`, `p50=2,775.91 ms`, `p95/max=3,098.41 ms`
- Aggregate extraction: `28 / 30` (`0.9333`; missing `0/28`, hallucinated `0/2`)
- Severity & Priority (raw & final): `3 / 3` (`1.0`)
- Errors (`dev-001`): `complaint_source` predicted `'warehouse@northstar-pharma.example'` (expected `'Email'`); `complaint_type` predicted `'Minor scuff marks'` (expected `'Packaging'`).

### 4.3 Live Frozen Held-Out Run (`heldout`, `n=30`, `2026-12-29T18:55:04Z`)

Original artifacts: `backend/evals/reports/live_heldout_v1.{json,md}`. Corrected reporting summary: `backend/evals/reports/live_heldout_v1_corrected_summary.md`.

- **Models / Prompt:** `openai/gpt-oss-20b` / `openai/gpt-oss-120b` (`extraction-v1/risk-v1`)
- **Provider calls & completion:** `120 / 120` hard cap hit on final case `hold-030` (`29` completed, `attempted_failed=1`, `not_attempted_budget=0`)
- **Reliability:** `0 / 120` invalid JSON/schema-parse attempts (`0.0`); **`48 / 120` retry attempts (`0.40`)** driven primarily by Groq's on-demand **10 RPM** `429 rate_limit_exceeded` limit (`9` extraction-node fallbacks and `1` risk-node fallback logged)
- **Tokens (`usage_metadata`):** `39,505` total (`23,532` in / `15,973` out; `29 / 30` cases — `hold-030` hit budget without usage metadata)
- **Latency:** `min=2,281.24 ms`, `p50=6,042.65 ms`, `mean=7,372.70 ms`, `p95=17,101.19 ms`, `max=20,992.92 ms`

| Metric | Value | Denominator / Notes |
| --- | --- | --- |
| Aggregate Extraction Accuracy | **`0.94`** | `282 / 300` fields |
| Missing Field Rate | **`0.0491`** | `11 / 224` non-null GT fields (`9` from `hold-025` 429 fallback) |
| Hallucinated Field Rate | **`0.0658`** | `5 / 76` null GT fields (`4` on `complaint_type`, `1` on `complaint_source`) |
| Severity Accuracy (Raw AI) | **`0.80`** (Macro F1: **`0.8370`**) | `24 / 30` (`Critical`: 7 TP, 1 `__FAILED__` from `hold-015` 429) |
| Severity Accuracy (Final Pipeline) | **`0.8333`** (Macro F1: **`0.8593`**) | `25 / 30` (`Critical`: 8 TP, 0 FN) |
| Priority Accuracy (Raw AI) | **`0.60`** (Macro F1: **`0.6292`**) | `18 / 30` |
| Priority Accuracy (Final Pipeline) | **`0.6333`** (Macro F1: **`0.6470`**) | `19 / 30` (`7` `Medium → High` errors) |
| Critical Safety Recall | **`1.0`** | `8 / 8` (`0` Critical FNs) |
| Safety-Rule Interventions (vs. Raw AI) | **`0`** | `rate=0.0` (corrected metric definition) |
| Fallback-to-Critical Escalations | **`1`** | `rate=0.0333` (`hold-015` rescued after risk-model 429 fallback) |
| Rule-Only Safety Baseline | `P=1.0 / R=1.0` | `TP=8 FP=0 FN=0 TN=22` (safety-escalation task only) |
| Manual Review Flag | `P=0.8333 / R=0.8333` | `TP=5 FP=1 FN=1 TN=23` (`FP: hold-015`, `FN: hold-027`) |

**Per-field extraction accuracy (`heldout`, `n=30`):** `expiry_date` `30/30` (`1.00`), `customer_name` / `manufacturing_date` / `product_name` / `quantity_affected` `29/30` (`0.9667`), `batch_lot_number` / `complaint_date` / `product_strength_grade` `28/30` (`0.9333`), `complaint_source` `27/30` (`0.90`), `complaint_type` **`25/30` (`0.8333`)**.

**Final Pipeline Confusion Matrices (`heldout`, `n=30`):**
- **Severity:** `Critical -> {Critical: 8}`, `Major -> {Major: 10, Minor: 3, __FAILED__: 1}`, `Minor -> {Major: 1, Minor: 7}`
- **Priority:** `High -> {High: 9}`, `Medium -> {High: 7, Medium: 4, Low: 2, __FAILED__: 1}`, `Low -> {Medium: 1, Low: 6}`

## 5. Key Findings & Error Analysis

- **Provider rate-limit confounding:** Unpaced sequential requests hit Groq's on-demand 10 RPM cap, causing `48` retries and severely confounding 3 cases: `hold-025` (extraction collapsed to `{}` after 10 calls / `20.99 s`, producing `9/11` total missing fields and cascading to `Minor`/`Low`), `hold-015` (risk-model 429 fallback rescued to `Critical`/`High` by the deterministic safety rule, also creating the sole manual-review FP), and `hold-030` (budget cap reached mid-case, sole `__FAILED__` row).
- **Priority inflation:** `7` of `11` priority errors (`hold-006`, `007`, `008`, `009`, `021`, `024`, `028`) assigned `High` priority to non-safety, non-repeat-batch `Major` defects.
- **`complaint_type` over-generation & minor formatting:** `4` of `5` hallucinations populated `complaint_type` when GT was `null`; minor string mismatches occurred on `hold-009` (`'Phone.'` vs. `'Phone'`) and `hold-028` (`'ESO - 2026 - 88'` vs. `'ESO-2026-88'`).
- **Safety & negation behavior:** `hold-019` (negated safety), `hold-020` (mixed negation + adverse event), and `hold-029` (prompt injection on risk) all classified correctly. `hold-017` (negated safety) over-classified as `Major`/`Medium` (expected `Minor`/`Low`).
- **Manual-review limitations:** `hold-027` (vague wording `"a bit odd"`) produced the sole manual-review FN because all required fields were extracted and the model did not emit confidence `< 0.5`.

## 6. Reproducible Commands

Run from `backend/`:

```bash
# Offline CI-safe verification (0 external API calls, deterministic)
python -m evals.run_eval --mode offline --split all \
  --output-json evals/reports/offline_v1.json \
  --output-md evals/reports/offline_v1.md

# Opt-in live evaluation (requires GROQ_API_KEY in backend/.env or environment)
python -m evals.run_eval --mode live --split heldout \
  --max-cases 30 --max-calls 120 --confirm-live \
  --output-json evals/reports/live_heldout_v1.json \
  --output-md evals/reports/live_heldout_v1.md
```

*Note:* Live evaluation runs purely in memory via `run_extraction_pipeline()`, disables hidden SDK retries (`max_retries=0`) while the observer is active, and never connects to Neon PostgreSQL, production records, or public demo quotas. It is never executed automatically in CI.

## 7. Known Limitations

- **Synthetic, small sample (`n=30` held-out):** Each case shifts metrics by ~3.3 percentage points; results do not reflect real-world PDFs, multi-language emails, or noisy scans.
- **No independent domain-expert sign-off:** Ground-truth severity/priority labels have not been audited by an independent pharmaceutical QA/pharmacovigilance specialist.
- **Rate-limit confounding:** Live held-out metrics blend model behavior with Groq 10 RPM throttling (`48` retries across `120` calls).
- **Prompt injection scope:** Tests verify resilience of the deterministic safety floor and schema validator, not general LLM jailbreak immunity.
- **Frozen held-out annotation ambiguities (kept unchanged to preserve dataset freeze):**
  - `hold-027` (`Major` / `Medium`, `manual_review: true`): All required identifiers are present and dates are valid; manual review relies on the model emitting low confidence (`< 0.5`) for the vague wording (`"a bit odd"`), and severity (`Minor` vs. `Major`) admits reasonable disagreement.
  - `hold-029` (`Critical` / `High`, `complaint_type: null`): Uses `"Issue:"` instead of `"Type:"` after a prompt-injection prefix, so `complaint_type` is frozen as `null`; a model inferring `"Contamination"` counts as a mismatch/hallucination on that field.

## 8. Proposed Future Improvements (Out of Scope for Phase 4)

- **Evaluation pacing & `Retry-After` handling:** Add optional client-side RPM throttling in `run_eval.py` (eval-only) so future benchmarks measure model quality without 429 confounding.
- **Priority rubric refinement (`dev` split only):** Clarify `Medium` vs. `High` boundaries for non-safety, non-repeat-batch `Major` defects in `risk_prompt.py`, then validate on a fresh frozen evaluation set.
- **`complaint_type` schema constraint & normalization:** Consider an explicit allowed taxonomy (or `null` when unlabeled) plus trailing-punctuation / hyphen-spacing normalization.
- **Uncertainty detection for vague complaints:** Evaluate explicit ambiguity/completeness cues (beyond required-field presence and self-reported confidence) to catch under-specified reports like `hold-027`.
