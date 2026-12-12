"""Upload validation, magic-byte sniffing, zip-bomb defense, and filename sanitization."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import AppError

ALLOWED_EXTENSIONS: dict[str, set[str]] = {
    ".pdf": {"application/pdf"},
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/zip"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/zip"},
    ".csv": {"text/csv", "text/plain", "application/csv", "application/vnd.ms-excel"},
    ".md": {"text/markdown", "text/plain", "text/x-markdown"},
    ".markdown": {"text/markdown", "text/plain"},
    ".html": {"text/html", "application/xhtml+xml"},
    ".htm": {"text/html", "application/xhtml+xml"},
    ".txt": {"text/plain"},
}


@dataclass(slots=True)
class ValidatedUpload:
    sanitized_filename: str
    extension: str
    mime_type: str
    sha256: str
    size_bytes: int


def sanitize_filename(filename: str) -> str:
    # Strip any path traversal segments and control chars
    base = Path(filename or "document.txt").name
    base = re.sub(r"[\x00-\x1f\x7f/\\]+", "_", base).strip(" .")
    base = re.sub(r"[^A-Za-z0-9._\- ]+", "_", base)
    if not base:
        base = "document.txt"
    return base[:200]


def _check_magic_bytes(ext: str, data: bytes) -> str:
    if ext == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise AppError(400, "Invalid PDF", "File does not start with a valid PDF header.", code="invalid_magic_bytes")
        return "application/pdf"
    if ext in {".docx", ".xlsx"}:
        if not data.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            raise AppError(400, "Invalid Office Archive", f"File is not a valid {ext.upper()} archive.", code="invalid_magic_bytes")
        settings = get_settings()
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                total_uncompressed = 0
                names = set(zf.namelist())
                for info in zf.infolist():
                    if ".." in info.filename or info.filename.startswith("/"):
                        raise AppError(400, "Unsafe Archive Entry", "Archive contains unsafe path traversal entries.", code="zip_slip_blocked")
                    # Reject macro payloads (.bin vbaProject)
                    if "vbaproject.bin" in info.filename.lower():
                        raise AppError(400, "Macros Forbidden", "Macro-enabled Office files are rejected for security.", code="macros_forbidden")
                    total_uncompressed += info.file_size
                    if total_uncompressed > settings.max_decompressed_bytes:
                        raise AppError(413, "Archive Decompression Limit Exceeded", "File exceeds safe decompression size limits.", code="zip_bomb_blocked")
                if ext == ".docx" and "word/document.xml" not in names:
                    raise AppError(400, "Invalid DOCX", "Missing word/document.xml inside DOCX archive.", code="invalid_docx")
                if ext == ".xlsx" and "xl/workbook.xml" not in names:
                    raise AppError(400, "Invalid XLSX", "Missing xl/workbook.xml inside XLSX archive.", code="invalid_xlsx")
        except AppError:
            raise
        except zipfile.BadZipFile as exc:
            raise AppError(400, "Corrupt Archive", "Uploaded Office document is corrupt.", code="corrupt_file") from exc
        return (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            if ext == ".docx"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    # Text-based formats: verify decodable and free of NUL binary payloads
    if b"\x00" in data[:8192]:
        raise AppError(400, "Binary Content Rejected", f"Text file ({ext}) contains unexpected NUL bytes.", code="invalid_text_file")
    mapping = {
        ".csv": "text/csv",
        ".md": "text/markdown",
        ".markdown": "text/markdown",
        ".html": "text/html",
        ".htm": "text/html",
        ".txt": "text/plain",
    }
    return mapping[ext]


def validate_upload(filename: str, content: bytes, declared_mime: str | None = None) -> ValidatedUpload:
    settings = get_settings()
    if not content:
        raise AppError(400, "Empty Upload", "Uploaded file is empty.", code="empty_file")
    if len(content) > settings.max_upload_bytes:
        raise AppError(
            413,
            "File Too Large",
            f"File size ({len(content)} bytes) exceeds limit of {settings.max_upload_bytes} bytes.",
            code="file_too_large",
        )
    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise AppError(
            400,
            "Unsupported File Type",
            f"File extension '{ext}' is not supported. Supported: PDF, DOCX, MD, HTML, TXT, CSV, XLSX.",
            code="unsupported_file_type",
        )
    verified_mime = _check_magic_bytes(ext, content)
    sha = hashlib.sha256(content).hexdigest()
    return ValidatedUpload(
        sanitized_filename=safe_name,
        extension=ext,
        mime_type=verified_mime,
        sha256=sha,
        size_bytes=len(content),
    )

