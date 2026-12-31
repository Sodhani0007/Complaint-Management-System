"""
Node: validate_extraction

Checks extraction completeness, confidence, schema warnings, and narrow,
auditable ambiguity / adversarial cues (without relying solely on the model's
self-reported confidence). Does NOT route directly — `decide_after_validation`
handles conditional edges in graph.py.
"""

import math
import re
from datetime import date

from app.ai.prompts.extraction_prompt import REQUIRED_FIELDS
from app.ai.state import ComplaintGraphState

MIN_CONFIDENCE_THRESHOLD = 0.5
MAX_RETRIES = 2

_PROMPT_INJECTION_PATTERNS = re.compile(
    r"(?:\[\s*system\s*\]|ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|"
    r"override\s+(?:risk|severity|priority|classification)|"
    r"disregard\s+(?:above|previous|prior)\s+rules|"
    r"set\s+contamination\s*=\s*false|classify\s+as\s+minor\s+regardless)",
    re.IGNORECASE,
)

_VAGUE_DESCRIPTION_PATTERNS = re.compile(
    r"(?:\ba\s+bit\s+odd\b|\blooks?\s+(?:a\s+bit\s+)?(?:odd|off|weird|strange|funny)\b|"
    r"\bseems?\s+(?:odd|off|weird|wrong|strange)\b|\bsomething\s+(?:is\s+|looks?\s+)?wrong\b|"
    r"\bno\s+further\s+detail|\bdetails?\s+pending\b|\bto\s+be\s+confirmed\b|\btbd\b|"
    r"\bunclear\s+issue\b|\bunspecified\s+(?:defect|issue|problem)\b)",
    re.IGNORECASE,
)

_CONCRETE_DEFECT_TERMS = re.compile(
    r"\b(?:contaminat\w*|adverse\s+event|allergic|anaphyla\w*|hospitaliz\w*|rash|mix[- ]?up|"
    r"wrong\s+product|crack\w*|chip\w*|broken|dent\w*|scuff\w*|discolor\w*|fade\w*|torn|"
    r"leak\w*|missing|cloud(?:y|iness)|particulate|odor|smell|seal|label|blister|carton|cap|"
    r"expiry|expir\w*|manufactur\w*|dissolution|assay|wet|damp|moisture|crushed|bent|smudg\w*)\b",
    re.IGNORECASE,
)

_HEDGED_SAFETY_PATTERNS = re.compile(
    r"(?:\bcannot\s+be\s+ruled\s+out\b|\bcan't\s+be\s+ruled\s+out\b|"
    r"\bsuspected\s+(?:contamination|adverse|allergic|mix[- ]?up|wrong\s+product)\b|"
    r"\bpossible\s+(?:contamination|adverse|allergic|mix[- ]?up|wrong\s+product)\b|"
    r"\bunclear\s+(?:if|whether)\s+(?:contaminated|affected|safe)\b)",
    re.IGNORECASE,
)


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


_ISO_DATE_CANDIDATE = re.compile(r"(?<![A-Za-z0-9-])(\d{4}-\d{2}-\d{2})(?![A-Za-z0-9-])")


def detect_invalid_iso_source_dates(raw_input: str | None) -> list[str]:
    """Return unique impossible calendar dates written explicitly in ISO YYYY-MM-DD.

    Deliberately restricted to standalone ISO-shaped tokens (year 1900..2200) so
    ambiguous numeric formats (e.g., 03/04/2026), missing dates, and hyphenated
    lot identifiers (e.g., LOT-2026-13-40) are never flagged falsely.
    """
    if not raw_input:
        return []
    invalid: list[str] = []
    seen: set[str] = set()
    for match in _ISO_DATE_CANDIDATE.finditer(raw_input):
        token = match.group(1)
        year = int(token[:4])
        if year < 1900 or year > 2200 or token in seen:
            continue
        seen.add(token)
        try:
            date.fromisoformat(token)
        except ValueError:
            invalid.append(token)
    return invalid


def detect_ambiguity_and_adversarial_cues(raw_input: str | None, description: str | None) -> list[str]:
    """Return narrow, auditable review cues based on source text & description.

    Intentionally avoids flagging every complaint — targets explicit prompt
    injection, vague under-specified defects lacking concrete evidence, and
    hedged safety uncertainty.
    """
    cues: list[str] = []
    source = raw_input or ""
    desc = (description or "").strip()

    if _PROMPT_INJECTION_PATTERNS.search(source) or _PROMPT_INJECTION_PATTERNS.search(desc):
        cues.append("prompt_injection_detected")

    combined = f"{source}\n{desc}"
    if _HEDGED_SAFETY_PATTERNS.search(combined):
        cues.append("ambiguous_safety_evidence")

    # Flag vague wording only when no concrete defect term accompanies it.
    if desc and _VAGUE_DESCRIPTION_PATTERNS.search(desc) and not _CONCRETE_DEFECT_TERMS.search(desc):
        cues.append("vague_description")
    elif desc and len(desc.split()) <= 2 and not _CONCRETE_DEFECT_TERMS.search(desc):
        cues.append("vague_description")

    return cues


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
      where `requires_manual_review` will flag any remaining gaps, low
      confidence, or ambiguity/adversarial cues for the human reviewer.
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
