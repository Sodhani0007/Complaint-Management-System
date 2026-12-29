# AI Evaluation Summary (offline)

> **Offline fixture run verifies harness logic, validation, and safety safeguards only — NOT live LLM accuracy.**

- **Dataset:** `v1.0.0` (`all`, n=50, attempted_failed=0, not_attempted_budget=0)
- **Dataset SHA-256:** `22bc9e194ba497ad...` (held-out: `f97dbb978634eae8...`)
- **Models / Prompt:** `offline-fixture` / `offline-fixture` (`extraction-v1/risk-v1`)
- **Run Date (UTC):** `offline-deterministic`

## Headline Metrics

| Metric | Value | Denominator / Notes |
| --- | --- | --- |
| Aggregate Extraction Accuracy | 1.0 | 500 / 500 fields |
| Missing Field Rate | 0.0 | 0 / 370 non-null GT fields |
| Hallucinated Field Rate | 0.0 | 0 / 130 null GT fields |
| Severity Accuracy (Raw AI) | 0.94 (Macro F1: 0.9255) | n=50 |
| Severity Accuracy (Final Pipeline) | 1.0 (Macro F1: 1.0) | n=50 |
| Priority Accuracy (Final Pipeline) | 1.0 (Macro F1: 1.0) | n=50 |
| Critical Safety Recall | 1.0 | 14 / 14 (FN=0) |
| Safety-Rule Interventions (vs Raw AI) | 3 | rate=0.06 |
| Fallback-to-Critical Escalations | 0 | rate=0.0 |
| Rule-Only Safety Baseline | P=1.0 / R=1.0 | TP=14 FP=0 FN=0 TN=36 |
| Manual Review Flag | P=1.0 / R=1.0 | TP=11 FP=0 FN=0 TN=39 |
| Invalid Output Rate | 0.0846 | 11 / 130 calls |
| Retry Rate | 0.0615 | 8 / 130 calls |
| Latency (p50 / p95 / max ms) | 1.63 / 3.36 / 7.13 | n=50 |
| Total Tokens | None | cases with usage=0 |
