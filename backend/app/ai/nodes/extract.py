"""
Node: extract_fields

Calls the LLM to pull structured fields out of raw_input. On the first call
uses the standard prompt; if this is a retry pass (retry_count > 0), it uses
the targeted retry prompt instead, built from the missing fields the
previous validate_extraction pass found. This is the node that actually
implements the "retry loop" described in the architecture doc — the routing
decision itself lives in validate_extraction's conditional edge, not here.
"""

import logging

from app.ai.llm_client import LLMError, call_llm_for_json
from app.ai.prompts.extraction_prompt import (
    EXTRACTION_SYSTEM_PROMPT,
    build_extraction_retry_prompt,
    build_extraction_user_prompt,
)
from app.ai.state import ComplaintGraphState
from app.config import settings
from app.schemas.extraction import validate_extracted_payload

logger = logging.getLogger(__name__)


def extract_fields(state: ComplaintGraphState) -> dict:
    raw_input = state["raw_input"]
    retry_count = state.get("retry_count", 0)
    validation_errors = state.get("validation_errors", [])
    extraction_warnings = state.get("extraction_warnings", [])
    low_confidence = state.get("low_confidence", False)

    retry_targets = list(validation_errors)
    if not retry_targets and extraction_warnings:
        retry_targets = list(extraction_warnings)
    if not retry_targets and low_confidence:
        retry_targets = ["low confidence — verify all extracted fields against the source document"]

    if retry_count > 0 and retry_targets:
        user_prompt = build_extraction_retry_prompt(raw_input, retry_targets)
    else:
        user_prompt = build_extraction_user_prompt(raw_input)

    try:
        result = call_llm_for_json(
            system_prompt=EXTRACTION_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model_name=settings.GROQ_EXTRACTION_MODEL,
        )
    except LLMError as e:
        # Provider failure, permanent error, malformed JSON, or workflow budget
        # exhaustion — return an empty extraction with zero confidence so the
        # graph routes to manual review gracefully (and still runs the
        # deterministic safety keyword check on raw_input). Eval budget
        # exhaustion (LLMBudgetExceededError) is intentionally NOT caught here.
        logger.error("extraction_llm_fallback | category=%s", e.category)
        return {
            "extracted_fields": {},
            "extraction_confidence": 0.0,
            "extraction_warnings": ["extraction_llm_failure", f"error_category:{e.category}"],
        }

    sanitized_fields, confidence, warnings = validate_extracted_payload(result)
    if warnings:
        logger.warning(f"Extraction output required sanitization: {warnings}")

    return {
        "extracted_fields": sanitized_fields,
        "extraction_confidence": confidence,
        "extraction_warnings": warnings,
    }
