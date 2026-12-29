"""
HTTP layer only: parse the request, call the service, shape the response.
No business logic and no direct DB/repository access should ever land here
— see complaint_service.py and extraction_service.py for that.
"""

import logging
import os

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Response, UploadFile
from starlette.concurrency import run_in_threadpool

from app.api.deps import get_complaint_service, get_extraction_service
from app.core.exceptions import (
    ComplaintNotFoundError,
    DocumentParseError,
    ExtractionAccessDeniedError,
    ExtractionAlreadyUsedError,
    ExtractionExpiredError,
    ExtractionNotFoundError,
    FileTooLargeError,
    IdempotencyConflictError,
    InvalidBatchReferenceError,
    InvalidStatusTransitionError,
    NoInputProvidedError,
    StatusConflictError,
    UnsupportedFileTypeError,
)
from app.core.security import allow_ai, allow_lifecycle_write, allow_write, current_session_token_hash, current_user
from app.models.auth import User
from app.schemas.bonus_features import (
    CompletenessCheckResult,
    DuplicateCheckResult,
    RiskAssessmentResult,
    SummaryResult,
)
from app.schemas.complaint import (
    ComplaintCreate,
    ComplaintListParams,
    ComplaintRead,
    ComplaintSummaryRead,
    ComplaintTransitionRequest,
)
from app.schemas.extraction import ExtractionResponse
from app.services.complaint_service import ComplaintService
from app.services.document_service import SUPPORTED_EXTENSIONS
from app.services.extraction_service import ExtractionService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/complaints", tags=["complaints"], dependencies=[Depends(current_user)])


@router.post("/extract", response_model=ExtractionResponse, dependencies=[Depends(allow_ai)])
async def extract_complaint(
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None, max_length=20000),
    user: User = Depends(current_user),
    session_token_hash: str = Depends(current_session_token_hash),
    extraction_service: ExtractionService = Depends(get_extraction_service),
):
    if file is None and not text:
        raise HTTPException(status_code=400, detail="Either 'file' or 'text' must be provided")

    # Validated before the try block on purpose — this used to raise
    # HTTPException from inside the try/except below, where the bare
    # `except Exception` handler was catching it (HTTPException IS an
    # Exception) and converting a deliberate 400 into a misleading 502.
    # Caught by test_extract_from_file_rejects_unsupported_extension.
    ext = os.path.splitext(file.filename or "")[1].lower() if file is not None else None
    if file is not None and ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )

    try:
        if file is not None:
            # Read in bounded chunks and abort as soon as the limit is
            # exceeded, rather than reading the whole file into memory
            # first and rejecting it afterward — the previous version did
            # exactly that, which meant an oversized upload was fully
            # buffered before extraction_service ever got a chance to
            # reject it. A malicious multi-GB upload would have consumed
            # memory regardless of the eventual 413.
            max_bytes = extraction_service.max_upload_bytes
            chunk_size = 1024 * 1024  # 1MB
            chunks: list[bytes] = []
            total_read = 0
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                total_read += len(chunk)
                if total_read > max_bytes:
                    raise FileTooLargeError(f"File exceeds {max_bytes // (1024 * 1024)}MB limit")
                chunks.append(chunk)
            file_bytes = b"".join(chunks)
            return await run_in_threadpool(
                extraction_service.extract_from_file,
                file_bytes,
                ext,
                actor_user_id=user.id,
                session_token_hash=session_token_hash,
            )

        return await run_in_threadpool(
            extraction_service.extract_from_text,
            text,
            actor_user_id=user.id,
            session_token_hash=session_token_hash,
        )

    except UnsupportedFileTypeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except DocumentParseError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except FileTooLargeError as e:
        raise HTTPException(status_code=413, detail=str(e)) from e
    except NoInputProvidedError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 -- translate unexpected provider/parser errors at HTTP boundary
        logger.error("extraction_unexpected_error | error_type=%s", type(e).__name__)
        raise HTTPException(status_code=502, detail="AI extraction service unavailable, please try again") from e


@router.post("", response_model=ComplaintRead, status_code=201, dependencies=[Depends(allow_write)])
def create_complaint(
    payload: ComplaintCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
    user: User = Depends(current_user),
    session_token_hash: str = Depends(current_session_token_hash),
    service: ComplaintService = Depends(get_complaint_service),
):
    try:
        complaint, replayed = service.create_complaint(
            payload,
            actor_user_id=user.id,
            session_token_hash=session_token_hash,
            idempotency_key=idempotency_key,
        )
    except InvalidBatchReferenceError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except IdempotencyConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ExtractionNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ExtractionAccessDeniedError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    except ExtractionExpiredError as e:
        raise HTTPException(status_code=410, detail=str(e)) from e
    except ExtractionAlreadyUsedError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if replayed:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    return complaint


@router.get("/summary", response_model=ComplaintSummaryRead)
def complaint_summary_metrics(service: ComplaintService = Depends(get_complaint_service)):
    return service.get_summary()


@router.get("/{complaint_id}", response_model=ComplaintRead)
def get_complaint(complaint_id: int, service: ComplaintService = Depends(get_complaint_service)):
    try:
        return service.get_complaint(complaint_id)
    except ComplaintNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post(
    "/{complaint_id}/transitions",
    response_model=ComplaintRead,
    dependencies=[Depends(allow_lifecycle_write)],
)
def transition_complaint_status(
    complaint_id: int,
    payload: ComplaintTransitionRequest,
    user: User = Depends(current_user),
    service: ComplaintService = Depends(get_complaint_service),
):
    try:
        return service.transition_status(
            complaint_id,
            payload,
            actor_user_id=user.id,
            actor_email=user.email,
            actor_role=user.role,
        )
    except ComplaintNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except InvalidStatusTransitionError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except StatusConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.get("", response_model=list[ComplaintRead])
def list_complaints(
    response: Response,
    params: ComplaintListParams = Depends(),
    service: ComplaintService = Depends(get_complaint_service),
):
    items, total = service.list_complaints(params)
    response.headers["X-Total-Count"] = str(total)
    return items


# --- Bonus AI features — all operate on an already-saved complaint ---


@router.post("/{complaint_id}/completeness-check", response_model=CompletenessCheckResult,
             dependencies=[Depends(allow_ai)])
def completeness_check(complaint_id: int, service: ComplaintService = Depends(get_complaint_service)):
    try:
        return service.check_completeness(complaint_id)
    except ComplaintNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/{complaint_id}/summary", response_model=SummaryResult, dependencies=[Depends(allow_ai)])
def complaint_summary(complaint_id: int, service: ComplaintService = Depends(get_complaint_service)):
    try:
        return service.generate_summary(complaint_id)
    except ComplaintNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/{complaint_id}/duplicate-check", response_model=DuplicateCheckResult)
def duplicate_check(complaint_id: int, service: ComplaintService = Depends(get_complaint_service)):
    try:
        return service.check_duplicates(complaint_id)
    except ComplaintNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/{complaint_id}/risk-assessment", response_model=RiskAssessmentResult, dependencies=[Depends(allow_ai)])
def risk_assessment(complaint_id: int, service: ComplaintService = Depends(get_complaint_service)):
    try:
        return service.get_risk_assessment(complaint_id)
    except ComplaintNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
