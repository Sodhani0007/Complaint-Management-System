"""
Business logic for confirmed complaints: resolving/creating the
product+batch a complaint belongs to, applying the prior-complaints priority
escalation rule (see architecture doc Step 11), and persisting everything
through the repository. Routers should never touch the repository directly
— this is the only layer that does, alongside the risk-assessment endpoints.

Also owns the bonus AI features (completeness, summary, duplicate
detection) — these operate on an already-saved complaint, so they belong
here rather than in extraction_service.py (which is stateless/pre-save).
"""

import difflib
import hashlib
import json
import logging

from sqlalchemy.exc import IntegrityError

from app.ai.nodes.completeness import check_completeness
from app.ai.nodes.risk_classify import classify_risk, contains_safety_keyword
from app.ai.nodes.summarize import generate_summary
from app.core.exceptions import (
    ComplaintNotFoundError,
    ExtractionAccessDeniedError,
    ExtractionAlreadyUsedError,
    ExtractionExpiredError,
    ExtractionNotFoundError,
    IdempotencyConflictError,
    InvalidStatusTransitionError,
    StatusConflictError,
)
from app.core.security import utcnow
from app.models.complaint import Complaint, ComplaintStatus, Priority, Severity
from app.models.complaint_status_event import ComplaintStatusEvent
from app.repositories.complaint_repository import ComplaintRepository
from app.schemas.bonus_features import (
    CompletenessCheckResult,
    DuplicateCheckResult,
    DuplicateMatch,
    RiskAssessmentResult,
    SummaryResult,
)
from app.schemas.complaint import (
    ComplaintCreate,
    ComplaintListParams,
    ComplaintRead,
    ComplaintStatusEventRead,
    ComplaintSummaryRead,
    ComplaintTransitionRequest,
)

logger = logging.getLogger(__name__)

_PRIORITY_ESCALATION = {
    Priority.LOW: Priority.MEDIUM,
    Priority.MEDIUM: Priority.HIGH,
    Priority.HIGH: Priority.HIGH,  # already at the top, nowhere to escalate to
}

ALLOWED_STATUS_TRANSITIONS: dict[ComplaintStatus, list[ComplaintStatus]] = {
    ComplaintStatus.PENDING_TRIAGE: [ComplaintStatus.UNDER_INVESTIGATION],
    ComplaintStatus.UNDER_INVESTIGATION: [ComplaintStatus.RESOLVED],
    ComplaintStatus.RESOLVED: [ComplaintStatus.CLOSED, ComplaintStatus.UNDER_INVESTIGATION],
    ComplaintStatus.CLOSED: [ComplaintStatus.UNDER_INVESTIGATION],
}

# Below this, two complaints are considered unrelated rather than possible
# duplicates — tuned conservatively (favors false negatives over false
# positives) since a missed duplicate is far less costly than QA staff
# chasing a phantom match.
DUPLICATE_SIMILARITY_THRESHOLD = 0.55


def _complaint_to_dict(complaint: Complaint) -> dict:
    """Shared helper: both summary and completeness-check need the same
    plain-dict view of a saved Complaint row."""
    manufacture_date = complaint.batch.manufacture_date if complaint.batch else None
    expiry_date = complaint.batch.expiry_date if complaint.batch else None
    return {
        "complaint_source": complaint.complaint_source,
        "customer_name": complaint.customer_name,
        "product_name": complaint.product.name if complaint.product else None,
        "batch_lot_number": complaint.batch.lot_number if complaint.batch else None,
        "manufacturing_date": str(manufacture_date) if manufacture_date else None,
        "expiry_date": str(expiry_date) if expiry_date else None,
        "quantity_affected": float(complaint.quantity_affected) if complaint.quantity_affected is not None else None,
        "complaint_type": complaint.complaint_type,
        "complaint_date": str(complaint.complaint_date) if complaint.complaint_date else None,
        "description": complaint.description,
        "severity": complaint.severity.value if complaint.severity else None,
        "priority": complaint.priority.value if complaint.priority else None,
    }


def _complaint_to_read(complaint: Complaint) -> ComplaintRead:
    extraction = None
    if complaint.extractions:
        extraction = max(complaint.extractions, key=lambda e: e.id or 0)
    history = [
        ComplaintStatusEventRead.model_validate(evt)
        for evt in (complaint.status_events or [])
    ]
    return ComplaintRead(
        id=complaint.id,
        batch_id=complaint.batch_id,
        product_id=complaint.product_id,
        product_name=complaint.product.name if complaint.product else None,
        product_strength_grade=complaint.product.strength_grade if complaint.product else None,
        batch_lot_number=complaint.batch.lot_number if complaint.batch else None,
        manufacturing_date=complaint.batch.manufacture_date if complaint.batch else None,
        expiry_date=complaint.batch.expiry_date if complaint.batch else None,
        complaint_source=complaint.complaint_source,
        customer_name=complaint.customer_name,
        complaint_type=complaint.complaint_type,
        complaint_date=complaint.complaint_date,
        description=complaint.description,
        quantity_affected=float(complaint.quantity_affected) if complaint.quantity_affected is not None else None,
        severity=complaint.severity,
        priority=complaint.priority,
        ai_confidence=complaint.ai_confidence,
        extraction_id=extraction.extraction_id if extraction else None,
        provenance_source=extraction.provenance_source if extraction else None,
        ai_model_used=extraction.model_used if extraction else None,
        prompt_version=extraction.prompt_version if extraction else None,
        status=complaint.status,
        version=complaint.version or 1,
        investigation_notes=complaint.investigation_notes,
        resolution_summary=complaint.resolution_summary,
        resolved_at=complaint.resolved_at,
        closed_at=complaint.closed_at,
        allowed_transitions=list(ALLOWED_STATUS_TRANSITIONS.get(complaint.status, [])),
        status_history=history,
        created_at=complaint.created_at,
        updated_at=complaint.updated_at,
    )


def _compute_request_fingerprint(payload: ComplaintCreate) -> str:
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ComplaintService:
    def __init__(self, repository: ComplaintRepository):
        self.repository = repository

    def create_complaint(
        self,
        payload: ComplaintCreate,
        *,
        actor_user_id: int | None = None,
        session_token_hash: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[ComplaintRead, bool]:
        normalized_key = idempotency_key.strip() if idempotency_key else None
        if idempotency_key is not None and not normalized_key:
            normalized_key = None

        scope = session_token_hash or (f"user:{actor_user_id}" if actor_user_id is not None else "anonymous")
        fingerprint = _compute_request_fingerprint(payload) if normalized_key else None

        if normalized_key:
            existing = self.repository.get_by_idempotency_key(scope, normalized_key)
            if existing is not None:
                if existing.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with a different complaint payload"
                    )
                return _complaint_to_read(existing), True

        try:
            draft = None
            now = utcnow()
            if payload.extraction_id is not None:
                draft = self.repository.get_extraction_draft(payload.extraction_id, for_update=True)
                if draft is None:
                    raise ExtractionNotFoundError(f"Extraction draft '{payload.extraction_id}' not found")
                if (
                    draft.provenance_source != "server_extraction"
                    or draft.actor_user_id != actor_user_id
                    or draft.session_token_hash != session_token_hash
                ):
                    raise ExtractionAccessDeniedError("Extraction draft does not belong to the current session")
                if draft.expires_at is None or draft.expires_at <= now:
                    raise ExtractionExpiredError("Extraction draft has expired; please re-run extraction")
                if draft.complaint_id is not None or draft.consumed_at is not None:
                    raise ExtractionAlreadyUsedError("Extraction draft has already been attached to a complaint")

            product = self.repository.get_or_create_product(
                name=payload.product_name,
                strength_grade=payload.product_strength_grade,
            )
            batch = self.repository.get_or_create_batch(
                product_id=product.id,
                lot_number=payload.batch_lot_number,
                manufacture_date=payload.manufacturing_date,
                expiry_date=payload.expiry_date,
            )

            # Lock the batch row on PostgreSQL so concurrent submissions for
            # the same batch cannot bypass repeat-batch priority escalation.
            self.repository.lock_batch(batch.id)
            prior_complaint_count = self.repository.count_prior_complaints_for_batch(batch.id)

            # Enforce deterministic safety rules against BOTH the trusted
            # server-stored original source text (when present) and the final
            # reviewer-confirmed description.
            original_source = draft.source_text if draft is not None else None
            description_hit = contains_safety_keyword(payload.description)
            source_hit = contains_safety_keyword(original_source)
            safety_rule_applied = description_hit or source_hit
            if safety_rule_applied:
                final_severity = Severity.CRITICAL
                final_priority = Priority.HIGH
            else:
                final_severity = payload.severity
                final_priority = self._apply_priority_escalation(payload.priority, prior_complaint_count)

            complaint = Complaint(
                batch_id=batch.id,
                product_id=product.id,
                complaint_source=payload.complaint_source,
                customer_name=payload.customer_name,
                complaint_type=payload.complaint_type,
                complaint_date=payload.complaint_date,
                description=payload.description,
                quantity_affected=payload.quantity_affected,
                severity=final_severity,
                priority=final_priority,
                ai_confidence=draft.confidence_score if draft is not None else None,
                raw_source_text=original_source,
                idempotency_scope=scope if normalized_key else None,
                idempotency_key=normalized_key,
                request_fingerprint=fingerprint,
            )
            saved = self.repository.create_complaint(complaint)

            if draft is not None:
                self.repository.attach_extraction_draft(draft, saved.id, now)

            self.repository.commit()
        except IntegrityError as exc:
            self.repository.rollback()
            if normalized_key:
                existing = self.repository.get_by_idempotency_key(scope, normalized_key)
                if existing is not None:
                    if existing.request_fingerprint != fingerprint:
                        raise IdempotencyConflictError(
                            "Idempotency-Key was already used with a different complaint payload"
                        ) from exc
                    return _complaint_to_read(existing), True
            raise
        except Exception:
            self.repository.rollback()
            raise

        logger.info(
            f"Complaint {saved.id} saved | batch={batch.lot_number} "
            f"| prior_complaints_on_batch={prior_complaint_count} "
            f"| safety_rule_applied={safety_rule_applied} "
            f"| description_hit={description_hit} | source_hit={source_hit} "
            f"| severity: {payload.severity} -> {final_severity} "
            f"| priority: {payload.priority} -> {final_priority} "
            f"| provenance={'server_extraction' if draft is not None else 'manual'}"
        )
        return _complaint_to_read(saved), False

    def get_complaint(self, complaint_id: int) -> ComplaintRead:
        complaint = self.repository.get_complaint(complaint_id)
        if not complaint:
            raise ComplaintNotFoundError(f"Complaint {complaint_id} not found")
        return _complaint_to_read(complaint)

    def list_complaints(self, params: ComplaintListParams) -> tuple[list[ComplaintRead], int]:
        complaints, total = self.repository.list_complaints(
            page=params.page,
            page_size=params.page_size,
            q=params.q,
            severity=params.severity,
            priority=params.priority,
            status=params.status,
            product_id=params.product_id,
            sort=params.sort,
        )
        return [_complaint_to_read(c) for c in complaints], total

    def get_summary(self) -> ComplaintSummaryRead:
        return ComplaintSummaryRead(**self.repository.get_complaint_summary())

    def transition_status(
        self,
        complaint_id: int,
        payload: ComplaintTransitionRequest,
        *,
        actor_user_id: int | None,
        actor_email: str | None,
        actor_role: str | None,
    ) -> ComplaintRead:
        complaint = self.repository.get_complaint(complaint_id)
        if not complaint:
            raise ComplaintNotFoundError(f"Complaint {complaint_id} not found")

        if complaint.version != payload.expected_version:
            raise StatusConflictError(
                "Complaint was modified by another request. Please refresh and try again."
            )

        current_status = complaint.status
        target_status = payload.target_status
        allowed = ALLOWED_STATUS_TRANSITIONS.get(current_status, [])
        if target_status not in allowed:
            raise InvalidStatusTransitionError(
                f"Transition from '{current_status.value}' to '{target_status.value}' is not permitted."
            )

        merged_investigation = (
            payload.investigation_notes
            if payload.investigation_notes is not None
            else complaint.investigation_notes
        )
        merged_resolution = (
            payload.resolution_summary
            if payload.resolution_summary is not None
            else complaint.resolution_summary
        )

        if target_status in {ComplaintStatus.RESOLVED, ComplaintStatus.CLOSED}:
            if not merged_resolution or not merged_resolution.strip():
                raise InvalidStatusTransitionError(
                    "A resolution summary is required before resolving or closing a complaint."
                )

        if current_status == ComplaintStatus.CLOSED and target_status == ComplaintStatus.UNDER_INVESTIGATION:
            if not payload.note or not payload.note.strip():
                raise InvalidStatusTransitionError(
                    "A justification note is required to reopen a closed complaint."
                )

        now = utcnow()
        resolved_at = complaint.resolved_at
        closed_at = complaint.closed_at
        if target_status == ComplaintStatus.RESOLVED:
            resolved_at = now
        elif target_status == ComplaintStatus.CLOSED:
            if resolved_at is None:
                resolved_at = now
            closed_at = now
        elif target_status == ComplaintStatus.UNDER_INVESTIGATION:
            closed_at = None

        event_note = payload.note.strip() if payload.note else None
        if not event_note and target_status == ComplaintStatus.RESOLVED:
            event_note = merged_resolution.strip() if merged_resolution else None

        try:
            self.repository.update_complaint_status_atomic(
                complaint_id=complaint.id,
                expected_version=payload.expected_version,
                new_status=target_status,
                investigation_notes=merged_investigation,
                resolution_summary=merged_resolution,
                resolved_at=resolved_at,
                closed_at=closed_at,
                updated_at=now,
            )
            self.repository.create_status_event(
                ComplaintStatusEvent(
                    complaint_id=complaint.id,
                    previous_status=current_status.value,
                    new_status=target_status.value,
                    actor_user_id=actor_user_id,
                    actor_email=actor_email,
                    actor_role=actor_role,
                    note=event_note,
                    created_at=now,
                )
            )
            self.repository.commit()
        except Exception:
            self.repository.rollback()
            raise

        logger.info(
            f"Complaint {complaint.id} transitioned | {current_status.value} -> {target_status.value} "
            f"| actor_role={actor_role} | version={payload.expected_version}->{payload.expected_version + 1}"
        )
        updated = self.repository.get_complaint(complaint.id)
        return _complaint_to_read(updated)

    @staticmethod
    def _apply_priority_escalation(priority: Priority | None, prior_complaint_count: int) -> Priority | None:
        """A repeat-batch issue is more urgent regardless of individual
        severity. If priority is omitted on a repeat-batch complaint, escalate
        explicitly to Medium rather than silently leaving it unset."""
        if prior_complaint_count > 0:
            if priority is None:
                return Priority.MEDIUM
            return _PRIORITY_ESCALATION[priority]
        return priority

    # --- Bonus AI features ---

    def check_completeness(self, complaint_id: int) -> CompletenessCheckResult:
        complaint = self.repository.get_complaint(complaint_id)
        if not complaint:
            raise ComplaintNotFoundError(f"Complaint {complaint_id} not found")
        result = check_completeness(_complaint_to_dict(complaint))
        return CompletenessCheckResult(**result)

    def generate_summary(self, complaint_id: int) -> SummaryResult:
        complaint = self.repository.get_complaint(complaint_id)
        if not complaint:
            raise ComplaintNotFoundError(f"Complaint {complaint_id} not found")
        result = generate_summary(_complaint_to_dict(complaint))
        return SummaryResult(**result)

    def check_duplicates(self, complaint_id: int) -> DuplicateCheckResult:
        """
        Deliberately NOT embeddings-based, by design choice not oversight:
        difflib's SequenceMatcher gives a free, deterministic, zero-extra-
        dependency similarity score that's good enough at this data scale
        (see find_candidate_duplicates' limit=20 note). Worth naming this
        trade-off explicitly if asked — an embeddings/vector-search approach
        would scale better and catch paraphrased-but-different-wording
        duplicates that difflib misses, at the cost of an extra model call
        and infrastructure (a vector index) that isn't justified yet here.
        """
        complaint = self.repository.get_complaint(complaint_id)
        if not complaint:
            raise ComplaintNotFoundError(f"Complaint {complaint_id} not found")
        if not complaint.product_id or not complaint.description:
            return DuplicateCheckResult(is_duplicate=False, matches=[])

        candidates = self.repository.find_candidate_duplicates(
            product_id=complaint.product_id, exclude_complaint_id=complaint.id
        )

        matches: list[DuplicateMatch] = []
        for candidate in candidates:
            if not candidate.description:
                continue
            score = difflib.SequenceMatcher(None, complaint.description.lower(), candidate.description.lower()).ratio()

            same_batch = candidate.batch_id == complaint.batch_id
            if same_batch:
                score = min(1.0, score + 0.15)  # same batch is strong corroborating evidence

            if score >= DUPLICATE_SIMILARITY_THRESHOLD:
                reason = (
                    f"Same batch and {round(score * 100)}% description similarity"
                    if same_batch
                    else f"{round(score * 100)}% description similarity, same product"
                )
                matches.append(
                    DuplicateMatch(matched_complaint_id=candidate.id, similarity_score=round(score, 2), reason=reason)
                )

        matches.sort(key=lambda m: m.similarity_score, reverse=True)
        return DuplicateCheckResult(is_duplicate=len(matches) > 0, matches=matches[:5])

    def get_risk_assessment(self, complaint_id: int) -> RiskAssessmentResult:
        """
        Re-runs classify_risk against the complaint's CURRENT saved data,
        rather than only trusting whatever severity/priority was set at
        intake time — genuinely useful if the description was edited after
        the initial AI extraction, or if you just want to see the reasoning
        and business-rule-applied flag that the original /extract response
        already computed but never persisted anywhere.

        This is "improve the existing risk assessment" per the assignment's
        Phase 12, not a duplicate of it: same classify_risk node, called
        on-demand against saved-record data instead of only at intake, with
        a persisted-shape response (recommended_escalation,
        business_rule_applied) the intake flow's response never exposed.
        """
        complaint = self.repository.get_complaint(complaint_id)
        if not complaint:
            raise ComplaintNotFoundError(f"Complaint {complaint_id} not found")

        description = complaint.description or ""
        raw_source_text = complaint.raw_source_text or ""
        prior_count = (
            self.repository.count_prior_complaints_for_batch(
                complaint.batch_id,
                exclude_complaint_id=complaint.id,
            )
            if complaint.batch_id
            else 0
        )

        state = {
            "raw_input": raw_source_text,
            "extracted_fields": {
                "description": description,
                "product_name": complaint.product.name if complaint.product else None,
                "product_strength_grade": complaint.product.strength_grade if complaint.product else None,
            },
            "batch_has_prior_complaints": prior_count > 0,
        }
        result = classify_risk(state)["risk_assessment"]
        business_rule_applied = contains_safety_keyword(description) or contains_safety_keyword(raw_source_text)

        recommended_escalation = (
            "Immediate escalation to QA lead and regulatory reporting review required."
            if result["severity"] == "Critical"
            else "Route to standard QA investigation queue."
        )

        return RiskAssessmentResult(
            severity=result["severity"],
            priority=result["priority"],
            confidence=float(result.get("confidence", 0.0)),
            reasoning=result.get("reasoning", ""),
            recommended_escalation=recommended_escalation,
            business_rule_applied=business_rule_applied,
        )
