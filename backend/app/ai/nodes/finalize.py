"""
Node: finalize

Assembles the graph's state into the single JSON shape consumed by the API layer,
combining completeness checks, model confidence, schema warnings, risk fallbacks,
and deterministic ambiguity / prompt-injection review cues.
"""

from app.ai.nodes.validate import (
    MIN_CONFIDENCE_THRESHOLD,
    REQUIRED_FIELDS,
    _coerce_confidence,
    detect_ambiguity_and_adversarial_cues,
    detect_invalid_iso_source_dates,
)
from app.ai.state import ComplaintGraphState

_CUE_LABELS = {
    "prompt_injection_detected": "Possible prompt-injection instructions detected in source text",
    "ambiguous_safety_evidence": "Uncertain or hedged safety wording requires human review",
    "vague_description": "Complaint description is vague or lacks concrete defect details",
}


def finalize(state: ComplaintGraphState) -> dict:
    fields = state.get("extracted_fields") or {}
    risk = state.get("risk_assessment") or {}
    raw_input = state.get("raw_input") or ""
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
    for cue in detect_ambiguity_and_adversarial_cues(raw_input, fields.get("description")):
        review_reasons.append(_CUE_LABELS.get(cue, cue))
    if not any(w.startswith("invalid_date:") for w in extraction_warnings):
        invalid_source_dates = detect_invalid_iso_source_dates(raw_input)
        if invalid_source_dates:
            review_reasons.append(
                f"Invalid calendar date explicitly present in source text: {', '.join(invalid_source_dates)}"
            )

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
