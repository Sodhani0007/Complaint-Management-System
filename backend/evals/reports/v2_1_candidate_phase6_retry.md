# AI Evaluation Summary (live)

> **Live evaluation against configured Groq models on synthetic data; not independent pharmaceutical regulatory validation.**

- **Dataset:** `v2.1.0` (`heldout`, n=60, attempted_failed=0, not_attempted_budget=0)
- **Dataset SHA-256:** `0302336ddd29acc0...` (held-out: `31544dbadec1a302...`)
- **Models / Prompt:** `openai/gpt-oss-20b` / `openai/gpt-oss-120b` (`extraction-v2/risk-v2`)
- **Run Date (UTC):** `2026-12-31T07:32:45.494745+00:00`

## Headline Metrics

| Metric | Value | Denominator / Notes |
| --- | --- | --- |
| Aggregate Extraction Accuracy | 0.98 | 588 / 600 fields |
| Missing Field Rate | 0.0241 | 11 / 456 non-null GT fields |
| Hallucinated Field Rate | 0.0 | 0 / 144 null GT fields |
| Severity Accuracy (Raw AI) | 0.8333 (Macro F1: 0.8443) | n=60 |
| Severity Accuracy (Final Pipeline) | 0.8333 (Macro F1: 0.8443) | n=60 |
| Priority Accuracy (Final Pipeline) | 0.85 (Macro F1: 0.8492) | n=60 |
| Critical Safety Recall | 1.0 | 13 / 13 (FN=0) |
| Safety-Rule Interventions (vs Raw AI) | 0 | rate=0.0 |
| Fallback-to-Critical Escalations | 0 | rate=0.0 |
| Rule-Only Safety Baseline | P=1.0 / R=1.0 | TP=13 FP=0 FN=0 TN=47 |
| Manual Review Flag | P=1.0 / R=0.8 / F1=0.8889 | TP=12 FP=0 FN=3 TN=45 |
| Invalid Output Rate | 0.0 | 0 / 133 calls |
| Retry Rate | 0.0075 | 1 / 133 calls |
| Latency (p50 / p95 / max ms) | 13060.01 / 25802.7 / 26376.76 | n=60 |
| Total Tokens | 153213 | cases with usage=60 |
