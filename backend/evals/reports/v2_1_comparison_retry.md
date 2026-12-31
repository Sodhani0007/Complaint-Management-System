# Paired Evaluation Comparison

> **Synthetic dataset comparison only; wide 95% Wilson intervals reflect small n. Do not claim regulatory compliance or unsupported statistical significance.**

- **Split / n:** `heldout` (`n=60`)
- **Held-out SHA-256:** `31544dbadec1a302...`
- **Baseline Prompt:** `extraction-v1/risk-v1`
- **Candidate Prompt:** `extraction-v2/risk-v2`

## Headline Metrics

| Metric | Baseline | Candidate | Delta |
| --- | --- | --- | --- |
| `extraction_aggregate_accuracy` | 0.945 | 0.98 | 0.035 |
| `missing_field_rate` | 0.0154 | 0.0241 | 0.0087 |
| `hallucinated_field_rate` | 0.0556 | 0.0 | -0.0556 |
| `severity_final_accuracy` | 0.8167 | 0.8333 | 0.0166 |
| `severity_final_macro_f1` | 0.8233 | 0.8443 | 0.021 |
| `priority_final_accuracy` | 0.6167 | 0.85 | 0.2333 |
| `priority_final_macro_f1` | 0.6161 | 0.8492 | 0.2331 |
| `critical_safety_recall` | 1.0 | 1.0 | 0.0 |
| `safety_rule_interventions` | 0 | 0 | 0 |
| `fallback_safety_escalations` | 0 | 0 | 0 |
| `manual_review_precision` | 1.0 | 1.0 | 0.0 |
| `manual_review_recall` | 0.5333 | 0.8 | 0.2667 |
| `manual_review_f1` | 0.6957 | 0.8889 | 0.1932 |
| `invalid_output_rate` | 0.0073 | 0.0 | -0.0073 |
| `retry_rate` | 0.0073 | 0.0075 | 0.0002 |
| `failure_rate` | 0.0 | 0.0 | 0.0 |
| `total_tokens` | 95594 | 153213 | 57619 |

## 95% Wilson Confidence Intervals

- Severity Accuracy: baseline `(0.7008, 0.8944)` vs candidate `(0.7197, 0.9069)`
- Priority Accuracy: baseline `(0.4902, 0.7291)` vs candidate `(0.7389, 0.919)`

## Paired Case-Level Changes

| Dimension | Both Correct | Both Wrong | Improved | Regressed | Improved IDs | Regressed IDs |
| --- | --- | --- | --- | --- | --- | --- |
| `exact_extraction` | 35 | 8 | 15 | 2 | v2-hold-003, v2-hold-009, v2-hold-010, v2-hold-012, v2-hold-022, v2-hold-027, v2-hold-035, v2-hold-046, v2-hold-047, v2-hold-048, v2-hold-049, v2-hold-056, v2-hold-057, v2-hold-058, v2-hold-059 | v2-hold-045, v2-hold-052 |
| `severity_final` | 47 | 8 | 3 | 2 | v2-hold-032, v2-hold-035, v2-hold-054 | v2-hold-016, v2-hold-022 |
| `priority_final` | 35 | 7 | 16 | 2 | v2-hold-015, v2-hold-017, v2-hold-018, v2-hold-019, v2-hold-020, v2-hold-021, v2-hold-023, v2-hold-025, v2-hold-026, v2-hold-027, v2-hold-028, v2-hold-030, v2-hold-035, v2-hold-047, v2-hold-052, v2-hold-054 | v2-hold-016, v2-hold-055 |
| `manual_review` | 52 | 2 | 5 | 1 | v2-hold-046, v2-hold-054, v2-hold-057, v2-hold-058, v2-hold-059 | v2-hold-050 |

## Format-Stratified Breakdown (Structured vs. Diversified)

| Group | n | Exact Extraction (B → C) | Severity (B → C) | Priority (B → C) | Manual Review (B → C) |
| --- | --- | --- | --- | --- | --- |
| `diversified_freeform` | 20 | 4/20 → 11/20 | 17/20 → 18/20 | 11/20 → 18/20 | 18/20 → 19/20 |
| `structured_template` | 40 | 33/40 → 39/40 | 32/40 → 32/40 | 26/40 → 33/40 | 35/40 → 38/40 |
