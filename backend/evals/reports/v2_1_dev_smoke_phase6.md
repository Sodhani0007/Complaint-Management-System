# AI Evaluation Summary (live)

> **Live evaluation against configured Groq models on synthetic data; not independent pharmaceutical regulatory validation.**

- **Dataset:** `v2.1.0` (`dev`, n=5, attempted_failed=0, not_attempted_budget=0)
- **Dataset SHA-256:** `0302336ddd29acc0...` (held-out: `31544dbadec1a302...`)
- **Models / Prompt:** `openai/gpt-oss-20b` / `openai/gpt-oss-120b` (`extraction-v2/risk-v2`)
- **Run Date (UTC):** `2026-12-30T05:30:53.247944+00:00`

## Headline Metrics

| Metric | Value | Denominator / Notes |
| --- | --- | --- |
| Aggregate Extraction Accuracy | 1.0 | 50 / 50 fields |
| Missing Field Rate | 0.0 | 0 / 38 non-null GT fields |
| Hallucinated Field Rate | 0.0 | 0 / 12 null GT fields |
| Severity Accuracy (Raw AI) | 1.0 (Macro F1: 1.0) | n=5 |
| Severity Accuracy (Final Pipeline) | 1.0 (Macro F1: 1.0) | n=5 |
| Priority Accuracy (Final Pipeline) | 1.0 (Macro F1: 1.0) | n=5 |
| Critical Safety Recall | None | 0 / 0 (FN=0) |
| Safety-Rule Interventions (vs Raw AI) | 0 | rate=0.0 |
| Fallback-to-Critical Escalations | 0 | rate=0.0 |
| Rule-Only Safety Baseline | P=None / R=None | TP=0 FP=0 FN=0 TN=5 |
| Manual Review Flag | P=None / R=None / F1=None | TP=0 FP=0 FN=0 TN=5 |
| Invalid Output Rate | 0.0 | 0 / 10 calls |
| Retry Rate | 0.0 | 0 / 10 calls |
| Latency (p50 / p95 / max ms) | 13068.01 / 13146.17 / 13146.17 | n=5 |
| Total Tokens | 10745 | cases with usage=5 |
