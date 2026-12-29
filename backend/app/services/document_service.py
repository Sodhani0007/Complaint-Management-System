"""
Format-specific text extraction with resource bounds to defend against
malicious or oversized uploads (page-count limits, encrypted PDF rejection,
DOCX zip-bomb guards, and early text-length capping).
"""

import email
import logging
import zipfile
from email import policy
from io import BytesIO

import docx
from docx.opc.exceptions import PackageNotFoundError
from pypdf import PdfReader
from pypdf.errors import DeprecationError, EmptyFileError, PdfReadError

from app.config import settings
from app.core.exceptions import DocumentParseError, FileTooLargeError, UnsupportedFileTypeError

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".eml"}
_MAX_COMPRESSION_RATIO = 100


def parse_pdf(file_bytes: bytes) -> str:
    try:
        reader = PdfReader(BytesIO(file_bytes))
        if reader.is_encrypted:
            raise DocumentParseError("Encrypted PDFs are not supported. Please upload an unlocked text PDF.")
        page_count = len(reader.pages)
        if page_count > settings.MAX_PDF_PAGES:
            raise FileTooLargeError(f"PDF exceeds maximum supported page count ({settings.MAX_PDF_PAGES})")
        parts: list[str] = []
        total_len = 0
        cap = settings.MAX_TEXT_LENGTH + 1
        for page in reader.pages:
            chunk = page.extract_text() or ""
            parts.append(chunk)
            total_len += len(chunk) + 1
            if total_len >= cap:
                raise FileTooLargeError(f"Extracted text exceeds {settings.MAX_TEXT_LENGTH} characters")
        return "\n".join(parts).strip()
    except (FileTooLargeError, DocumentParseError):
        raise
    except (PdfReadError, DeprecationError, EmptyFileError, ValueError) as exc:
        logger.warning("pdf_parse_failed | error_type=%s", type(exc).__name__)
        raise DocumentParseError("Could not parse PDF file. Upload a valid text-based PDF.") from exc


def _validate_docx_archive(file_bytes: bytes) -> None:
    try:
        with zipfile.ZipFile(BytesIO(file_bytes)) as archive:
            infos = archive.infolist()
            if len(infos) > settings.MAX_DOCX_ARCHIVE_ENTRIES:
                raise FileTooLargeError("DOCX archive contains too many entries")
            total_uncompressed = 0
            for info in infos:
                total_uncompressed += info.file_size
                if total_uncompressed > settings.MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise FileTooLargeError("DOCX uncompressed content exceeds safety limit")
                if info.compress_size > 0 and (info.file_size / info.compress_size) > _MAX_COMPRESSION_RATIO:
                    raise FileTooLargeError("DOCX archive compression ratio exceeds safety limit")
    except FileTooLargeError:
        raise
    except zipfile.BadZipFile as exc:
        raise DocumentParseError("Could not parse DOCX file. Upload a valid .docx document.") from exc


def parse_docx(file_bytes: bytes) -> str:
    _validate_docx_archive(file_bytes)
    try:
        document = docx.Document(BytesIO(file_bytes))
        parts: list[str] = []
        total_len = 0
        cap = settings.MAX_TEXT_LENGTH + 1
        for p in document.paragraphs:
            parts.append(p.text)
            total_len += len(p.text) + 1
            if total_len >= cap:
                raise FileTooLargeError(f"Extracted text exceeds {settings.MAX_TEXT_LENGTH} characters")
        return "\n".join(parts).strip()
    except FileTooLargeError:
        raise
    except (PackageNotFoundError, zipfile.BadZipFile, ValueError) as exc:
        logger.warning("docx_parse_failed | error_type=%s", type(exc).__name__)
        raise DocumentParseError("Could not parse DOCX file. Upload a valid .docx document.") from exc


def parse_eml(file_bytes: bytes) -> str:
    msg = email.message_from_bytes(file_bytes, policy=policy.default)
    subject = msg.get("subject", "")
    sender = msg.get("from", "")
    body = msg.get_body(preferencelist=("plain",))
    body_text = body.get_content() if body else ""
    text = f"From: {sender}\nSubject: {subject}\n\n{body_text}".strip()
    if len(text) > settings.MAX_TEXT_LENGTH:
        raise FileTooLargeError(f"Extracted text exceeds {settings.MAX_TEXT_LENGTH} characters")
    return text


def parse_txt(file_bytes: bytes) -> str:
    text = file_bytes.decode("utf-8", errors="replace").strip()
    if len(text) > settings.MAX_TEXT_LENGTH:
        raise FileTooLargeError(f"Extracted text exceeds {settings.MAX_TEXT_LENGTH} characters")
    return text


_PARSERS = {
    ".pdf": parse_pdf,
    ".docx": parse_docx,
    ".eml": parse_eml,
    ".txt": parse_txt,
}


def parse_document(file_bytes: bytes, file_extension: str) -> tuple[str, str]:
    """Returns (extracted_text, input_type)."""
    ext = file_extension.lower()
    if ext not in _PARSERS:
        raise UnsupportedFileTypeError(f"Unsupported file type: {ext}")

    text = _PARSERS[ext](file_bytes)
    input_type = ext.lstrip(".")
    return text, input_type
