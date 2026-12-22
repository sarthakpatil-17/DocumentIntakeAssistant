from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import tempfile
from typing import BinaryIO, Optional, Protocol
import zipfile
import xml.etree.ElementTree as ET

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.services.storage import ALLOWED_UPLOAD_EXTENSIONS


PDF_MAGIC_PREFIX = b"%PDF-"
ZIP_MAGIC_PREFIXES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

MAX_DOCX_ENTRIES = 1_000
MAX_DOCX_UNCOMPRESSED_BYTES = 157_286_400  # 150 MB
MAX_DOCX_COMPRESSION_RATIO = 100.0
RATIO_CHECK_MIN_UNCOMPRESSED_BYTES = 1_048_576  # 1 MB
UPLOAD_CHUNK_SIZE = 1_048_576  # 1 MB chunks
SPOOL_IN_MEMORY_LIMIT = 1_048_576  # Spill to ephemeral temp file above 1 MB
ZIP_READ_CHUNK_SIZE = 65_536

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_FORBIDDEN_DOCX_EXTENSIONS = (".exe", ".dll", ".bat", ".cmd", ".ps1", ".js", ".vbs", ".scr", ".sh")
_FORBIDDEN_DOCX_PARTS = ("vbaproject", "vbadata", "macrosheets", "activex")
_DANGEROUS_EXTERNAL_SCHEMES = ("file:", "javascript:", "vbscript:", "data:", "\\\\")


class ReadableUpload(Protocol):
    filename: Optional[str]
    content_type: Optional[str]

    async def read(self, size: int = -1) -> bytes: ...


class UploadValidationError(Exception):
    """Structured, safe validation error mapped cleanly to HTTP 4xx."""

    def __init__(self, status_code: int, error_code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message


@dataclass(frozen=True)
class ValidatedUpload:
    original_filename: str
    extension: str
    mime_type: str
    byte_size: int
    sha256_hash: str
    page_count: Optional[int]


def sanitize_filename(raw_filename: Optional[str]) -> str:
    """Strip directory components and control characters; enforce safe length."""
    if not raw_filename:
        raise UploadValidationError(400, "INVALID_FILENAME", "Filename is required.")
    cleaned = _CONTROL_CHARS_RE.sub("", Path(raw_filename).name).strip()
    if not cleaned or cleaned in {".", ".."}:
        raise UploadValidationError(400, "INVALID_FILENAME", "Filename is invalid.")
    if len(cleaned) > 255:
        stem = Path(cleaned).stem[: 255 - len(Path(cleaned).suffix)]
        cleaned = f"{stem}{Path(cleaned).suffix}"
    return cleaned


def validate_extension_and_mime(filename: str, content_type: Optional[str]) -> tuple[str, str]:
    """Validate allowed extension (.pdf / .docx) and matching declared MIME type."""
    ext = Path(filename).suffix.lower()
    expected_mime = ALLOWED_UPLOAD_EXTENSIONS.get(ext)
    if expected_mime is None:
        raise UploadValidationError(
            415,
            "UNSUPPORTED_FILE_TYPE",
            "Only PDF (.pdf) and Word (.docx) files are supported.",
        )

    normalized_mime = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized_mime != expected_mime:
        raise UploadValidationError(
            415,
            "MIME_TYPE_MISMATCH",
            f"Declared content type does not match file extension '{ext}'.",
        )
    return ext, expected_mime


async def read_upload_to_spooled_file(
    upload: ReadableUpload,
    *,
    max_bytes: int,
    chunk_size: int = UPLOAD_CHUNK_SIZE,
) -> tuple[tempfile.SpooledTemporaryFile[bytes], int, str]:
    """
    Read an upload strictly in bounded chunks into a SpooledTemporaryFile
    (max 1 MB in memory; spills to ephemeral temp file thereafter).

    Never trusts Content-Length; aborts immediately once total > max_bytes.
    Returns (rewound_spool_file, byte_size, sha256_hex).
    """
    spool: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
        max_size=min(SPOOL_IN_MEMORY_LIMIT, max_bytes)
    )
    hasher = hashlib.sha256()
    total_bytes = 0

    try:
        while True:
            chunk = await upload.read(chunk_size)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise UploadValidationError(
                    413,
                    "FILE_TOO_LARGE",
                    f"File exceeds the maximum allowed size of {max_bytes} bytes.",
                )
            hasher.update(chunk)
            spool.write(chunk)
    except Exception:
        spool.close()
        raise

    if total_bytes == 0:
        spool.close()
        raise UploadValidationError(400, "EMPTY_FILE", "Uploaded file is empty.")

    spool.seek(0)
    return spool, total_bytes, hasher.hexdigest()


def _validate_pdf_stream(stream: BinaryIO, *, max_page_count: int) -> int:
    stream.seek(0)
    header = stream.read(1024)
    # Per PDF spec, %PDF- normally starts at byte 0 (allow rare leading whitespace/BOM check strictly near start).
    if not header.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(PDF_MAGIC_PREFIX):
        raise UploadValidationError(
            415,
            "INVALID_FILE_SIGNATURE",
            "File content does not match a valid PDF signature.",
        )

    stream.seek(0)
    try:
        reader = PdfReader(stream, strict=False)
    except (PdfReadError, Exception) as exc:
        raise UploadValidationError(
            400,
            "CORRUPT_PDF",
            "The uploaded PDF file appears corrupted or unreadable.",
        ) from exc

    if reader.is_encrypted:
        raise UploadValidationError(
            400,
            "PASSWORD_PROTECTED_PDF",
            "Password-protected or encrypted PDF files are not supported.",
        )

    try:
        page_count = len(reader.pages)
    except Exception as exc:
        raise UploadValidationError(
            400,
            "CORRUPT_PDF",
            "Unable to inspect pages of the uploaded PDF file.",
        ) from exc

    if page_count <= 0:
        raise UploadValidationError(400, "EMPTY_PDF", "The PDF document contains no pages.")

    if page_count > max_page_count:
        raise UploadValidationError(
            400,
            "PAGE_LIMIT_EXCEEDED",
            f"PDF exceeds the maximum allowed page count of {max_page_count} pages.",
        )

    stream.seek(0)
    return page_count


def _check_docx_rels_for_unsafe_external_targets(data: bytes) -> None:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise UploadValidationError(
            400,
            "CORRUPT_DOCX",
            "DOCX relationship metadata is malformed.",
        ) from exc

    for elem in root.iter():
        if elem.attrib.get("TargetMode", "").lower() == "external":
            target = elem.attrib.get("Target", "").strip().lower()
            if target.startswith(_DANGEROUS_EXTERNAL_SCHEMES):
                raise UploadValidationError(
                    400,
                    "DOCX_SECURITY_VIOLATION",
                    "DOCX contains a disallowed external relationship target.",
                )


def _validate_docx_stream(
    stream: BinaryIO,
    *,
    max_entries: int = MAX_DOCX_ENTRIES,
    max_uncompressed_bytes: int = MAX_DOCX_UNCOMPRESSED_BYTES,
    max_ratio: float = MAX_DOCX_COMPRESSION_RATIO,
) -> None:
    stream.seek(0)
    magic = stream.read(4)
    if magic not in ZIP_MAGIC_PREFIXES:
        raise UploadValidationError(
            415,
            "INVALID_FILE_SIGNATURE",
            "File content does not match a valid DOCX archive signature.",
        )

    stream.seek(0)
    try:
        zf = zipfile.ZipFile(stream, mode="r")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError) as exc:
        raise UploadValidationError(
            400,
            "CORRUPT_DOCX",
            "The uploaded DOCX archive appears corrupted or unreadable.",
        ) from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise UploadValidationError(
                400,
                "DOCX_SECURITY_VIOLATION",
                "DOCX archive contains too many internal entries.",
            )

        names = set()
        declared_uncompressed_total = 0
        actual_uncompressed_total = 0

        for info in infos:
            name = info.filename
            # Path traversal / absolute path check inside archive
            if name.startswith("/") or name.startswith("\\") or ".." in Path(name).parts:
                raise UploadValidationError(
                    400,
                    "DOCX_SECURITY_VIOLATION",
                    "DOCX archive contains an unsafe entry path.",
                )

            lower = name.lower()
            if any(part in lower for part in _FORBIDDEN_DOCX_PARTS):
                raise UploadValidationError(
                    400,
                    "DOCX_MACROS_FORBIDDEN",
                    "Macro-enabled or ActiveX Word documents are not permitted.",
                )
            if lower.endswith(_FORBIDDEN_DOCX_EXTENSIONS):
                raise UploadValidationError(
                    400,
                    "DOCX_SECURITY_VIOLATION",
                    "DOCX archive contains a disallowed embedded file type.",
                )

            names.add(name)
            declared_uncompressed_total += max(info.file_size, 0)
            if declared_uncompressed_total > max_uncompressed_bytes:
                raise UploadValidationError(
                    400,
                    "DOCX_ZIP_BOMB",
                    "DOCX uncompressed content exceeds safety limits.",
                )

            if info.file_size >= RATIO_CHECK_MIN_UNCOMPRESSED_BYTES:
                if info.compress_size <= 0 or (info.file_size / info.compress_size) > max_ratio:
                    raise UploadValidationError(
                        400,
                        "DOCX_ZIP_BOMB",
                        "DOCX archive compression ratio exceeds safety limits.",
                    )

        if "[Content_Types].xml" not in names or "word/document.xml" not in names:
            raise UploadValidationError(
                415,
                "INVALID_FILE_SIGNATURE",
                "ZIP archive is missing required DOCX structure files.",
            )

        # Streaming decompression verification protects against forged ZIP header sizes.
        for info in infos:
            if info.is_dir():
                continue
            entry_bytes = 0
            collect_rels = info.filename.lower().endswith(".rels")
            rels_chunks: list[bytes] = []
            try:
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(ZIP_READ_CHUNK_SIZE)
                        if not chunk:
                            break
                        entry_bytes += len(chunk)
                        actual_uncompressed_total += len(chunk)
                        if actual_uncompressed_total > max_uncompressed_bytes:
                            raise UploadValidationError(
                                400,
                                "DOCX_ZIP_BOMB",
                                "DOCX uncompressed content exceeds safety limits.",
                            )
                        if (
                            entry_bytes >= RATIO_CHECK_MIN_UNCOMPRESSED_BYTES
                            and (info.compress_size <= 0 or (entry_bytes / info.compress_size) > max_ratio)
                        ):
                            raise UploadValidationError(
                                400,
                                "DOCX_ZIP_BOMB",
                                "DOCX archive compression ratio exceeds safety limits.",
                            )
                        if collect_rels:
                            rels_chunks.append(chunk)
            except UploadValidationError:
                raise
            except (zipfile.BadZipFile, RuntimeError, Exception) as exc:
                raise UploadValidationError(
                    400,
                    "CORRUPT_DOCX",
                    "The uploaded DOCX archive contains unreadable entries.",
                ) from exc

            if collect_rels:
                _check_docx_rels_for_unsafe_external_targets(b"".join(rels_chunks))

    stream.seek(0)


def validate_file_signature_and_structure(
    stream: BinaryIO,
    *,
    extension: str,
    max_page_count: int,
) -> Optional[int]:
    """Validate binary file signature and internal structural safety. Returns page_count for PDFs."""
    if extension == ".pdf":
        return _validate_pdf_stream(stream, max_page_count=max_page_count)
    if extension == ".docx":
        _validate_docx_stream(stream)
        return None
    raise UploadValidationError(415, "UNSUPPORTED_FILE_TYPE", "Unsupported file extension.")
