"""
Node: finalize

Assembles the graph's scattered state pieces into the single JSON shape the
API layer (and eventually the frontend form) actually consumes. Nothing
downstream of the graph should need to know about retry_count,
validation_errors, or other internal bookkeeping fields — this node is the
boundary that hides that internal state.
"""

from app.ai.nodes.validate import MIN_CONFIDENCE_THRESHOLD, REQUIRED_FIELDS, _coerce_confidence
from app.ai.state import ComplaintGraphState


def finalize(state: ComplaintGraphState) -> dict:
    fields = state.get("extracted_fields") or {}
    risk = state.get("risk_assessment") or {}
    still_missing = [f for f in REQUIRED_FIELDS if not fields.get(f)]
    extraction_confidence = _coerce_confidence(state.get("extraction_confidence"))
    risk_confidence = _coerce_confidence(risk.get("confidence"))
    extraction_warnings = list(state.get("extraction_warnings") or [])
    risk_review_reasons = list(state.get("risk_review_reasons") or [])

    review_reasons: list[str] = []
    if still_missing:
        review_reasons.append(f"Missing required fields: {', '.join(still_missing)}")
    if extraction_confidence < MIN_CONFIDENCE_THRESHOLD:
        review_reasons.append(
            f"Low extraction confidence ({round(extraction_confidence * 100)}%)"
        )
    if risk_review_reasons:
        review_reasons.append("Risk classification fell back to manual-review defaults")
    elif risk_confidence < MIN_CONFIDENCE_THRESHOLD:
        review_reasons.append(f"Low risk classification confidence ({round(risk_confidence * 100)}%)")
    for warning in extraction_warnings:
        review_reasons.append(f"Extraction warning: {warning}")

    requires_manual_review = bool(review_reasons)

    final_output = {
        "fields": {
            **fields,
            "initial_severity": risk.get("severity"),
            "priority": risk.get("priority"),
        },
        "extraction_confidence": extraction_confidence,
        "risk_confidence": risk_confidence,
        "risk_reasoning": risk.get("reasoning", ""),
        "requires_manual_review": requires_manual_review,
        "review_reasons": review_reasons,
        "missing_required_fields": still_missing,
    }
    return {
        "final_output": final_output,
        "requires_manual_review": requires_manual_review,
        "review_reasons": review_reasons,
    }
