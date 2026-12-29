# AI Evaluation Summary (live)

> **Live evaluation against configured Groq models on synthetic data; not independent pharmaceutical regulatory validation.**

- **Dataset:** `v1.0.0` (`dev`, n=3, attempted_failed=0, not_attempted_budget=0)
- **Dataset SHA-256:** `22bc9e194ba497ad...` (held-out: `f97dbb978634eae8...`)
- **Models / Prompt:** `openai/gpt-oss-20b` / `openai/gpt-oss-120b` (`extraction-v1/risk-v1`)
- **Run Date (UTC):** `2026-12-29T18:51:09.192407+00:00`

## Headline Metrics

| Metric | Value | Denominator / Notes |
| --- | --- | --- |
| Aggregate Extraction Accuracy | 0.9333 | 28 / 30 fields |
| Missing Field Rate | 0.0 | 0 / 28 non-null GT fields |
| Hallucinated Field Rate | 0.0 | 0 / 2 null GT fields |
| Severity Accuracy (Raw AI) | 1.0 (Macro F1: 1.0) | n=3 |
| Severity Accuracy (Final Pipeline) | 1.0 (Macro F1: 1.0) | n=3 |
| Priority Accuracy (Final Pipeline) | 1.0 (Macro F1: 1.0) | n=3 |
| Critical Safety Recall | None | 0 / 0 (FN=0) |
| Safety-Rule Interventions | 0 | rate=0.0 |
| Rule-Only Safety Baseline | P=None / R=None | TP=0 FP=0 FN=0 TN=3 |
| Manual Review Flag | P=None / R=None | TP=0 FP=0 FN=0 TN=3 |
| Invalid Output Rate | 0.0 | 0 / 6 calls |
| Retry Rate | 0.0 | 0 / 6 calls |
| Latency (p50 / p95 / max ms) | 2775.91 / 3098.41 / 3098.41 | n=3 |
| Total Tokens | 3737 | cases with usage=3 |
