"""
Repository layer: SQLAlchemy queries only. No business rules live here —
e.g. "does this batch have prior complaints" is a query this repository
answers, but "should that escalate priority" is a decision made in
services/complaint_service.py. This split is what makes the service layer
unit-testable with a mocked repository.
"""

from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ExtractionAlreadyUsedError, InvalidBatchReferenceError
from app.models.ai_extraction import AIExtraction
from app.models.batch import Batch
from app.models.complaint import Complaint, ComplaintStatus, Severity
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

    def get_complaint(self, complaint_id: int) -> Complaint | None:
        return self.db.get(Complaint, complaint_id)

    def list_complaints(
        self,
        page: int,
        page_size: int,
        severity: Severity | None = None,
        status: ComplaintStatus | None = None,
        product_id: int | None = None,
    ) -> list[Complaint]:
        stmt = select(Complaint)
        if severity:
            stmt = stmt.where(Complaint.severity == severity)
        if status:
            stmt = stmt.where(Complaint.status == status)
        if product_id:
            stmt = stmt.where(Complaint.product_id == product_id)
        stmt = stmt.order_by(Complaint.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
        return list(self.db.execute(stmt).scalars().all())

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
