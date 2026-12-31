"""
Schemas for the AI extraction flow — what the LLM must return, and what the
API returns to the frontend before anything is saved to the DB.

Why these are separate from schemas/complaint.py: an extraction result is
provisional (unconfirmed, AI-generated, possibly wrong) while a Complaint is
confirmed data. Mixing them would blur "AI said" and "human confirmed",
which is the exact distinction the whole product is built around.
"""

import math
import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

_BATCH_HYPHEN_SPACES = re.compile(r"\s*-\s*")
_TRAILING_PUNCT = ".;,:"

_STRING_FIELDS = (
    "complaint_source",
    "customer_name",
    "product_name",
    "product_strength_grade",
    "batch_lot_number",
    "complaint_type",
    "description",
    "initial_severity",
    "priority",
)
_DATE_FIELDS = ("manufacturing_date", "expiry_date", "complaint_date")
_ALLOWED_EXTRACTION_KEYS = set(_STRING_FIELDS) | set(_DATE_FIELDS) | {"quantity_affected"}


class ExtractedFields(BaseModel):
    """
    Mirrors the LLM's required JSON schema (see ai/prompts/extraction_prompt.py).
    Every field is optional at this layer on purpose — the LLM may legitimately
    not find a value, and we'd rather surface `null` to the reviewer than have
    a validation error hide the whole extraction.
    """

    complaint_source: str | None = None
    customer_name: str | None = None
    product_name: str | None = None
    product_strength_grade: str | None = None
    batch_lot_number: str | None = None
    manufacturing_date: date | None = None
    expiry_date: date | None = None
    quantity_affected: float | None = None
    complaint_type: str | None = None
    complaint_date: date | None = None
    description: str | None = None
    initial_severity: str | None = None
    priority: str | None = None

    @field_validator("expiry_date")
    @classmethod
    def expiry_after_manufacture(cls, v: date | None, info):
        mfg = info.data.get("manufacturing_date")
        if v and mfg and v < mfg:
            raise ValueError("expiry_date cannot be before manufacturing_date")
        return v


class RiskAssessmentOutput(BaseModel):
    severity: Literal["Critical", "Major", "Minor"]
    priority: Literal["High", "Medium", "Low"]
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    reasoning: str = Field(min_length=1, max_length=2000)

    @field_validator("severity", "priority", mode="before")
    @classmethod
    def normalize_enum_label(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().title()
        return v

    @field_validator("confidence", mode="before")
    @classmethod
    def reject_bool_confidence(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("confidence must be a number, not a boolean")
        return v

    @field_validator("reasoning", mode="before")
    @classmethod
    def strip_reasoning(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip()
        return v


def validate_extracted_payload(raw: dict[str, Any]) -> tuple[dict[str, Any], float, list[str]]:
    """Validate and sanitize a raw LLM extraction JSON object.

    Malformed fields are nulled out and recorded as warnings rather than
    crashing the extraction pipeline, so the record routes to manual review.
    """
    warnings: list[str] = []
    if not isinstance(raw, dict):
        return {}, 0.0, ["invalid_extraction_shape"]

    raw_confidence = raw.get("confidence", 0.0)
    confidence = 0.0
    if isinstance(raw_confidence, bool) or raw_confidence is None:
        warnings.append("invalid_confidence")
    else:
        try:
            numeric_conf = float(raw_confidence)
            if math.isfinite(numeric_conf) and 0.0 <= numeric_conf <= 1.0:
                confidence = numeric_conf
            else:
                warnings.append("invalid_confidence")
        except (TypeError, ValueError):
            warnings.append("invalid_confidence")

    sanitized: dict[str, Any] = {}
    unexpected_keys = sorted(set(raw.keys()) - _ALLOWED_EXTRACTION_KEYS - {"confidence"})
    if unexpected_keys:
        warnings.append(f"unexpected_fields_ignored: {', '.join(unexpected_keys)}")

    for key in _STRING_FIELDS:
        if key not in raw or raw[key] is None:
            sanitized[key] = None
            continue
        value = raw[key]
        if isinstance(value, str):
            cleaned = " ".join(value.strip().split())
            # Safe canonical normalizations only (applied identically across eval runs):
            # strip trailing sentence punctuation on channel/batch labels and collapse
            # OCR-introduced whitespace around hyphens inside batch/lot identifiers.
            if key == "complaint_source":
                cleaned = cleaned.rstrip(_TRAILING_PUNCT).strip()
            elif key == "batch_lot_number":
                cleaned = _BATCH_HYPHEN_SPACES.sub("-", cleaned).rstrip(_TRAILING_PUNCT).strip()
            sanitized[key] = cleaned or None
        else:
            sanitized[key] = None
            warnings.append(f"invalid_type:{key}")

    for key in _DATE_FIELDS:
        if key not in raw or raw[key] is None or raw[key] == "":
            sanitized[key] = None
            continue
        value = raw[key]
        if isinstance(value, date):
            sanitized[key] = value
            continue
        if isinstance(value, str):
            try:
                sanitized[key] = date.fromisoformat(value.strip())
                continue
            except ValueError:
                pass
        sanitized[key] = None
        warnings.append(f"invalid_date:{key}")

    mfg = sanitized.get("manufacturing_date")
    exp = sanitized.get("expiry_date")
    if mfg and exp and exp < mfg:
        sanitized["expiry_date"] = None
        warnings.append("invalid_date_range:expiry_before_manufacturing")

    qty = raw.get("quantity_affected")
    if qty is None or qty == "":
        sanitized["quantity_affected"] = None
    elif isinstance(qty, bool):
        sanitized["quantity_affected"] = None
        warnings.append("invalid_quantity:quantity_affected")
    else:
        try:
            numeric_qty = float(qty)
            if math.isfinite(numeric_qty) and numeric_qty >= 0:
                sanitized["quantity_affected"] = numeric_qty
            else:
                sanitized["quantity_affected"] = None
                warnings.append("invalid_quantity:quantity_affected")
        except (TypeError, ValueError):
            sanitized["quantity_affected"] = None
            warnings.append("invalid_quantity:quantity_affected")

    return sanitized, confidence, warnings


class ExtractionResponse(BaseModel):
    extraction_id: str
    fields: ExtractedFields
    confidence_score: float = Field(ge=0.0, le=1.0)
    model_used: str
    prompt_version: str | None = None
    missing_required_fields: list[str] = []
    requires_manual_review: bool = False
    review_reasons: list[str] = []


class ExtractionRequest(BaseModel):
    """Used only for the text-paste path; file uploads go through FastAPI's
    UploadFile, not JSON, so this schema doesn't cover that branch."""

    text: str = Field(min_length=1, max_length=20000)
