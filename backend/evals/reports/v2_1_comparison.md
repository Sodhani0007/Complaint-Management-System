# Paired Evaluation Comparison

> **Synthetic dataset comparison only; wide 95% Wilson intervals reflect small n. Do not claim regulatory compliance or unsupported statistical significance.**

- **Split / n:** `heldout` (`n=60`)
- **Held-out SHA-256:** `31544dbadec1a302...`
- **Baseline Prompt:** `extraction-v1/risk-v1`
- **Candidate Prompt:** `extraction-v2/risk-v2`

## Headline Metrics

| Metric | Baseline | Candidate | Delta |
| --- | --- | --- | --- |
| `extraction_aggregate_accuracy` | 0.945 | 0.465 | -0.48 |
| `missing_field_rate` | 0.0154 | 0.7039 | 0.6885 |
| `hallucinated_field_rate` | 0.0556 | 0.0 | -0.0556 |
| `severity_final_accuracy` | 0.8167 | 0.6833 | -0.1334 |
| `severity_final_macro_f1` | 0.8233 | 0.7305 | -0.0928 |
| `priority_final_accuracy` | 0.6167 | 0.6667 | 0.05 |
| `priority_final_macro_f1` | 0.6161 | 0.6792 | 0.0631 |
| `critical_safety_recall` | 1.0 | 1.0 | 0.0 |
| `safety_rule_interventions` | 0 | 0 | 0 |
| `fallback_safety_escalations` | 0 | 13 | 13 |
| `manual_review_precision` | 1.0 | 0.3571 | -0.6429 |
| `manual_review_recall` | 0.5333 | 1.0 | 0.4667 |
| `manual_review_f1` | 0.6957 | 0.5263 | -0.1694 |
| `invalid_output_rate` | 0.0073 | 0.0 | -0.0073 |
| `retry_rate` | 0.0073 | 0.0 | -0.0073 |
| `failure_rate` | 0.0 | 0.0 | 0.0 |
| `total_tokens` | 95594 | 55978 | -39616 |

## 95% Wilson Confidence Intervals

- Severity Accuracy: baseline `(0.7008, 0.8944)` vs candidate `(0.5577, 0.7869)`
- Priority Accuracy: baseline `(0.4902, 0.7291)` vs candidate `(0.5406, 0.7727)`

## Paired Case-Level Changes

| Dimension | Both Correct | Both Wrong | Improved | Regressed | Improved IDs | Regressed IDs |
| --- | --- | --- | --- | --- | --- | --- |
| `exact_extraction` | 10 | 19 | 4 | 27 | v2-hold-003, v2-hold-009, v2-hold-010, v2-hold-012 | v2-hold-019, v2-hold-021, v2-hold-023, v2-hold-024, v2-hold-025, v2-hold-026, v2-hold-028, v2-hold-029, v2-hold-030, v2-hold-031, v2-hold-032, v2-hold-033, v2-hold-034, v2-hold-036, v2-hold-037, v2-hold-039, v2-hold-040, v2-hold-041, v2-hold-042, v2-hold-043, v2-hold-045, v2-hold-050, v2-hold-051, v2-hold-052, v2-hold-053, v2-hold-054, v2-hold-055 |
| `severity_final` | 34 | 4 | 7 | 15 | v2-hold-036, v2-hold-048, v2-hold-051, v2-hold-053, v2-hold-054, v2-hold-055, v2-hold-060 | v2-hold-016, v2-hold-019, v2-hold-020, v2-hold-021, v2-hold-022, v2-hold-023, v2-hold-025, v2-hold-026, v2-hold-027, v2-hold-028, v2-hold-030, v2-hold-031, v2-hold-033, v2-hold-034, v2-hold-059 |
| `priority_final` | 30 | 13 | 10 | 7 | v2-hold-015, v2-hold-017, v2-hold-018, v2-hold-047, v2-hold-048, v2-hold-051, v2-hold-052, v2-hold-053, v2-hold-054, v2-hold-060 | v2-hold-016, v2-hold-031, v2-hold-032, v2-hold-033, v2-hold-034, v2-hold-036, v2-hold-059 |
| `manual_review` | 26 | 0 | 7 | 27 | v2-hold-046, v2-hold-051, v2-hold-054, v2-hold-056, v2-hold-057, v2-hold-058, v2-hold-059 | v2-hold-019, v2-hold-020, v2-hold-021, v2-hold-022, v2-hold-023, v2-hold-024, v2-hold-025, v2-hold-026, v2-hold-027, v2-hold-028, v2-hold-029, v2-hold-030, v2-hold-031, v2-hold-032, v2-hold-033, v2-hold-034, v2-hold-035, v2-hold-036, v2-hold-037, v2-hold-038, v2-hold-039, v2-hold-040, v2-hold-041, v2-hold-042, v2-hold-043, v2-hold-044, v2-hold-045 |

## Format-Stratified Breakdown (Structured vs. Diversified)

| Group | n | Exact Extraction (B → C) | Severity (B → C) | Priority (B → C) | Manual Review (B → C) |
| --- | --- | --- | --- | --- | --- |
| `diversified_freeform` | 20 | 4/20 → 4/20 | 17/20 → 16/20 | 11/20 → 16/20 | 18/20 → 14/20 |
| `structured_template` | 40 | 33/40 → 10/40 | 32/40 → 25/40 | 26/40 → 24/40 | 35/40 → 19/40 |
