"""Paired baseline-vs-candidate evaluation comparison tool (pure Python).

Compares two JSON reports produced by `evals.run_eval` on the exact same frozen
evaluation dataset split, reporting headline deltas, Wilson 95% confidence
intervals, and paired case-level improvements and regressions (McNemar counts).

Usage (from backend/):
  python -m evals.compare_runs \
    --dataset evals/dataset_v2.jsonl \
    --baseline evals/reports/v2_baseline_3dc427e.json \
    --candidate evals/reports/v2_candidate_phase6.json \
    --output-json evals/reports/v2_comparison.json \
    --output-md evals/reports/v2_comparison.md
"""

import argparse
import json
import math
from pathlib import Path
from typing import Any

from evals.metrics import _values_match
from evals.schema import EVALUATED_EXTRACTION_FIELDS, load_dataset


def wilson_ci_95(successes: int, total: int) -> tuple[float | None, float | None]:
    """Wilson score 95% confidence interval for a binomial proportion."""
    if total <= 0:
        return None, None
    z = 1.959964
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)


def _compute_f1_from_counts(rev: dict[str, Any]) -> float | None:
    tp = int(rev.get("tp", 0))
    fp = int(rev.get("fp", 0))
    fn = int(rev.get("fn", 0))
    denom = 2 * tp + fp + fn
    return round((2.0 * tp) / denom, 4) if denom > 0 else None


def _delta(base: float | int | None, cand: float | int | None) -> float | None:
    if base is None or cand is None:
        return None
    return round(cand - base, 4)


def _paired_counts(base_ok: dict[str, bool], cand_ok: dict[str, bool]) -> dict[str, Any]:
    improved: list[str] = []
    regressed: list[str] = []
    both_correct = 0
    both_wrong = 0
    for cid in sorted(base_ok.keys()):
        b = base_ok[cid]
        c = cand_ok[cid]
        if not b and c:
            improved.append(cid)
        elif b and not c:
            regressed.append(cid)
        elif b and c:
            both_correct += 1
        else:
            both_wrong += 1
    return {
        "both_correct": both_correct,
        "both_wrong": both_wrong,
        "improved_count": len(improved),
        "regressed_count": len(regressed),
        "improved_ids": improved,
        "regressed_ids": regressed,
    }


def compare_reports(
    dataset_path: Path,
    baseline: dict[str, Any],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    if baseline.get("heldout_sha256") != candidate.get("heldout_sha256"):
        raise ValueError("Cannot compare runs with different heldout_sha256 checksums.")
    if baseline.get("split") != candidate.get("split"):
        raise ValueError("Cannot compare runs evaluated on different splits.")
    for field in ("extraction_model", "reasoning_model"):
        if baseline.get(field) and candidate.get(field) and baseline[field] != candidate[field]:
            raise ValueError(f"Cannot compare runs with different {field}: {baseline[field]} vs {candidate[field]}")
    base_temp = (baseline.get("config") or {}).get("temperature")
    cand_temp = (candidate.get("config") or {}).get("temperature")
    if base_temp is not None and cand_temp is not None and base_temp != cand_temp:
        raise ValueError(f"Cannot compare runs with different temperature: {base_temp} vs {cand_temp}")

    cases, _, _ = load_dataset(dataset_path)
    case_map = {c.id: c for c in cases}

    base_cases = {r["id"]: r for r in baseline["cases"]}
    cand_cases = {r["id"]: r for r in candidate["cases"]}
    if set(base_cases.keys()) != set(cand_cases.keys()):
        raise ValueError("Baseline and candidate reports must contain identical case IDs.")

    def _ext_ok(rec: dict[str, Any], gt) -> bool:
        if not rec.get("succeeded"):
            return False
        pred = rec.get("predicted_fields") or {}
        return all(
            _values_match(f, gt.expected_fields[f], pred.get(f))
            for f in EVALUATED_EXTRACTION_FIELDS
            if f in gt.expected_fields
        )

    sev_base = {
        cid: bool(r.get("succeeded") and r.get("final_severity") == case_map[cid].expected_severity)
        for cid, r in base_cases.items()
    }
    sev_cand = {
        cid: bool(r.get("succeeded") and r.get("final_severity") == case_map[cid].expected_severity)
        for cid, r in cand_cases.items()
    }
    pri_base = {
        cid: bool(r.get("succeeded") and r.get("final_priority") == case_map[cid].expected_priority)
        for cid, r in base_cases.items()
    }
    pri_cand = {
        cid: bool(r.get("succeeded") and r.get("final_priority") == case_map[cid].expected_priority)
        for cid, r in cand_cases.items()
    }
    rev_base = {
        cid: bool(
            (bool(r.get("predicted_requires_manual_review")) if r.get("succeeded") else True)
            == case_map[cid].expected_requires_manual_review
        )
        for cid, r in base_cases.items()
    }
    rev_cand = {
        cid: bool(
            (bool(r.get("predicted_requires_manual_review")) if r.get("succeeded") else True)
            == case_map[cid].expected_requires_manual_review
        )
        for cid, r in cand_cases.items()
    }
    ext_base = {cid: _ext_ok(r, case_map[cid]) for cid, r in base_cases.items()}
    ext_cand = {cid: _ext_ok(r, case_map[cid]) for cid, r in cand_cases.items()}

    bm = baseline["metrics"]
    cm = candidate["metrics"]

    headline = {
        "extraction_aggregate_accuracy": (
            bm["extraction"]["aggregate_accuracy"],
            cm["extraction"]["aggregate_accuracy"],
        ),
        "missing_field_rate": (
            bm["extraction"]["missing_field_rate"],
            cm["extraction"]["missing_field_rate"],
        ),
        "hallucinated_field_rate": (
            bm["extraction"]["hallucinated_field_rate"],
            cm["extraction"]["hallucinated_field_rate"],
        ),
        "severity_final_accuracy": (
            bm["classification"]["severity_final_pipeline"]["accuracy"],
            cm["classification"]["severity_final_pipeline"]["accuracy"],
        ),
        "severity_final_macro_f1": (
            bm["classification"]["severity_final_pipeline"]["macro_f1"],
            cm["classification"]["severity_final_pipeline"]["macro_f1"],
        ),
        "priority_final_accuracy": (
            bm["classification"]["priority_final_pipeline"]["accuracy"],
            cm["classification"]["priority_final_pipeline"]["accuracy"],
        ),
        "priority_final_macro_f1": (
            bm["classification"]["priority_final_pipeline"]["macro_f1"],
            cm["classification"]["priority_final_pipeline"]["macro_f1"],
        ),
        "critical_safety_recall": (
            bm["safety"]["critical_recall"],
            cm["safety"]["critical_recall"],
        ),
        "safety_rule_interventions": (
            bm["safety"]["safety_rule_interventions"],
            cm["safety"]["safety_rule_interventions"],
        ),
        "fallback_safety_escalations": (
            bm["safety"].get("fallback_safety_escalations"),
            cm["safety"].get("fallback_safety_escalations"),
        ),
        "manual_review_precision": (
            bm["manual_review"]["precision"],
            cm["manual_review"]["precision"],
        ),
        "manual_review_recall": (
            bm["manual_review"]["recall"],
            cm["manual_review"]["recall"],
        ),
        "manual_review_f1": (
            _compute_f1_from_counts(bm["manual_review"]),
            _compute_f1_from_counts(cm["manual_review"]),
        ),
        "invalid_output_rate": (
            bm["reliability"]["invalid_output_rate"],
            cm["reliability"]["invalid_output_rate"],
        ),
        "retry_rate": (
            bm["reliability"]["retry_rate"],
            cm["reliability"]["retry_rate"],
        ),
        "failure_rate": (
            bm["failure_rate"],
            cm["failure_rate"],
        ),
        "total_tokens": (
            bm["tokens"]["total_tokens"],
            cm["tokens"]["total_tokens"],
        ),
    }

    summary_rows = {
        key: {"baseline": b, "candidate": c, "delta": _delta(b, c)}
        for key, (b, c) in headline.items()
    }

    n = bm["sample_size"]
    confidence_intervals = {
        "baseline_severity_accuracy_95ci": wilson_ci_95(
            bm["classification"]["severity_final_pipeline"]["correct"], n
        ),
        "candidate_severity_accuracy_95ci": wilson_ci_95(
            cm["classification"]["severity_final_pipeline"]["correct"], n
        ),
        "baseline_priority_accuracy_95ci": wilson_ci_95(
            bm["classification"]["priority_final_pipeline"]["correct"], n
        ),
        "candidate_priority_accuracy_95ci": wilson_ci_95(
            cm["classification"]["priority_final_pipeline"]["correct"], n
        ),
    }

    # Format-stratified accuracy check (structured templates vs diversified free-form cases)
    format_groups: dict[str, dict[str, dict[str, int]]] = {}
    for group_name, predicate in (
        ("diversified_freeform", lambda c: "diversified_" in (c.notes or "")),
        ("structured_template", lambda c: "diversified_" not in (c.notes or "")),
    ):
        g_ids = [cid for cid in sorted(base_cases.keys()) if predicate(case_map[cid])]
        if not g_ids:
            continue
        format_groups[group_name] = {
            "n": {"baseline": len(g_ids), "candidate": len(g_ids)},
            "severity_correct": {
                "baseline": sum(sev_base[cid] for cid in g_ids),
                "candidate": sum(sev_cand[cid] for cid in g_ids),
            },
            "priority_correct": {
                "baseline": sum(pri_base[cid] for cid in g_ids),
                "candidate": sum(pri_cand[cid] for cid in g_ids),
            },
            "manual_review_correct": {
                "baseline": sum(rev_base[cid] for cid in g_ids),
                "candidate": sum(rev_cand[cid] for cid in g_ids),
            },
            "exact_extraction": {
                "baseline": sum(ext_base[cid] for cid in g_ids),
                "candidate": sum(ext_cand[cid] for cid in g_ids),
            },
        }

    return {
        "split": baseline["split"],
        "sample_size": n,
        "heldout_sha256": baseline["heldout_sha256"],
        "baseline_prompt_version": baseline.get("prompt_version"),
        "candidate_prompt_version": candidate.get("prompt_version"),
        "headline": summary_rows,
        "confidence_intervals_95": confidence_intervals,
        "paired": {
            "exact_extraction": _paired_counts(ext_base, ext_cand),
            "severity_final": _paired_counts(sev_base, sev_cand),
            "priority_final": _paired_counts(pri_base, pri_cand),
            "manual_review": _paired_counts(rev_base, rev_cand),
        },
        "format_stratified": format_groups,
        "disclaimer": (
            "Synthetic dataset comparison only; wide 95% Wilson intervals reflect small n. "
            "Do not claim regulatory compliance or unsupported statistical significance."
        ),
    }


def render_comparison_markdown(comp: dict[str, Any]) -> str:
    lines = [
        "# Paired Evaluation Comparison",
        "",
        f"> **{comp['disclaimer']}**",
        "",
        f"- **Split / n:** `{comp['split']}` (`n={comp['sample_size']}`)",
        f"- **Held-out SHA-256:** `{comp['heldout_sha256'][:16]}...`",
        f"- **Baseline Prompt:** `{comp['baseline_prompt_version']}`",
        f"- **Candidate Prompt:** `{comp['candidate_prompt_version']}`",
        "",
        "## Headline Metrics",
        "",
        "| Metric | Baseline | Candidate | Delta |",
        "| --- | --- | --- | --- |",
    ]
    for key, row in comp["headline"].items():
        lines.append(f"| `{key}` | {row['baseline']} | {row['candidate']} | {row['delta']} |")

    ci = comp["confidence_intervals_95"]
    lines.extend([
        "",
        "## 95% Wilson Confidence Intervals",
        "",
        (
            f"- Severity Accuracy: baseline `{ci['baseline_severity_accuracy_95ci']}` "
            f"vs candidate `{ci['candidate_severity_accuracy_95ci']}`"
        ),
        (
            f"- Priority Accuracy: baseline `{ci['baseline_priority_accuracy_95ci']}` "
            f"vs candidate `{ci['candidate_priority_accuracy_95ci']}`"
        ),
        "",
        "## Paired Case-Level Changes",
        "",
        "| Dimension | Both Correct | Both Wrong | Improved | Regressed | Improved IDs | Regressed IDs |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ])
    for dim, p in comp["paired"].items():
        imp = ", ".join(p["improved_ids"]) or "-"
        reg = ", ".join(p["regressed_ids"]) or "-"
        lines.append(
            f"| `{dim}` | {p['both_correct']} | {p['both_wrong']} | "
            f"{p['improved_count']} | {p['regressed_count']} | {imp} | {reg} |"
        )
    if comp.get("format_stratified"):
        lines.extend([
            "",
            "## Format-Stratified Breakdown (Structured vs. Diversified)",
            "",
            "| Group | n | Exact Extraction (B → C) | Severity (B → C) | Priority (B → C) | Manual Review (B → C) |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for gname, g in comp["format_stratified"].items():
            gn = g["n"]["baseline"]
            lines.append(
                f"| `{gname}` | {gn} | "
                f"{g['exact_extraction']['baseline']}/{gn} → {g['exact_extraction']['candidate']}/{gn} | "
                f"{g['severity_correct']['baseline']}/{gn} → {g['severity_correct']['candidate']}/{gn} | "
                f"{g['priority_correct']['baseline']}/{gn} → {g['priority_correct']['candidate']}/{gn} | "
                f"{g['manual_review_correct']['baseline']}/{gn} → {g['manual_review_correct']['candidate']}/{gn} |"
            )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare two evaluation JSON reports on the same split.")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--output-md", type=Path, default=None)
    args = parser.parse_args(argv)

    base = json.loads(args.baseline.read_text(encoding="utf-8"))
    cand = json.loads(args.candidate.read_text(encoding="utf-8"))
    comp = compare_reports(args.dataset, base, cand)
    md = render_comparison_markdown(comp)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(comp, indent=2, sort_keys=True), encoding="utf-8")
    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
