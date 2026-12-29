# AI Evaluation Summary (live)

> **Reporting Correction (NOT a new evaluation run):** Derived strictly from the preserved `live_heldout_v1.json` artifact with zero additional LLM calls. Separates `fallback_safety_escalations` (when `raw_ai_severity` is `null` after a risk-LLM failure and the deterministic safety rule escalated to `Critical`/`High`) from `safety_rule_interventions` (overrides of valid raw LLM predictions).

- **Fallback-to-Critical Escalation Case IDs:** hold-015
- **Original Preserved Artifacts:** `evals/reports/live_heldout_v1.json`, `evals/reports/live_heldout_v1.md`

> **Live evaluation against configured Groq models on synthetic data; not independent pharmaceutical regulatory validation.**

- **Dataset:** `v1.0.0` (`heldout`, n=30, attempted_failed=1, not_attempted_budget=0)
- **Dataset SHA-256:** `22bc9e194ba497ad...` (held-out: `f97dbb978634eae8...`)
- **Models / Prompt:** `openai/gpt-oss-20b` / `openai/gpt-oss-120b` (`extraction-v1/risk-v1`)
- **Run Date (UTC):** `2026-12-29T18:55:04.227960+00:00`

## Headline Metrics

| Metric | Value | Denominator / Notes |
| --- | --- | --- |
| Aggregate Extraction Accuracy | 0.94 | 282 / 300 fields |
| Missing Field Rate | 0.0491 | 11 / 224 non-null GT fields |
| Hallucinated Field Rate | 0.0658 | 5 / 76 null GT fields |
| Severity Accuracy (Raw AI) | 0.8 (Macro F1: 0.837) | n=30 |
| Severity Accuracy (Final Pipeline) | 0.8333 (Macro F1: 0.8593) | n=30 |
| Priority Accuracy (Final Pipeline) | 0.6333 (Macro F1: 0.647) | n=30 |
| Critical Safety Recall | 1.0 | 8 / 8 (FN=0) |
| Safety-Rule Interventions (vs Raw AI) | 0 | rate=0.0 |
| Fallback-to-Critical Escalations | 1 | rate=0.0333 |
| Rule-Only Safety Baseline | P=1.0 / R=1.0 | TP=8 FP=0 FN=0 TN=22 |
| Manual Review Flag | P=0.8333 / R=0.8333 | TP=5 FP=1 FN=1 TN=23 |
| Invalid Output Rate | 0.0 | 0 / 120 calls |
| Retry Rate | 0.4 | 48 / 120 calls |
| Latency (p50 / p95 / max ms) | 6042.65 / 17101.19 / 20992.92 | n=30 |
| Total Tokens | 39505 | cases with usage=29 |
