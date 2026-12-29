"""
Request/response contracts for the confirmed-complaint API.

ComplaintCreate is intentionally stricter than ExtractedFields (Step above):
by the time a user hits "Save Complaint", product_name/batch/description are
no longer optional — this is where the "AI-assisted, human-verified" model
becomes enforced by the type system rather than just a UI convention.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.complaint import ComplaintStatus, Priority, Severity

ComplaintSort = Literal["newest", "oldest", "severity_desc", "priority_desc"]


class ComplaintBase(BaseModel):
    complaint_source: str | None = Field(default=None, max_length=100)
    customer_name: str | None = Field(default=None, max_length=255)
    complaint_type: str | None = Field(default=None, max_length=100)
    complaint_date: date | None = None
    quantity_affected: float | None = Field(default=None, ge=0, le=99999999.99, allow_inf_nan=False)
    severity: Severity | None = None
    priority: Priority | None = None


class ComplaintCreate(ComplaintBase):
    model_config = ConfigDict(str_strip_whitespace=True)
    product_name: str = Field(min_length=1, max_length=255)
    product_strength_grade: str | None = Field(default=None, max_length=100)
    batch_lot_number: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=20000)
    manufacturing_date: date | None = None
    expiry_date: date | None = None

    # Reference to a server-owned extraction draft created by /complaints/extract.
    # Client-supplied snapshots, model names, and confidence values are ignored.
    extraction_id: str | None = Field(default=None, max_length=36)

    @field_validator("expiry_date")
    @classmethod
    def expiry_after_manufacture(cls, v: date | None, info):
        mfg = info.data.get("manufacturing_date")
        if v and mfg and v < mfg:
            raise ValueError("expiry_date cannot be before manufacturing_date")
        return v


class ComplaintUpdate(ComplaintBase):
    status: ComplaintStatus | None = None


class ComplaintStatusEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    complaint_id: int
    previous_status: str
    new_status: str
    actor_email: str | None = None
    actor_role: str | None = None
    note: str | None = None
    created_at: datetime


class ComplaintTransitionRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    target_status: ComplaintStatus
    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=4000)
    investigation_notes: str | None = Field(default=None, max_length=8000)
    resolution_summary: str | None = Field(default=None, max_length=8000)


class ComplaintSummaryRead(BaseModel):
    total: int
    open_unresolved: int
    pending_triage: int
    under_investigation: int
    resolved: int
    closed: int
    critical: int


class ComplaintRead(ComplaintBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_id: int | None
    product_id: int | None
    product_name: str | None = None
    product_strength_grade: str | None = None
    batch_lot_number: str | None = None
    manufacturing_date: date | None = None
    expiry_date: date | None = None
    description: str | None
    ai_confidence: Decimal | None
    extraction_id: str | None = None
    provenance_source: str | None = None
    ai_model_used: str | None = None
    prompt_version: str | None = None
    status: ComplaintStatus
    version: int = 1
    investigation_notes: str | None = None
    resolution_summary: str | None = None
    resolved_at: datetime | None = None
    closed_at: datetime | None = None
    allowed_transitions: list[ComplaintStatus] = Field(default_factory=list)
    status_history: list[ComplaintStatusEventRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ComplaintListParams(BaseModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)
    q: str | None = Field(default=None, max_length=120)
    severity: Severity | None = None
    priority: Priority | None = None
    status: ComplaintStatus | None = None
    product_id: int | None = None
    sort: ComplaintSort = "newest"
