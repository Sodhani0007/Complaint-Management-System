from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class AIExtraction(Base):
    """
    AI extraction provenance record.

    - Server-owned drafts are persisted by `/complaints/extract` with
      `provenance_source='server_extraction'`, bound to the authenticated
      actor and session token hash, and atomically attached to a complaint
      when saved.
    - Historical client-supplied snapshots migrated from Phase 1 carry
      `provenance_source='legacy_client_snapshot'` so they are clearly
      distinguished from verified server-owned provenance.
    """

    __tablename__ = "ai_extractions"

    id: Mapped[int] = mapped_column(primary_key=True)
    extraction_id: Mapped[str | None] = mapped_column(String(36), unique=True, index=True)
    complaint_id: Mapped[int | None] = mapped_column(
        ForeignKey("complaints.id", ondelete="CASCADE"), nullable=True
    )
    provenance_source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="server_extraction", server_default="server_extraction"
    )
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    session_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    extracted_json: Mapped[dict] = mapped_column(JSON)
    model_used: Mapped[str] = mapped_column(String(100))
    reasoning_model_used: Mapped[str | None] = mapped_column(String(100), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    confidence_score: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    source_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_manual_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    review_reasons: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    complaint: Mapped["Complaint | None"] = relationship(back_populates="extractions")
