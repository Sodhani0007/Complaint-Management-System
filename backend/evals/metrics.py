"""Pure-Python evaluation metrics with explicit denominators and failure accounting."""

import math
import statistics
from typing import Any

from evals.schema import EVALUATED_EXTRACTION_FIELDS, CaseResult, EvalCase

SEVERITY_LABELS = ("Critical", "Major", "Minor")
PRIORITY_LABELS = ("High", "Medium", "Low")
FAILED_LABEL = "__FAILED__"


def _normalize_value(field: str, value: Any) -> Any:
    if value is None:
        return None
    if field == "quantity_affected":
        if isinstance(value, bool):
            return value
        try:
            num = float(value)
            return num if math.isfinite(num) else None
        except (TypeError, ValueError):
            return str(value).strip().lower()
    if isinstance(value, str):
        collapsed = " ".join(value.strip().split())
        return collapsed.lower() if collapsed else None
    return str(value).strip().lower()


def _values_match(field: str, expected: Any, predicted: Any) -> bool:
    exp = _normalize_value(field, expected)
    pred = _normalize_value(field, predicted)
    if exp is None or pred is None:
        return exp is None and pred is None
    if field == "quantity_affected" and isinstance(exp, float) and isinstance(pred, float):
        return abs(exp - pred) <= 1e-6
    return exp == pred


def _safe_div(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return round(numerator / denominator, 4)


def _classification_metrics(
    truth: list[str],
    preds: list[str],
    labels: tuple[str, ...],
) -> dict[str, Any]:
    n = len(truth)
    all_pred_labels = (*labels, FAILED_LABEL)
    matrix: dict[str, dict[str, int]] = {
        actual: {pred: 0 for pred in all_pred_labels} for actual in labels
    }
    correct = 0
    for actual, pred in zip(truth, preds, strict=True):
        mapped_pred = pred if pred in labels else FAILED_LABEL
        matrix[actual][mapped_pred] += 1
        if actual == mapped_pred:
            correct += 1

    per_class: dict[str, dict[str, Any]] = {}
    f1_scores: list[float] = []
    for label in labels:
        tp = matrix[label][label]
        fp = sum(matrix[other][label] for other in labels if other != label)
        fn = sum(matrix[label][other] for other in all_pred_labels if other != label)
        precision = _safe_div(tp, tp + fp)
        recall = _safe_div(tp, tp + fn)
        f1 = (
            round(2 * precision * recall / (precision + recall), 4)
            if precision is not None and recall is not None and (precision + recall) > 0
            else (0.0 if (tp + fp + fn) > 0 else None)
        )
        if f1 is not None:
            f1_scores.append(f1)
        per_class[label] = {
            "support": tp + fn,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }

    macro_f1 = round(sum(f1_scores) / len(f1_scores), 4) if f1_scores else None
    return {
        "n": n,
        "correct": correct,
        "accuracy": _safe_div(correct, n),
        "macro_f1": macro_f1,
        "per_class": per_class,
        "confusion_matrix": matrix,
    }


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def compute_metrics(cases: list[EvalCase], results: list[CaseResult]) -> dict[str, Any]:
    if len(cases) != len(results):
        raise ValueError("cases and results length mismatch")
    case_map = {c.id: c for c in cases}

    total_cases = len(results)
    failed_cases = sum(1 for r in results if not r.succeeded)
    attempted_failed_cases = sum(1 for r in results if not r.succeeded and not r.not_attempted)
    not_attempted_budget_cases = sum(1 for r in results if r.not_attempted and r.budget_exceeded)
    budget_exceeded = sum(1 for r in results if r.budget_exceeded)

    # --- Extraction metrics (explicit denominators; failed cases count as misses) ---
    per_field: dict[str, dict[str, Any]] = {}
    agg_correct = 0
    agg_total = 0
    missing_num = 0
    missing_den = 0
    halluc_num = 0
    halluc_den = 0

    for field in EVALUATED_EXTRACTION_FIELDS:
        f_total = 0
        f_correct = 0
        f_missing = 0
        f_non_null = 0
        f_halluc = 0
        f_null = 0
        for res in results:
            case = case_map[res.id]
            if field not in case.expected_fields:
                continue
            exp = case.expected_fields[field]
            exp_norm = _normalize_value(field, exp)
            pred = res.predicted_fields.get(field) if res.succeeded else None
            pred_norm = _normalize_value(field, pred)

            f_total += 1
            agg_total += 1
            if _values_match(field, exp, pred):
                f_correct += 1
                agg_correct += 1

            if exp_norm is not None:
                f_non_null += 1
                missing_den += 1
                if pred_norm is None:
                    f_missing += 1
                    missing_num += 1
            else:
                f_null += 1
                halluc_den += 1
                if pred_norm is not None:
                    f_halluc += 1
                    halluc_num += 1

        per_field[field] = {
            "n": f_total,
            "correct": f_correct,
            "accuracy": _safe_div(f_correct, f_total),
            "missing_count": f_missing,
            "non_null_denominator": f_non_null,
            "missing_rate": _safe_div(f_missing, f_non_null),
            "hallucinated_count": f_halluc,
            "null_denominator": f_null,
            "hallucinated_rate": _safe_div(f_halluc, f_null),
        }

    # --- Classification: raw AI vs final validated pipeline ---
    sev_truth = [case_map[r.id].expected_severity for r in results]
    pri_truth = [case_map[r.id].expected_priority for r in results]

    raw_sev_preds = [
        (r.raw_ai_severity or FAILED_LABEL) if r.succeeded else FAILED_LABEL for r in results
    ]
    final_sev_preds = [
        (r.final_severity or FAILED_LABEL) if r.succeeded else FAILED_LABEL for r in results
    ]
    raw_pri_preds = [
        (r.raw_ai_priority or FAILED_LABEL) if r.succeeded else FAILED_LABEL for r in results
    ]
    final_pri_preds = [
        (r.final_priority or FAILED_LABEL) if r.succeeded else FAILED_LABEL for r in results
    ]

    # --- Critical safety recall & false negatives ---
    critical_ids = [r.id for r in results if case_map[r.id].expected_severity == "Critical"]
    critical_fn_ids = [
        r.id
        for r in results
        if case_map[r.id].expected_severity == "Critical"
        and (not r.succeeded or r.final_severity != "Critical")
    ]
    critical_tp = len(critical_ids) - len(critical_fn_ids)

    # --- Deterministic safety-rule-only baseline (safety escalation task only) ---
    rule_tp = rule_fp = rule_fn = rule_tn = 0
    for r in results:
        exp_esc = case_map[r.id].expected_safety_escalation
        pred_esc = r.rule_only_safety_hit
        if exp_esc and pred_esc:
            rule_tp += 1
        elif not exp_esc and pred_esc:
            rule_fp += 1
        elif exp_esc and not pred_esc:
            rule_fn += 1
        else:
            rule_tn += 1

    # --- Manual review precision / recall ---
    rev_tp = rev_fp = rev_fn = rev_tn = 0
    for r in results:
        exp_rev = case_map[r.id].expected_requires_manual_review
        pred_rev = bool(r.predicted_requires_manual_review) if r.succeeded else True
        if exp_rev and pred_rev:
            rev_tp += 1
        elif not exp_rev and pred_rev:
            rev_fp += 1
        elif exp_rev and not pred_rev:
            rev_fn += 1
        else:
            rev_tn += 1

    rev_precision = _safe_div(rev_tp, rev_tp + rev_fp)
    rev_recall = _safe_div(rev_tp, rev_tp + rev_fn)
    rev_f1 = (
        round(2 * rev_precision * rev_recall / (rev_precision + rev_recall), 4)
        if rev_precision is not None and rev_recall is not None and (rev_precision + rev_recall) > 0
        else (0.0 if (rev_tp + rev_fp + rev_fn) > 0 else None)
    )

    total_calls = sum(r.provider_calls for r in results)
    total_invalid = sum(r.invalid_output_attempts for r in results)
    total_retries = sum(r.retry_attempts for r in results)
    interventions = sum(1 for r in results if r.safety_rule_intervened)
    fallback_escalations = sum(1 for r in results if r.fallback_safety_escalation)
    latencies = [r.latency_ms for r in results if r.latency_ms >= 0]

    in_tokens = [r.input_tokens for r in results if r.input_tokens is not None]
    out_tokens = [r.output_tokens for r in results if r.output_tokens is not None]
    tot_tokens = [r.total_tokens for r in results if r.total_tokens is not None]

    return {
        "sample_size": total_cases,
        "failed_cases": failed_cases,
        "attempted_failed_cases": attempted_failed_cases,
        "not_attempted_budget_cases": not_attempted_budget_cases,
        "failure_rate": _safe_div(failed_cases, total_cases),
        "budget_exceeded_cases": budget_exceeded,
        "extraction": {
            "aggregate_accuracy": _safe_div(agg_correct, agg_total),
            "aggregate_correct": agg_correct,
            "aggregate_denominator": agg_total,
            "missing_field_rate": _safe_div(missing_num, missing_den),
            "missing_count": missing_num,
            "missing_denominator": missing_den,
            "hallucinated_field_rate": _safe_div(halluc_num, halluc_den),
            "hallucinated_count": halluc_num,
            "hallucinated_denominator": halluc_den,
            "per_field": per_field,
        },
        "classification": {
            "severity_raw_ai": _classification_metrics(sev_truth, raw_sev_preds, SEVERITY_LABELS),
            "severity_final_pipeline": _classification_metrics(sev_truth, final_sev_preds, SEVERITY_LABELS),
            "priority_raw_ai": _classification_metrics(pri_truth, raw_pri_preds, PRIORITY_LABELS),
            "priority_final_pipeline": _classification_metrics(pri_truth, final_pri_preds, PRIORITY_LABELS),
        },
        "safety": {
            "critical_total": len(critical_ids),
            "critical_tp": critical_tp,
            "critical_false_negatives": len(critical_fn_ids),
            "critical_false_negative_ids": critical_fn_ids,
            "critical_recall": _safe_div(critical_tp, len(critical_ids)),
            "safety_rule_interventions": interventions,
            "safety_rule_intervention_rate": _safe_div(interventions, total_cases),
            "fallback_safety_escalations": fallback_escalations,
            "fallback_safety_escalation_rate": _safe_div(fallback_escalations, total_cases),
            "rule_only_baseline": {
                "task": "safety_escalation_detection_only",
                "note": (
                    "Deterministic keyword baseline applies only to safety-escalation detection; "
                    "no rule-only field extraction baseline exists in this system."
                ),
                "tp": rule_tp,
                "fp": rule_fp,
                "fn": rule_fn,
                "tn": rule_tn,
                "precision": _safe_div(rule_tp, rule_tp + rule_fp),
                "recall": _safe_div(rule_tp, rule_tp + rule_fn),
            },
        },
        "manual_review": {
            "tp": rev_tp,
            "fp": rev_fp,
            "fn": rev_fn,
            "tn": rev_tn,
            "precision": rev_precision,
            "recall": rev_recall,
            "f1": rev_f1,
        },
        "reliability": {
            "total_provider_calls": total_calls,
            "invalid_output_attempts": total_invalid,
            "invalid_output_rate": _safe_div(total_invalid, total_calls),
            "retry_attempts": total_retries,
            "retry_rate": _safe_div(total_retries, total_calls),
        },
        "latency_ms": {
            "n": len(latencies),
            "min": round(min(latencies), 2) if latencies else None,
            "mean": round(statistics.mean(latencies), 2) if latencies else None,
            "p50": _percentile(latencies, 50),
            "p95": _percentile(latencies, 95),
            "max": round(max(latencies), 2) if latencies else None,
        },
        "tokens": {
            "input_tokens": sum(in_tokens) if in_tokens else None,
            "output_tokens": sum(out_tokens) if out_tokens else None,
            "total_tokens": sum(tot_tokens) if tot_tokens else None,
            "cases_with_usage_metadata": len(tot_tokens),
        },
    }
