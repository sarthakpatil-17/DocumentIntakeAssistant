from abc import ABC, abstractmethod
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from pathlib import Path
import tempfile
from typing import Any, Optional, TypeVar


T = TypeVar("T")

SUPPORTED_PARSER_EXTENSIONS = frozenset({".pdf", ".docx"})
IMAGE_PAGE_LOW_TEXT_THRESHOLD = 20
MIN_MEANINGFUL_TOTAL_CHARS = 10


class DocumentParseError(Exception):
    """Typed, sanitized parsing exception safe for persistence and API exposure."""

    def __init__(
        self,
        error_code: str,
        detail_safe: str,
        *,
        retryable: bool = False,
    ) -> None:
        super().__init__(detail_safe)
        self.error_code = error_code
        self.detail_safe = detail_safe[:500]
        self.retryable = retryable


@dataclass(frozen=True)
class NormalizedBBox:
    """Top-left normalized bounding box with all coordinates in [0.0, 1.0]."""

    x0: float
    y0: float
    x1: float
    y1: float

    def to_dict(self) -> dict[str, float]:
        return {
            "x0": round(self.x0, 6),
            "y0": round(self.y0, 6),
            "x1": round(self.x1, 6),
            "y1": round(self.y1, 6),
        }


def normalize_bbox(
    left: float,
    bottom: float,
    right: float,
    top: float,
    page_width: Optional[float],
    page_height: Optional[float],
    *,
    coord_origin: str = "BOTTOMLEFT",
) -> Optional[NormalizedBBox]:
    """
    Convert PDF/Docling point-space coordinates to top-left normalized [0..1] bbox.
    Returns None when page dimensions are unavailable or box is degenerate.
    """
    if page_width is None or page_height is None or page_width <= 0 or page_height <= 0:
        return None

    x0_raw, x1_raw = sorted((float(left), float(right)))
    origin = (coord_origin or "BOTTOMLEFT").upper()
    if origin == "BOTTOMLEFT":
        # PDF native origin: y increases upward from bottom.
        y_top_raw = page_height - max(float(bottom), float(top))
        y_bot_raw = page_height - min(float(bottom), float(top))
    else:
        # Top-left origin: y increases downward.
        y_top_raw, y_bot_raw = sorted((float(bottom), float(top)))

    x0 = max(0.0, min(1.0, x0_raw / page_width))
    x1 = max(0.0, min(1.0, x1_raw / page_width))
    y0 = max(0.0, min(1.0, y_top_raw / page_height))
    y1 = max(0.0, min(1.0, y_bot_raw / page_height))

    if x1 <= x0 or y1 <= y0:
        return None
    return NormalizedBBox(x0=x0, y0=y0, x1=x1, y1=y1)


@dataclass(frozen=True)
class ParsedPage:
    page_number: int
    text_content: str
    char_count: int
    width_pt: Optional[float] = None
    height_pt: Optional[float] = None
    ocr_used: bool = False
    ocr_engine: Optional[str] = None
    ocr_confidence: Optional[float] = None
    has_images: bool = False


@dataclass(frozen=True)
class ParsedBlock:
    block_order: int
    block_type: str
    text: str
    page_number: Optional[int] = None
    heading_level: Optional[int] = None
    section_path: Optional[str] = None
    table_json: Optional[dict[str, Any]] = None
    char_start: Optional[int] = None
    char_end: Optional[int] = None
    bbox: Optional[NormalizedBBox] = None
    docling_ref: Optional[str] = None


@dataclass(frozen=True)
class ParsedDocument:
    parser_name: str
    parser_version: str
    page_count: Optional[int]
    pages: list[ParsedPage]
    blocks: list[ParsedBlock]
    ocr_used: bool = False
    ocr_engine: Optional[str] = None
    ocr_reason: Optional[str] = None
    duration_ms: int = 0
    summary: dict[str, Any] = field(default_factory=dict)


def build_parse_summary(doc: ParsedDocument) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for block in doc.blocks:
        counts[block.block_type] = counts.get(block.block_type, 0) + 1
    total_chars = sum(len(block.text.strip()) for block in doc.blocks)
    return {
        "block_count": len(doc.blocks),
        "heading_count": counts.get("heading", 0),
        "paragraph_count": counts.get("paragraph", 0),
        "list_item_count": counts.get("list_item", 0),
        "table_count": counts.get("table", 0),
        "char_count": total_chars,
        "ocr_used": doc.ocr_used,
        "ocr_engine": doc.ocr_engine,
        "ocr_reason": doc.ocr_reason,
    }


def total_non_whitespace_chars(doc: ParsedDocument) -> int:
    if doc.pages:
        return sum(len("".join(p.text_content.split())) for p in doc.pages)
    return sum(len("".join(b.text.split())) for b in doc.blocks)


def has_meaningful_content(
    doc: ParsedDocument,
    *,
    min_total_chars: int = MIN_MEANINGFUL_TOTAL_CHARS,
) -> bool:
    return total_non_whitespace_chars(doc) >= min_total_chars


def needs_ocr_fallback(
    doc: ParsedDocument,
    *,
    min_chars_per_page: int,
    extension: str,
) -> tuple[bool, Optional[str]]:
    """
    Deterministically decide whether a digital PDF pass requires OCR fallback.
    Never triggers OCR on DOCX or on digital PDFs meeting the character threshold.
    """
    if extension.lower() != ".pdf":
        return False, None

    if not doc.pages:
        return True, "no_pages_extracted"

    total_chars = sum(len("".join(p.text_content.split())) for p in doc.pages)
    avg_chars = total_chars / len(doc.pages)

    if avg_chars < min_chars_per_page:
        return True, "low_text_density"

    for page in doc.pages:
        page_chars = len("".join(page.text_content.split()))
        if page.has_images and page_chars < IMAGE_PAGE_LOW_TEXT_THRESHOLD:
            return True, "image_page_low_text"

    return False, None


def run_with_timeout(fn: Callable[[], T], timeout_seconds: int) -> T:
    """Execute a blocking parse call with an enforced wall-clock timeout."""
    if timeout_seconds <= 0:
        return fn()

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(fn)
    try:
        return future.result(timeout=timeout_seconds)
    except FuturesTimeoutError as exc:
        future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        raise DocumentParseError(
            "PARSER_TIMEOUT",
            f"Document parsing exceeded the timeout limit of {timeout_seconds} seconds.",
            retryable=True,
        ) from exc
    finally:
        executor.shutdown(wait=False)


class DocumentParser(ABC):
    """Consistent parser interface for PDF and DOCX documents."""

    def parse_bytes(
        self,
        data: bytes,
        *,
        filename: str,
        extension: str,
    ) -> ParsedDocument:
        """
        Persist bytes only in an ephemeral TemporaryDirectory scoped to this call.
        Temporary files are always deleted on success or failure.
        """
        ext = extension.lower()
        if ext not in SUPPORTED_PARSER_EXTENSIONS:
            raise DocumentParseError(
                "UNSUPPORTED_FILE_TYPE",
                f"Unsupported file extension '{ext}'. Only .pdf and .docx are supported.",
            )
        if not data:
            raise DocumentParseError("CORRUPT_FILE", "Document data is empty.")

        safe_name = f"input{ext}"
        with tempfile.TemporaryDirectory(prefix="documind_parse_") as tmp_dir:
            temp_path = Path(tmp_dir) / safe_name
            temp_path.write_bytes(data)
            return self.parse_path(temp_path, extension=ext)

    @abstractmethod
    def parse_path(self, path: Path, *, extension: str) -> ParsedDocument:
        """Parse a temporary local document file into structured pages and blocks."""
        raise NotImplementedError


class FakeDocumentParser(DocumentParser):
    """Deterministic test double implementing the DocumentParser contract."""

    def __init__(
        self,
        result: Optional[ParsedDocument] = None,
        error: Optional[Exception] = None,
    ) -> None:
        self._result = result
        self._error = error
        self.calls: list[tuple[Path, str]] = []

    def parse_path(self, path: Path, *, extension: str) -> ParsedDocument:
        self.calls.append((path, extension))
        if self._error is not None:
            raise self._error
        if self._result is not None:
            return self._result
        return ParsedDocument(
            parser_name="fake",
            parser_version="1.0",
            page_count=1 if extension == ".pdf" else None,
            pages=[
                ParsedPage(
                    page_number=1,
                    text_content="Sample agreement text.",
                    char_count=22,
                    width_pt=612.0 if extension == ".pdf" else None,
                    height_pt=792.0 if extension == ".pdf" else None,
                )
            ]
            if extension == ".pdf"
            else [],
            blocks=[
                ParsedBlock(
                    block_order=0,
                    block_type="paragraph",
                    text="Sample agreement text.",
                    page_number=1 if extension == ".pdf" else None,
                )
            ],
        )
