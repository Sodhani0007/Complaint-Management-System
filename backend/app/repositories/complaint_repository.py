"""
Repository layer: SQLAlchemy queries only. No business rules live here —
e.g. "does this batch have prior complaints" is a query this repository
answers, but "should that escalate priority" is a decision made in
services/complaint_service.py. This split is what makes the service layer
unit-testable with a mocked repository.
"""

from datetime import datetime

from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.exceptions import ExtractionAlreadyUsedError, InvalidBatchReferenceError, StatusConflictError
from app.models.ai_extraction import AIExtraction
from app.models.batch import Batch
from app.models.complaint import Complaint, ComplaintStatus, Priority, Severity
from app.models.complaint_status_event import ComplaintStatusEvent
from app.models.product import Product, normalize_identity_part


class ComplaintRepository:
    def __init__(self, db: Session):
        self.db = db

    # --- products / batches ---

    def get_or_create_product(self, name: str, strength_grade: str | None) -> Product:
        clean_name = " ".join(name.strip().split())
        clean_strength = " ".join(strength_grade.strip().split()) if strength_grade and strength_grade.strip() else None
        norm_name = normalize_identity_part(clean_name)
        norm_strength = normalize_identity_part(clean_strength)

        stmt = select(Product).where(
            Product.normalized_name == norm_name,
            Product.normalized_strength == norm_strength,
        )
        product = self.db.execute(stmt).scalar_one_or_none()
        if product:
            return product

        try:
            with self.db.begin_nested():
                product = Product(
                    name=clean_name,
                    strength_grade=clean_strength,
                    normalized_name=norm_name,
                    normalized_strength=norm_strength,
                )
                self.db.add(product)
                self.db.flush()
            return product
        except IntegrityError:
            existing = self.db.execute(stmt).scalar_one_or_none()
            if existing is not None:
                return existing
            raise

    def get_or_create_batch(self, product_id: int, lot_number: str, manufacture_date, expiry_date) -> Batch:
        clean_lot = " ".join(lot_number.strip().split())
        stmt = select(Batch).where(Batch.product_id == product_id, Batch.lot_number == clean_lot)
        batch = self.db.execute(stmt).scalar_one_or_none()
        if batch is None:
            try:
                with self.db.begin_nested():
                    batch = Batch(
                        product_id=product_id,
                        lot_number=clean_lot,
                        manufacture_date=manufacture_date,
                        expiry_date=expiry_date,
                    )
                    self.db.add(batch)
                    self.db.flush()
                return batch
            except IntegrityError:
                batch = self.db.execute(stmt).scalar_one_or_none()
                if batch is None:
                    raise

        # Prevent silent overwriting of conflicting batch metadata.
        if (
            manufacture_date is not None
            and batch.manufacture_date is not None
            and batch.manufacture_date != manufacture_date
        ):
            raise InvalidBatchReferenceError(
                f"Conflicting manufacture_date for batch '{clean_lot}': "
                f"existing {batch.manufacture_date} vs submitted {manufacture_date}"
            )
        if expiry_date is not None and batch.expiry_date is not None and batch.expiry_date != expiry_date:
            raise InvalidBatchReferenceError(
                f"Conflicting expiry_date for batch '{clean_lot}': "
                f"existing {batch.expiry_date} vs submitted {expiry_date}"
            )

        merged_mfg = batch.manufacture_date if batch.manufacture_date is not None else manufacture_date
        merged_exp = batch.expiry_date if batch.expiry_date is not None else expiry_date
        if merged_mfg is not None and merged_exp is not None and merged_exp < merged_mfg:
            raise InvalidBatchReferenceError(
                f"Invalid batch dates for '{clean_lot}': expiry_date ({merged_exp}) cannot precede "
                f"manufacture_date ({merged_mfg})"
            )

        if batch.manufacture_date is None and manufacture_date is not None:
            batch.manufacture_date = manufacture_date
        if batch.expiry_date is None and expiry_date is not None:
            batch.expiry_date = expiry_date
        self.db.flush()
        return batch

    def lock_batch(self, batch_id: int) -> Batch | None:
        stmt = select(Batch).where(Batch.id == batch_id).with_for_update()
        return self.db.execute(stmt).scalar_one_or_none()

    def count_prior_complaints_for_batch(self, batch_id: int, exclude_complaint_id: int | None = None) -> int:
        stmt = select(func.count(Complaint.id)).where(Complaint.batch_id == batch_id)
        if exclude_complaint_id is not None:
            stmt = stmt.where(Complaint.id != exclude_complaint_id)
        return int(self.db.execute(stmt).scalar_one())

    def find_candidate_duplicates(self, product_id: int, exclude_complaint_id: int, limit: int = 20) -> list[Complaint]:
        """Candidates for duplicate detection: other complaints on the same
        product, most recent first, capped at `limit` for the similarity
        pass to stay cheap — this is a demo-scale heuristic, not meant to
        scale to a product with thousands of complaints (see docs note on
        the embeddings alternative for that case)."""
        stmt = (
            select(Complaint)
            .where(Complaint.product_id == product_id, Complaint.id != exclude_complaint_id)
            .order_by(Complaint.created_at.desc())
            .limit(limit)
        )
        return list(self.db.execute(stmt).scalars().all())

    # --- complaints ---

    def get_by_idempotency_key(self, scope: str, key: str) -> Complaint | None:
        stmt = select(Complaint).where(
            Complaint.idempotency_scope == scope,
            Complaint.idempotency_key == key,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def create_complaint(self, complaint: Complaint) -> Complaint:
        self.db.add(complaint)
        self.db.flush()
        return complaint

    @staticmethod
    def _complaint_load_options():
        return (
            joinedload(Complaint.product),
            joinedload(Complaint.batch),
            selectinload(Complaint.extractions),
            selectinload(Complaint.status_events),
        )

    def get_complaint(self, complaint_id: int) -> Complaint | None:
        stmt = (
            select(Complaint)
            .where(Complaint.id == complaint_id)
            .options(*self._complaint_load_options())
        )
        return self.db.execute(stmt).unique().scalar_one_or_none()

    @staticmethod
    def _escape_like(term: str) -> str:
        return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _apply_list_filters(
        self,
        stmt,
        *,
        q: str | None = None,
        severity: Severity | None = None,
        priority: Priority | None = None,
        status: ComplaintStatus | None = None,
        product_id: int | None = None,
    ):
        if severity is not None:
            stmt = stmt.where(Complaint.severity == severity)
        if priority is not None:
            stmt = stmt.where(Complaint.priority == priority)
        if status is not None:
            stmt = stmt.where(Complaint.status == status)
        if product_id is not None:
            stmt = stmt.where(Complaint.product_id == product_id)
        if q and q.strip():
            cleaned = q.strip()
            pattern = f"%{self._escape_like(cleaned.lower())}%"
            clauses = [
                func.lower(func.coalesce(Complaint.customer_name, "")).like(pattern, escape="\\"),
                func.lower(func.coalesce(Product.name, "")).like(pattern, escape="\\"),
                func.lower(func.coalesce(Batch.lot_number, "")).like(pattern, escape="\\"),
            ]
            numeric_q = cleaned.lstrip("#")
            if numeric_q.isdigit():
                clauses.append(Complaint.id == int(numeric_q))
            stmt = stmt.outerjoin(Product, Complaint.product_id == Product.id).outerjoin(
                Batch, Complaint.batch_id == Batch.id
            ).where(or_(*clauses))
        return stmt

    def list_complaints(
        self,
        page: int,
        page_size: int,
        q: str | None = None,
        severity: Severity | None = None,
        priority: Priority | None = None,
        status: ComplaintStatus | None = None,
        product_id: int | None = None,
        sort: str = "newest",
    ) -> tuple[list[Complaint], int]:
        base = self._apply_list_filters(
            select(Complaint),
            q=q,
            severity=severity,
            priority=priority,
            status=status,
            product_id=product_id,
        )
        count_stmt = self._apply_list_filters(
            select(func.count(Complaint.id)),
            q=q,
            severity=severity,
            priority=priority,
            status=status,
            product_id=product_id,
        )
        total = int(self.db.execute(count_stmt).scalar_one())

        if sort == "oldest":
            order_by = (Complaint.created_at.asc(), Complaint.id.asc())
        elif sort == "severity_desc":
            sev_rank = case(
                (Complaint.severity == Severity.CRITICAL, 3),
                (Complaint.severity == Severity.MAJOR, 2),
                (Complaint.severity == Severity.MINOR, 1),
                else_=0,
            )
            order_by = (sev_rank.desc(), Complaint.created_at.desc(), Complaint.id.desc())
        elif sort == "priority_desc":
            pri_rank = case(
                (Complaint.priority == Priority.HIGH, 3),
                (Complaint.priority == Priority.MEDIUM, 2),
                (Complaint.priority == Priority.LOW, 1),
                else_=0,
            )
            order_by = (pri_rank.desc(), Complaint.created_at.desc(), Complaint.id.desc())
        else:
            order_by = (Complaint.created_at.desc(), Complaint.id.desc())

        stmt = (
            base.options(*self._complaint_load_options())
            .order_by(*order_by)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return list(self.db.execute(stmt).unique().scalars().all()), total

    def get_complaint_summary(self) -> dict[str, int]:
        row = self.db.execute(
            select(
                func.count(Complaint.id).label("total"),
                func.sum(
                    case((Complaint.status == ComplaintStatus.PENDING_TRIAGE, 1), else_=0)
                ).label("pending_triage"),
                func.sum(
                    case((Complaint.status == ComplaintStatus.UNDER_INVESTIGATION, 1), else_=0)
                ).label("under_investigation"),
                func.sum(
                    case((Complaint.status == ComplaintStatus.RESOLVED, 1), else_=0)
                ).label("resolved"),
                func.sum(
                    case((Complaint.status == ComplaintStatus.CLOSED, 1), else_=0)
                ).label("closed"),
                func.sum(
                    case((Complaint.severity == Severity.CRITICAL, 1), else_=0)
                ).label("critical"),
            )
        ).one()
        total = int(row.total or 0)
        pending = int(row.pending_triage or 0)
        investigating = int(row.under_investigation or 0)
        resolved = int(row.resolved or 0)
        closed = int(row.closed or 0)
        critical = int(row.critical or 0)
        return {
            "total": total,
            "open_unresolved": pending + investigating,
            "pending_triage": pending,
            "under_investigation": investigating,
            "resolved": resolved,
            "closed": closed,
            "critical": critical,
        }

    # --- complaint lifecycle transitions & audit history ---

    def update_complaint_status_atomic(
        self,
        *,
        complaint_id: int,
        expected_version: int,
        new_status: ComplaintStatus,
        investigation_notes: str | None,
        resolution_summary: str | None,
        resolved_at: datetime | None,
        closed_at: datetime | None,
        updated_at: datetime,
    ) -> None:
        result = self.db.execute(
            update(Complaint)
            .where(Complaint.id == complaint_id, Complaint.version == expected_version)
            .values(
                status=new_status,
                version=Complaint.version + 1,
                investigation_notes=investigation_notes,
                resolution_summary=resolution_summary,
                resolved_at=resolved_at,
                closed_at=closed_at,
                updated_at=updated_at,
            )
        )
        if result.rowcount != 1:
            raise StatusConflictError(
                "Complaint was modified by another request. Please refresh and try again."
            )
        self.db.flush()

    def create_status_event(self, event: ComplaintStatusEvent) -> ComplaintStatusEvent:
        self.db.add(event)
        self.db.flush()
        return event

    # --- server-owned AI extraction provenance ---

    def delete_expired_extraction_drafts(self, now: datetime) -> int:
        stmt = delete(AIExtraction).where(
            AIExtraction.complaint_id.is_(None),
            AIExtraction.expires_at.is_not(None),
            AIExtraction.expires_at <= now,
        )
        result = self.db.execute(stmt)
        return int(result.rowcount or 0)

    def create_extraction_draft(self, record: AIExtraction) -> AIExtraction:
        self.db.add(record)
        self.db.flush()
        return record

    def get_extraction_draft(self, extraction_id: str, *, for_update: bool = False) -> AIExtraction | None:
        stmt = select(AIExtraction).where(AIExtraction.extraction_id == extraction_id)
        if for_update:
            stmt = stmt.with_for_update()
        return self.db.execute(stmt).scalar_one_or_none()

    def attach_extraction_draft(self, draft: AIExtraction, complaint_id: int, consumed_at: datetime) -> None:
        result = self.db.execute(
            update(AIExtraction)
            .where(
                AIExtraction.id == draft.id,
                AIExtraction.complaint_id.is_(None),
                AIExtraction.consumed_at.is_(None),
            )
            .values(complaint_id=complaint_id, consumed_at=consumed_at)
        )
        if result.rowcount != 1:
            raise ExtractionAlreadyUsedError("Extraction draft has already been attached to a complaint")
        self.db.flush()

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()
