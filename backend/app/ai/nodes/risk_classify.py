"""
Node: classify_risk

Calls the LLM for severity/priority, then applies a deterministic safety-net
rule ON TOP of the LLM output: if the description contains explicit safety
keywords, severity is force-set to Critical regardless of what the model
returned. This is a deliberate design decision (see architecture doc, Step
11) — an LLM should never be the sole gate on a safety-critical
classification in a regulated domain. The business rule is intentionally
conservative and auditable: only explicit, complete negative statements are
excluded. Ambiguous wording still triggers review; this is not clinical NLP.
"""

import logging
import re

from pydantic import ValidationError

from app.ai.llm_client import LLMError, call_llm_for_json
from app.ai.prompts.risk_prompt import RISK_SYSTEM_PROMPT, build_risk_user_prompt
from app.ai.state import ComplaintGraphState
from app.config import settings
from app.schemas.extraction import RiskAssessmentOutput

logger = logging.getLogger(__name__)

SAFETY_KEYWORDS = [
    "adverse event",
    "allergic reaction",
    "contamination",
    "contaminated",
    "hospitalization",
    "anaphyla",
    "wrong product",
    "mix-up",
    "mix up",
]

# Restrict negation to a small grammar of complete negative statements. Do not
# use a sliding word window: "no improvement after an adverse event" is a risk.
_NEGATED_TERM = (
    r"(?:injur(?:y|ies)|adverse events?|allergic reactions?|contamination|"
    r"hospitalizations?|anaphylaxis|anaphylactic reactions?|wrong products?|mix[- ]ups?)"
)
_EXPLICIT_NEGATION = re.compile(
    rf"(?:^|[.!?;\n])\s*no\s+(?:evidence of\s+)?{_NEGATED_TERM}"
    rf"(?:\s*(?:,\s*(?:(?:and|or)\s+)?|(?:and|or)\s+){_NEGATED_TERM})*"
    r"(?:\s+(?:(?:was|were|has been|have been)\s+)?(?:reported|observed|detected))?"
    r"\s*(?=[.!?;\n]|$)",
    re.IGNORECASE,
)


def contains_safety_keyword(text: str | None) -> bool:
    if not text:
        return False
    cleaned = _EXPLICIT_NEGATION.sub(" ", text).lower()
    return any(kw in cleaned for kw in SAFETY_KEYWORDS)


# Backwards-compatible internal alias for existing imports/tests.
_contains_safety_keyword = contains_safety_keyword


def classify_risk(state: ComplaintGraphState) -> dict:
    fields = state.get("extracted_fields") or {}
    description = fields.get("description") or ""
    raw_input = state.get("raw_input") or ""
    product_context = f"{fields.get('product_name', 'unknown product')} ({fields.get('product_strength_grade', 'n/a')})"

    # NOTE: batch history lookup (prior complaints on this batch) happens in
    # the service layer before the graph is invoked and is passed in via
    # state — kept out of this node so the AI layer has no direct DB access,
    # preserving the layering from the architecture doc (Step 7).
    batch_has_prior_complaints = state.get("batch_has_prior_complaints", False)
    risk_review_reasons: list[str] = []

    try:
        raw_result = call_llm_for_json(
            system_prompt=RISK_SYSTEM_PROMPT,
            user_prompt=build_risk_user_prompt(description, product_context, batch_has_prior_complaints),
            model_name=settings.GROQ_REASONING_MODEL,
        )
        validated = RiskAssessmentOutput.model_validate(raw_result)
        result = validated.model_dump()
    except (LLMError, ValidationError, TypeError, ValueError) as e:
        category = e.category if isinstance(e, LLMError) else "invalid_risk_schema"
        logger.error("risk_classification_fallback | category=%s", category)
        result = {
            "severity": "Major",  # fail toward caution, never toward under-classifying
            "priority": "Medium",
            "confidence": 0.0,
            "reasoning": "AI classification unavailable or invalid — defaulted to Major/Medium pending manual review.",
        }
        risk_review_reasons.append("risk_classification_fallback")

    description_hit = contains_safety_keyword(description)
    source_hit = contains_safety_keyword(raw_input)
    if description_hit or source_hit:
        if description_hit and source_hit:
            origin = "description and original source text"
        elif source_hit:
            origin = "original source text"
        else:
            origin = "description"
        result["severity"] = "Critical"
        result["priority"] = "High"
        result["reasoning"] = (
            f"Escalated to Critical/High by business rule: {origin} contains a safety-relevant keyword. "
            + result.get("reasoning", "")
        )

    return {"risk_assessment": result, "risk_review_reasons": risk_review_reasons}
