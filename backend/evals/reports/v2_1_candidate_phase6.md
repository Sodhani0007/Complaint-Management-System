# AI Evaluation Summary (live)

> **Live evaluation against configured Groq models on synthetic data; not independent pharmaceutical regulatory validation.**

- **Dataset:** `v2.1.0` (`heldout`, n=60, attempted_failed=0, not_attempted_budget=0)
- **Dataset SHA-256:** `0302336ddd29acc0...` (held-out: `31544dbadec1a302...`)
- **Models / Prompt:** `openai/gpt-oss-20b` / `openai/gpt-oss-120b` (`extraction-v2/risk-v2`)
- **Run Date (UTC):** `2026-12-30T05:59:09.230730+00:00`

## Headline Metrics

| Metric | Value | Denominator / Notes |
| --- | --- | --- |
| Aggregate Extraction Accuracy | 0.465 | 279 / 600 fields |
| Missing Field Rate | 0.7039 | 321 / 456 non-null GT fields |
| Hallucinated Field Rate | 0.0 | 0 / 144 null GT fields |
| Severity Accuracy (Raw AI) | 0.2833 (Macro F1: 0.2557) | n=60 |
| Severity Accuracy (Final Pipeline) | 0.6833 (Macro F1: 0.7305) | n=60 |
| Priority Accuracy (Final Pipeline) | 0.6667 (Macro F1: 0.6792) | n=60 |
| Critical Safety Recall | 1.0 | 13 / 13 (FN=0) |
| Safety-Rule Interventions (vs Raw AI) | 0 | rate=0.0 |
| Fallback-to-Critical Escalations | 13 | rate=0.2167 |
| Rule-Only Safety Baseline | P=1.0 / R=1.0 | TP=13 FP=0 FN=0 TN=47 |
| Manual Review Flag | P=0.3571 / R=1.0 / F1=0.5263 | TP=15 FP=27 FN=0 TN=18 |
| Invalid Output Rate | 0.0 | 0 / 120 calls |
| Retry Rate | 0.0 | 0 / 120 calls |
| Latency (p50 / p95 / max ms) | 13004.92 / 13402.52 / 17713.46 | n=60 |
| Total Tokens | 55978 | cases with usage=35 |
