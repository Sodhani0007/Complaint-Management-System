# AI Evaluation Summary (live)

> **Live evaluation against configured Groq models on synthetic data; not independent pharmaceutical regulatory validation.**

- **Dataset:** `v1.0.0` (`heldout`, n=60, attempted_failed=0, not_attempted_budget=0)
- **Dataset SHA-256:** `0302336ddd29acc0...` (held-out: `31544dbadec1a302...`)
- **Models / Prompt:** `openai/gpt-oss-20b` / `openai/gpt-oss-120b` (`extraction-v1/risk-v1`)
- **Run Date (UTC):** `2026-12-30T05:45:57.970665+00:00`

## Headline Metrics

| Metric | Value | Denominator / Notes |
| --- | --- | --- |
| Aggregate Extraction Accuracy | 0.945 | 567 / 600 fields |
| Missing Field Rate | 0.0154 | 7 / 456 non-null GT fields |
| Hallucinated Field Rate | 0.0556 | 8 / 144 null GT fields |
| Severity Accuracy (Raw AI) | 0.8167 (Macro F1: 0.8233) | n=60 |
| Severity Accuracy (Final Pipeline) | 0.8167 (Macro F1: 0.8233) | n=60 |
| Priority Accuracy (Final Pipeline) | 0.6167 (Macro F1: 0.6161) | n=60 |
| Critical Safety Recall | 1.0 | 13 / 13 (FN=0) |
| Safety-Rule Interventions (vs Raw AI) | 0 | rate=0.0 |
| Fallback-to-Critical Escalations | 0 | rate=0.0 |
| Rule-Only Safety Baseline | P=1.0 / R=1.0 | TP=13 FP=0 FN=0 TN=47 |
| Manual Review Flag | P=1.0 / R=0.5333 | TP=8 FP=0 FN=7 TN=45 |
| Invalid Output Rate | 0.0073 | 1 / 137 calls |
| Retry Rate | 0.0073 | 1 / 137 calls |
| Latency (p50 / p95 / max ms) | 13096.64 / 25922.49 / 26522.67 | n=60 |
| Total Tokens | 95594 | cases with usage=60 |
