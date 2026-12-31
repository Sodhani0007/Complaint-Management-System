"""Phase 4 CLI evaluation harness (offline CI-safe mode & opt-in live Groq mode).

Usage (from backend/):
  python -m evals.run_eval --mode offline --split all
  python -m evals.run_eval --mode live --split heldout --max-cases 10 --max-calls 30 --confirm-live
"""

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.ai.graph import run_extraction_pipeline
from app.ai.llm_client import (
    LLMBudgetExceededError,
    reset_llm_call_observer,
    set_llm_call_observer,
)
from app.ai.nodes.risk_classify import contains_safety_keyword
from app.config import settings
from evals.metrics import compute_metrics
from evals.offline_fixtures import build_offline_llm
from evals.schema import CaseResult, EvalCase, load_dataset

DATASET_VERSION = "1.0.0"
DEFAULT_DATASET = Path(__file__).resolve().parent / "dataset_v1.jsonl"
DEFAULT_REPORTS_DIR = Path(__file__).resolve().parent / "reports"


class CallObserver:
    """Tracks per-case attempts, raw LLM risk predictions, tokens, and hard call budget."""

    def __init__(self, remaining_budget: int | None, min_interval_seconds: float = 0.0):
        self.remaining_budget = remaining_budget
        self.min_interval_seconds = max(0.0, float(min_interval_seconds))
        self.last_call_monotonic: float | None = None
        self.total_calls = 0
        self.reset_case()

    def reset_case(self) -> None:
        self.case_calls = 0
        self.case_invalid_attempts = 0
        self.case_retries = 0
        self.raw_ai_severity: str | None = None
        self.raw_ai_priority: str | None = None
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.saw_usage = False
        self.budget_exceeded = False

    def before_call(self, *, model_name: str, attempt: int) -> None:
        if self.remaining_budget is not None and self.total_calls >= self.remaining_budget:
            self.budget_exceeded = True
            raise LLMBudgetExceededError(
                f"Evaluation provider-call budget ({self.remaining_budget}) exhausted."
            )
        if self.min_interval_seconds > 0 and self.last_call_monotonic is not None:
            wait_s = self.min_interval_seconds - (time.monotonic() - self.last_call_monotonic)
            if wait_s > 0:
                time.sleep(wait_s)
        self.last_call_monotonic = time.monotonic()
        self.total_calls += 1
        self.case_calls += 1
        if attempt > 0:
            self.case_retries += 1

    def record_success(
        self,
        *,
        model_name: str,
        attempt: int,
        latency_ms: float,
        parsed: dict[str, Any],
        usage: Any,
    ) -> None:
        if model_name == settings.GROQ_REASONING_MODEL or (
            "severity" in parsed and "priority" in parsed and "reasoning" in parsed
        ):
            self.raw_ai_severity = str(parsed.get("severity")) if parsed.get("severity") is not None else None
            self.raw_ai_priority = str(parsed.get("priority")) if parsed.get("priority") is not None else None
        if isinstance(usage, dict):
            inp = usage.get("input_tokens")
            out = usage.get("output_tokens")
            tot = usage.get("total_tokens")
            if isinstance(inp, int) and isinstance(out, int):
                self.saw_usage = True
                self.input_tokens += inp
                self.output_tokens += out
                self.total_tokens += int(tot) if isinstance(tot, int) else (inp + out)

    def record_failure(
        self,
        *,
        model_name: str,
        attempt: int,
        latency_ms: float,
        error_type: str,
        error: str,
    ) -> None:
        if error_type == "invalid_json_structure":
            self.case_invalid_attempts += 1


def evaluate_case(case: EvalCase, *, mode: str, observer: CallObserver) -> CaseResult:
    observer.reset_case()
    rule_hit = contains_safety_keyword(case.raw_input)
    started = time.perf_counter()
    token = set_llm_call_observer(observer)
    try:
        if mode == "offline":
            fake_llm = build_offline_llm(case)
            with patch("app.ai.llm_client.get_llm_client", return_value=fake_llm):
                output = run_extraction_pipeline(
                    raw_input=case.raw_input,
                    input_type="text",
                    batch_has_prior_complaints=case.batch_has_prior_complaints,
                )
        else:
            output = run_extraction_pipeline(
                raw_input=case.raw_input,
                input_type="text",
                batch_has_prior_complaints=case.batch_has_prior_complaints,
            )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        fields = dict(output.get("fields") or {})
        final_sev = fields.get("initial_severity")
        final_pri = fields.get("priority")
        intervened = (
            observer.raw_ai_severity is not None
            and (
                final_sev != observer.raw_ai_severity
                or final_pri != observer.raw_ai_priority
            )
            and rule_hit
        )
        fallback_escalated = (
            not observer.budget_exceeded
            and observer.raw_ai_severity is None
            and final_sev == "Critical"
            and rule_hit
        )
        return CaseResult(
            id=case.id,
            split=case.split,
            category=case.category,
            succeeded=not observer.budget_exceeded,
            error="Budget exceeded during case execution" if observer.budget_exceeded else None,
            budget_exceeded=observer.budget_exceeded,
            predicted_fields=fields,
            raw_ai_severity=observer.raw_ai_severity,
            raw_ai_priority=observer.raw_ai_priority,
            final_severity=final_sev,
            final_priority=final_pri,
            rule_only_safety_hit=rule_hit,
            safety_rule_intervened=intervened,
            fallback_safety_escalation=fallback_escalated,
            predicted_requires_manual_review=bool(output.get("requires_manual_review", False)),
            invalid_output_attempts=observer.case_invalid_attempts,
            retry_attempts=observer.case_retries,
            provider_calls=observer.case_calls,
            latency_ms=round(elapsed_ms, 2),
            input_tokens=observer.input_tokens if observer.saw_usage else None,
            output_tokens=observer.output_tokens if observer.saw_usage else None,
            total_tokens=observer.total_tokens if observer.saw_usage else None,
        )
    except Exception as exc:  # noqa: BLE001 -- record case failure/budget exhaustion explicitly in metrics
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return CaseResult(
            id=case.id,
            split=case.split,
            category=case.category,
            succeeded=False,
            error=f"{type(exc).__name__}: {exc}",
            budget_exceeded=observer.budget_exceeded or isinstance(exc, LLMBudgetExceededError),
            not_attempted=False,
            raw_ai_severity=observer.raw_ai_severity,
            raw_ai_priority=observer.raw_ai_priority,
            rule_only_safety_hit=rule_hit,
            invalid_output_attempts=observer.case_invalid_attempts,
            retry_attempts=observer.case_retries,
            provider_calls=observer.case_calls,
            latency_ms=round(elapsed_ms, 2),
            input_tokens=observer.input_tokens if observer.saw_usage else None,
            output_tokens=observer.output_tokens if observer.saw_usage else None,
            total_tokens=observer.total_tokens if observer.saw_usage else None,
        )
    finally:
        reset_llm_call_observer(token)


def render_markdown_summary(report: dict[str, Any]) -> str:
    m = report["metrics"]
    ext = m["extraction"]
    sev_raw = m["classification"]["severity_raw_ai"]
    sev_fin = m["classification"]["severity_final_pipeline"]
    pri_fin = m["classification"]["priority_final_pipeline"]
    saf = m["safety"]
    rb = saf["rule_only_baseline"]
    rev = m["manual_review"]
    rel = m["reliability"]
    lat = m["latency_ms"]
    tok = m["tokens"]
    lines = [
        f"# AI Evaluation Summary ({report['mode']})",
        "",
        f"> **{report['disclaimer']}**",
        "",
        (
            f"- **Dataset:** `v{report['dataset_version']}` "
            f"(`{report['split']}`, n={m['sample_size']}, "
            f"attempted_failed={m['attempted_failed_cases']}, "
            f"not_attempted_budget={m['not_attempted_budget_cases']})"
        ),
        (
            f"- **Dataset SHA-256:** `{report['dataset_sha256'][:16]}...` "
            f"(held-out: `{report['heldout_sha256'][:16]}...`)"
        ),
        (
            f"- **Models / Prompt:** `{report['extraction_model']}` / "
            f"`{report['reasoning_model']}` (`{report['prompt_version']}`)"
        ),
        f"- **Run Date (UTC):** `{report['run_date_utc']}`",
        "",
        "## Headline Metrics",
        "",
        "| Metric | Value | Denominator / Notes |",
        "| --- | --- | --- |",
        (
            f"| Aggregate Extraction Accuracy | {ext['aggregate_accuracy']} | "
            f"{ext['aggregate_correct']} / {ext['aggregate_denominator']} fields |"
        ),
        (
            f"| Missing Field Rate | {ext['missing_field_rate']} | "
            f"{ext['missing_count']} / {ext['missing_denominator']} non-null GT fields |"
        ),
        (
            f"| Hallucinated Field Rate | {ext['hallucinated_field_rate']} | "
            f"{ext['hallucinated_count']} / {ext['hallucinated_denominator']} null GT fields |"
        ),
        (
            f"| Severity Accuracy (Raw AI) | {sev_raw['accuracy']} "
            f"(Macro F1: {sev_raw['macro_f1']}) | n={sev_raw['n']} |"
        ),
        (
            f"| Severity Accuracy (Final Pipeline) | {sev_fin['accuracy']} "
            f"(Macro F1: {sev_fin['macro_f1']}) | n={sev_fin['n']} |"
        ),
        (
            f"| Priority Accuracy (Final Pipeline) | {pri_fin['accuracy']} "
            f"(Macro F1: {pri_fin['macro_f1']}) | n={pri_fin['n']} |"
        ),
        (
            f"| Critical Safety Recall | {saf['critical_recall']} | "
            f"{saf['critical_tp']} / {saf['critical_total']} (FN={saf['critical_false_negatives']}) |"
        ),
        (
            f"| Safety-Rule Interventions (vs Raw AI) | {saf['safety_rule_interventions']} | "
            f"rate={saf['safety_rule_intervention_rate']} |"
        ),
        (
            f"| Fallback-to-Critical Escalations | {saf['fallback_safety_escalations']} | "
            f"rate={saf['fallback_safety_escalation_rate']} |"
        ),
        (
            f"| Rule-Only Safety Baseline | P={rb['precision']} / R={rb['recall']} | "
            f"TP={rb['tp']} FP={rb['fp']} FN={rb['fn']} TN={rb['tn']} |"
        ),
        (
            f"| Manual Review Flag | P={rev['precision']} / R={rev['recall']} / F1={rev.get('f1')} | "
            f"TP={rev['tp']} FP={rev['fp']} FN={rev['fn']} TN={rev['tn']} |"
        ),
        (
            f"| Invalid Output Rate | {rel['invalid_output_rate']} | "
            f"{rel['invalid_output_attempts']} / {rel['total_provider_calls']} calls |"
        ),
        (
            f"| Retry Rate | {rel['retry_rate']} | "
            f"{rel['retry_attempts']} / {rel['total_provider_calls']} calls |"
        ),
        (
            f"| Latency (p50 / p95 / max ms) | {lat['p50']} / {lat['p95']} / {lat['max']} | "
            f"n={lat['n']} |"
        ),
        (
            f"| Total Tokens | {tok['total_tokens']} | "
            f"cases with usage={tok['cases_with_usage_metadata']} |"
        ),
        "",
    ]
    if saf["critical_false_negative_ids"]:
        lines.append(f"**Critical False Negatives:** {', '.join(saf['critical_false_negative_ids'])}")
        lines.append("")
    return "\n".join(lines)


def run_evaluation(
    *,
    mode: str,
    dataset_path: Path,
    split: str,
    max_cases: int | None,
    max_calls: int | None,
    confirm_live: bool,
    min_interval_seconds: float = 0.0,
) -> dict[str, Any]:
    if mode == "live":
        if not confirm_live:
            raise ValueError("Live mode requires explicit --confirm-live flag.")
        if not settings.GROQ_API_KEY:
            raise ValueError("GROQ_API_KEY must be set for live mode.")
        if max_cases is None or max_cases <= 0:
            raise ValueError("Live mode requires a positive --max-cases bound.")
        if max_calls is None or max_calls <= 0:
            raise ValueError("Live mode requires a positive --max-calls provider-call budget.")
        if min_interval_seconds < 0:
            raise ValueError("--min-interval-seconds must be non-negative.")

    all_cases, full_sha, heldout_sha = load_dataset(dataset_path)
    selected = all_cases if split == "all" else [c for c in all_cases if c.split == split]
    if max_cases is not None:
        selected = selected[:max_cases]

    observer = CallObserver(
        remaining_budget=max_calls,
        min_interval_seconds=min_interval_seconds if mode == "live" else 0.0,
    )
    results: list[CaseResult] = []
    budget_exhausted = False
    for case in selected:
        if budget_exhausted:
            results.append(
                CaseResult(
                    id=case.id,
                    split=case.split,
                    category=case.category,
                    succeeded=False,
                    error="Not attempted: evaluation provider-call budget exhausted.",
                    budget_exceeded=True,
                    not_attempted=True,
                    rule_only_safety_hit=contains_safety_keyword(case.raw_input),
                    provider_calls=0,
                    latency_ms=0.0,
                )
            )
            continue
        res = evaluate_case(case, mode=mode, observer=observer)
        results.append(res)
        if res.budget_exceeded:
            budget_exhausted = True
    metrics = compute_metrics(selected, results)

    disclaimer = (
        "Offline fixture run verifies harness logic, validation, and safety safeguards only — "
        "NOT live LLM accuracy."
        if mode == "offline"
        else "Live evaluation against configured Groq models on synthetic data; "
        "not independent pharmaceutical regulatory validation."
    )

    return {
        "mode": mode,
        "disclaimer": disclaimer,
        "dataset_path": str(dataset_path.name),
        "dataset_sha256": full_sha,
        "heldout_sha256": heldout_sha,
        "split": split,
        "extraction_model": settings.GROQ_EXTRACTION_MODEL if mode == "live" else "offline-fixture",
        "reasoning_model": settings.GROQ_REASONING_MODEL if mode == "live" else "offline-fixture",
        "prompt_version": settings.PROMPT_VERSION,
        "dataset_version": (
            "2.1.0"
            if dataset_path.name == "dataset_v2_1.jsonl"
            else ("2.0.0" if dataset_path.name == "dataset_v2.jsonl" else DATASET_VERSION)
        ),
        "run_date_utc": datetime.now(timezone.utc).isoformat() if mode == "live" else "offline-deterministic",
        "config": {
            "max_cases": max_cases,
            "max_calls": max_calls,
            "min_interval_seconds": min_interval_seconds if mode == "live" else 0.0,
            "llm_max_retries": settings.LLM_MAX_RETRIES,
            "temperature": 0.1,
        },
        "metrics": metrics,
        "cases": [r.model_dump(mode="json") for r in results],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate AI complaint extraction and risk pipeline.")
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--split", choices=("all", "dev", "heldout"), default="all")
    parser.add_argument("--max-cases", type=int, default=None)
    parser.add_argument("--max-calls", type=int, default=None)
    parser.add_argument("--min-interval-seconds", type=float, default=0.0)
    parser.add_argument("--confirm-live", action="store_true")
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--output-md", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        report = run_evaluation(
            mode=args.mode,
            dataset_path=args.dataset,
            split=args.split,
            max_cases=args.max_cases,
            max_calls=args.max_calls,
            confirm_live=args.confirm_live,
            min_interval_seconds=args.min_interval_seconds,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    md = render_markdown_summary(report)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(md, encoding="utf-8")

    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
