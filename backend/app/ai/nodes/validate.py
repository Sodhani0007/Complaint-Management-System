"""
Node: validate_extraction

Checks the extraction against two things: (1) required fields present and
non-null, (2) confidence above a minimum threshold. Does NOT itself decide
where to go next — that's the job of `decide_after_validation`, a separate
routing function registered as a conditional edge in graph.py. Keeping the
node (which mutates state) and the router (which only reads state and
returns a string) separate is a LangGraph convention worth following: nodes
update state, conditional-edge functions decide the next node name.
"""

import math

from app.ai.prompts.extraction_prompt import REQUIRED_FIELDS
from app.ai.state import ComplaintGraphState

MIN_CONFIDENCE_THRESHOLD = 0.5
MAX_RETRIES = 2


def _coerce_confidence(value: object) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(numeric) or numeric < 0.0 or numeric > 1.0:
        return 0.0
    return numeric


def validate_extraction(state: ComplaintGraphState) -> dict:
    fields = state.get("extracted_fields") or {}
    confidence = _coerce_confidence(state.get("extraction_confidence"))
    warnings = list(state.get("extraction_warnings") or [])

    missing = [f for f in REQUIRED_FIELDS if not fields.get(f)]
    low_confidence = confidence < MIN_CONFIDENCE_THRESHOLD

    errors: list[str] = []
    if missing:
        errors.append(f"missing_required_fields: {', '.join(missing)}")
    if low_confidence:
        errors.append(f"low_confidence: {confidence:.2f}")
    errors.extend(warnings)

    return {
        "validation_errors": missing,  # raw field names for targeted retry prompts
        "low_confidence": low_confidence,
        "extraction_confidence": confidence,
        "extraction_warnings": warnings,
        "review_reasons": errors,
        "retry_count": state.get("retry_count", 0) + 1,
    }


def decide_after_validation(state: ComplaintGraphState) -> str:
    """
    Routing logic:
    - if required fields are missing, confidence is below threshold, or
      structured-output warnings occurred AND retries remain -> loop back to
      extract_fields
    - otherwise (valid, or retries exhausted) -> proceed to classify_risk,
      where `requires_manual_review` will flag any remaining gaps or low
      confidence for the human reviewer.
    """
    missing = state.get("validation_errors", [])
    low_confidence = state.get("low_confidence", False)
    warnings = state.get("extraction_warnings", [])
    retry_count = state.get("retry_count", 0)

    if (missing or low_confidence or warnings) and retry_count <= MAX_RETRIES:
        # Never multiply graph retries on top of an extraction node that has
        # already exhausted its per-call retry budget or hit a permanent/budget
        # error. Graph retries are reserved for valid LLM outputs with missing
        # required fields, low confidence, or schema sanitization warnings.
        if any(w == "extraction_llm_failure" or w.startswith("extraction_llm_failure:") for w in warnings):
            return "proceed"
        return "retry"
    return "proceed"
