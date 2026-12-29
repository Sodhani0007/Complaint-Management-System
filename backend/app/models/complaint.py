import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Severity(str, enum.Enum):
    CRITICAL = "Critical"
    MAJOR = "Major"
    MINOR = "Minor"


class Priority(str, enum.Enum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class ComplaintStatus(str, enum.Enum):
    PENDING_TRIAGE = "Pending Triage"
    UNDER_INVESTIGATION = "Under Investigation"
    RESOLVED = "Resolved"
    CLOSED = "Closed"


class Complaint(Base):
    """
    The central record of the system. Deliberately uses Python enums (not
    free-text strings) for severity/priority/status — this is what stops
    "critical", "Critical", "CRITICAL" from silently becoming three different
    values in the DB, which would break every downstream query and chart.
    """

    __tablename__ = "complaints"
    __table_args__ = (
        UniqueConstraint("idempotency_scope", "idempotency_key", name="uq_complaint_idempotency"),
        Index("ix_complaints_batch_id", "batch_id"),
        Index("ix_complaints_product_created_at", "product_id", "created_at"),
        Index("ix_complaints_status", "status"),
        Index("ix_complaints_severity", "severity"),
        Index("ix_complaints_priority", "priority"),
        Index("ix_complaints_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("batches.id"))
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"))

    complaint_source: Mapped[str | None] = mapped_column(String(100))
    customer_name: Mapped[str | None] = mapped_column(String(255))
    complaint_type: Mapped[str | None] = mapped_column(String(100))
    complaint_date: Mapped[date | None] = mapped_column(Date)
    description: Mapped[str | None] = mapped_column(Text)
    quantity_affected: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))

    severity: Mapped[Severity | None] = mapped_column(Enum(Severity, native_enum=False))
    priority: Mapped[Priority | None] = mapped_column(Enum(Priority, native_enum=False))
    ai_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))

    status: Mapped[ComplaintStatus] = mapped_column(
        Enum(ComplaintStatus, native_enum=False), default=ComplaintStatus.PENDING_TRIAGE
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    investigation_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    raw_source_text: Mapped[str | None] = mapped_column(Text)

    idempotency_scope: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    batch: Mapped["Batch"] = relationship(back_populates="complaints")
    product: Mapped["Product"] = relationship()
    documents: Mapped[list["ComplaintDocument"]] = relationship(
        back_populates="complaint", cascade="all, delete-orphan"
    )
    extractions: Mapped[list["AIExtraction"]] = relationship(
        back_populates="complaint", cascade="all, delete-orphan"
    )
    status_events: Mapped[list["ComplaintStatusEvent"]] = relationship(
        back_populates="complaint",
        cascade="all, delete-orphan",
        order_by="ComplaintStatusEvent.id.asc()",
    )
