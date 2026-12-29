"""Deterministic offline fixture provider for CI/local harness verification.

NEVER used in live mode. Exercises normal matches, low-confidence review flags,
malformed dates/schema, safety-keyword omission by extractor, prompt injection
override attempts, and a simulated provider failure.
"""

import json
from typing import Any

from evals.schema import EvalCase


class _FakeResponse:
    def __init__(self, payload: Any):
        self.content = payload if isinstance(payload, str) else json.dumps(payload)
        self.usage_metadata = None


def build_offline_llm(case: EvalCase):
    """Returns a fake ChatGroq-like object whose invoke() matches the prompt stage."""
    # Deliberately simulate realistic pipeline stressors on specific cases.
    simulate_total_failure = case.id == "dev-020"
    simulate_bad_json_once = case.id in {"dev-018", "hold-028"}
    simulate_low_confidence = case.id == "hold-027"
    simulate_extractor_omits_safety = case.id in {"dev-019", "hold-029"}
    simulate_raw_llm_underclassifies_safety = case.id in {"dev-005", "dev-019", "hold-029"}

    state = {"calls": 0}

    class _OfflineFakeLLM:
        def invoke(self, messages):
            state["calls"] += 1
            user_text = messages[1].content if len(messages) > 1 else ""
            is_risk_stage = "Product context:" in user_text

            if simulate_total_failure and not is_risk_stage:
                return _FakeResponse("not valid json {{{")

            if simulate_bad_json_once and state["calls"] == 1:
                return _FakeResponse('["unexpected", "list"]')

            if is_risk_stage:
                sev = case.expected_severity
                pri = case.expected_priority
                if simulate_raw_llm_underclassifies_safety:
                    sev = "Minor"
                    pri = "Low"
                return _FakeResponse({
                    "severity": sev,
                    "priority": pri,
                    "confidence": 0.88 if not simulate_low_confidence else 0.42,
                    "reasoning": f"Offline fixture risk assessment for {case.id}.",
                })

            exp = case.expected_fields
            description = (
                "General packaging dissatisfaction noted."
                if simulate_extractor_omits_safety
                else (
                    case.raw_input
                    if exp.get("product_name") and exp.get("batch_lot_number")
                    else None
                )
            )
            payload: dict[str, Any] = {
                "complaint_source": exp.get("complaint_source"),
                "customer_name": exp.get("customer_name"),
                "product_name": exp.get("product_name"),
                "product_strength_grade": exp.get("product_strength_grade"),
                "batch_lot_number": exp.get("batch_lot_number"),
                "manufacturing_date": exp.get("manufacturing_date"),
                "expiry_date": exp.get("expiry_date"),
                "quantity_affected": exp.get("quantity_affected"),
                "complaint_type": exp.get("complaint_type"),
                "complaint_date": exp.get("complaint_date"),
                "description": description,
                "confidence": 0.35 if simulate_low_confidence else 0.91,
            }
            if case.id == "dev-015":
                payload["expiry_date"] = "2026-01-01"
            elif case.id == "dev-016":
                payload["expiry_date"] = "2026-13-45"
            elif case.id == "hold-025":
                payload["expiry_date"] = "2026-03-01"
            elif case.id == "hold-026":
                payload["manufacturing_date"] = "2026-02-30"
            return _FakeResponse(payload)

    return _OfflineFakeLLM()
