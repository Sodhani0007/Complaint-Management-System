"""
Orchestrates the /complaints/extract flow: parse the uploaded document (or
use pasted text directly) -> invoke the LangGraph pipeline -> persist a
server-owned AIExtraction draft bound to the authenticated actor/session ->
return the draft ID and extracted fields to the frontend.
"""

import hashlib
import logging
import uuid
from datetime import timedelta

from app.ai.graph import run_extraction_pipeline
from app.config import settings
from app.core.exceptions import FileTooLargeError, NoInputProvidedError
from app.core.security import utcnow
from app.models.ai_extraction import AIExtraction
from app.repositories.complaint_repository import ComplaintRepository
from app.schemas.extraction import ExtractedFields, ExtractionResponse
from app.services.document_service import parse_document

logger = logging.getLogger(__name__)


class ExtractionService:
    def __init__(self, max_upload_size_mb: int, repository: ComplaintRepository):
        self.max_upload_bytes = max_upload_size_mb * 1024 * 1024
        self.repository = repository

    def extract_from_file(
        self,
        file_bytes: bytes,
        file_extension: str,
        *,
        actor_user_id: int,
        session_token_hash: str,
    ) -> ExtractionResponse:
        if len(file_bytes) > self.max_upload_bytes:
            raise FileTooLargeError(f"File exceeds {self.max_upload_bytes // (1024*1024)}MB limit")

        text, input_type = parse_document(file_bytes, file_extension)
        if not text:
            logger.warning(f"Parsed document produced empty text (type={input_type})")
        return self._run_pipeline(
            text,
            input_type,
            actor_user_id=actor_user_id,
            session_token_hash=session_token_hash,
        )

    def extract_from_text(
        self,
        text: str,
        *,
        actor_user_id: int,
        session_token_hash: str,
    ) -> ExtractionResponse:
        if not text or not text.strip():
            raise NoInputProvidedError("No text provided for extraction")
        return self._run_pipeline(
            text,
            input_type="text",
            actor_user_id=actor_user_id,
            session_token_hash=session_token_hash,
        )

    def _run_pipeline(
        self,
        raw_input: str,
        input_type: str,
        *,
        actor_user_id: int,
        session_token_hash: str,
    ) -> ExtractionResponse:
        if len(raw_input) > settings.MAX_TEXT_LENGTH:
            raise FileTooLargeError(f"Extracted text exceeds {settings.MAX_TEXT_LENGTH} characters")

        result = run_extraction_pipeline(raw_input=raw_input, input_type=input_type)
        fields = ExtractedFields(**result["fields"])
        extraction_id = str(uuid.uuid4())
        confidence = float(result.get("extraction_confidence", 0.0))
        requires_manual_review = bool(result.get("requires_manual_review", False))
        review_reasons = list(result.get("review_reasons") or [])
        now = utcnow()
        source_sha256 = hashlib.sha256(raw_input.encode("utf-8")).hexdigest()

        # Opportunistic retention cleanup for expired unsaved drafts only;
        # attached complaint provenance records are never deleted.
        self.repository.delete_expired_extraction_drafts(now)

        draft = AIExtraction(
            extraction_id=extraction_id,
            complaint_id=None,
            provenance_source="server_extraction",
            actor_user_id=actor_user_id,
            session_token_hash=session_token_hash,
            extracted_json=fields.model_dump(mode="json"),
            model_used=settings.GROQ_EXTRACTION_MODEL,
            reasoning_model_used=settings.GROQ_REASONING_MODEL,
            prompt_version=settings.PROMPT_VERSION,
            confidence_score=confidence,
            source_sha256=source_sha256,
            source_text=raw_input,
            requires_manual_review=requires_manual_review,
            review_reasons=review_reasons,
            expires_at=now + timedelta(minutes=settings.EXTRACTION_DRAFT_TTL_MINUTES),
        )
        self.repository.create_extraction_draft(draft)
        self.repository.commit()

        logger.info(
            "extraction_draft_stored | id=%s | input_type=%s | source_len=%d "
            "| source_sha256=%s | confidence=%.2f | requires_manual_review=%s | review_reason_count=%d",
            extraction_id,
            input_type,
            len(raw_input),
            source_sha256[:12],
            confidence,
            requires_manual_review,
            len(review_reasons),
        )

        return ExtractionResponse(
            extraction_id=extraction_id,
            fields=fields,
            confidence_score=confidence,
            model_used=settings.GROQ_EXTRACTION_MODEL,
            prompt_version=settings.PROMPT_VERSION,
            missing_required_fields=result.get("missing_required_fields", []),
            requires_manual_review=requires_manual_review,
            review_reasons=review_reasons,
        )
