"""Pydantic contracts for the Phase 4 version-controlled AI evaluation dataset."""

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

SeverityLabel = Literal["Critical", "Major", "Minor"]
PriorityLabel = Literal["High", "Medium", "Low"]
SplitLabel = Literal["dev", "heldout"]

EVALUATED_EXTRACTION_FIELDS = (
    "complaint_source",
    "customer_name",
    "product_name",
    "product_strength_grade",
    "batch_lot_number",
    "manufacturing_date",
    "expiry_date",
    "quantity_affected",
    "complaint_type",
    "complaint_date",
)


class EvalCase(BaseModel):
    id: str = Field(min_length=3, max_length=64)
    split: SplitLabel
    category: str = Field(min_length=2, max_length=64)
    raw_input: str = Field(min_length=1, max_length=20000)
    batch_has_prior_complaints: bool = False
    expected_fields: dict[str, Any]
    expected_severity: SeverityLabel
    expected_priority: PriorityLabel
    expected_safety_escalation: bool
    expected_requires_manual_review: bool
    notes: str = ""


class CaseResult(BaseModel):
    id: str
    split: SplitLabel
    category: str
    succeeded: bool
    error: str | None = None
    budget_exceeded: bool = False
    not_attempted: bool = False
    predicted_fields: dict[str, Any] = Field(default_factory=dict)
    raw_ai_severity: str | None = None
    raw_ai_priority: str | None = None
    final_severity: str | None = None
    final_priority: str | None = None
    rule_only_safety_hit: bool = False
    safety_rule_intervened: bool = False
    fallback_safety_escalation: bool = False
    predicted_requires_manual_review: bool | None = None
    invalid_output_attempts: int = 0
    retry_attempts: int = 0
    provider_calls: int = 0
    latency_ms: float = 0.0
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


def load_dataset(path: Path) -> tuple[list[EvalCase], str, str]:
    """Load and validate JSONL evaluation dataset; returns (cases, full_sha256, heldout_sha256)."""
    raw_bytes = path.read_bytes()
    full_sha = hashlib.sha256(raw_bytes).hexdigest()

    cases: list[EvalCase] = []
    seen_ids: set[str] = set()
    for line_no, line in enumerate(raw_bytes.decode("utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        case = EvalCase.model_validate(json.loads(stripped))
        if case.id in seen_ids:
            raise ValueError(f"Duplicate eval case id '{case.id}' at line {line_no}")
        seen_ids.add(case.id)
        unknown_fields = set(case.expected_fields.keys()) - set(EVALUATED_EXTRACTION_FIELDS)
        if unknown_fields:
            raise ValueError(f"Unknown expected_fields in {case.id}: {sorted(unknown_fields)}")
        cases.append(case)

    heldout_canonical = "\n".join(
        json.dumps(c.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        for c in sorted((c for c in cases if c.split == "heldout"), key=lambda c: c.id)
    ).encode("utf-8")
    heldout_sha = hashlib.sha256(heldout_canonical).hexdigest()
    return cases, full_sha, heldout_sha
