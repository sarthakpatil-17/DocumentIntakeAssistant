from dataclasses import replace
import logging
from pathlib import Path
import time
from typing import Any, Optional, Protocol

from celery.exceptions import SoftTimeLimitExceeded
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.core.config import Settings, get_settings
from app.services.parsing.base import (
    DocumentParseError,
    DocumentParser,
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
    build_parse_summary,
    has_meaningful_content,
    needs_ocr_fallback,
    normalize_bbox,
    run_with_timeout,
)


logger = logging.getLogger(__name__)


class DoclingRunner(Protocol):
    """Injectable conversion runner so unit tests can mock Docling cleanly."""

    def convert(
        self,
        path: Path,
        *,
        extension: str,
        do_ocr: bool,
        ocr_engine: Optional[str],
    ) -> tuple[Any, str]:
        """Return (docling_document, parser_version)."""
        ...


class RealDoclingRunner:
    """Lazy-importing Docling v2 runner used inside the parser worker image."""

    def convert(
        self,
        path: Path,
        *,
        extension: str,
        do_ocr: bool,
        ocr_engine: Optional[str],
    ) -> tuple[Any, str]:
        import importlib.metadata

        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            RapidOcrOptions,
            TesseractCliOcrOptions,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption

        try:
            parser_version = importlib.metadata.version("docling")
        except Exception:
            parser_version = "unknown"

        format_options: dict[Any, Any] = {}
        if extension == ".pdf":
            pdf_opts = PdfPipelineOptions()
            pdf_opts.do_table_structure = True
            pdf_opts.do_ocr = do_ocr
            if do_ocr:
                if ocr_engine == "rapidocr":
                    pdf_opts.ocr_options = RapidOcrOptions()
                elif ocr_engine == "tesseract":
                    # Explicitly match tesseract-ocr-eng installed in the worker image
                    # (Docling 2.159.1 otherwise defaults to ['eng', 'spa', 'fra', 'deu']).
                    pdf_opts.ocr_options = TesseractCliOcrOptions(lang=["eng"])
                else:
                    raise DocumentParseError(
                        "OCR_FAILED",
                        f"Unsupported OCR engine requested: {ocr_engine}.",
                    )
            format_options[InputFormat.PDF] = PdfFormatOption(pipeline_options=pdf_opts)

        converter = DocumentConverter(format_options=format_options or None)
        result = converter.convert(str(path))
        doc = getattr(result, "document", None)
        if doc is None:
            raise DocumentParseError(
                "PARSER_INTERNAL_ERROR",
                "Docling did not return a document payload.",
            )
        return doc, parser_version


_LABEL_TO_BLOCK_TYPE: dict[str, str] = {
    "title": "heading",
    "section_header": "heading",
    "heading": "heading",
    "text": "paragraph",
    "paragraph": "paragraph",
    "list_item": "list_item",
    "table": "table",
    "page_header": "header",
    "page_footer": "footer",
    "caption": "caption",
}


def _map_block_type(item: Any) -> str:
    label_raw = getattr(item, "label", "")
    if hasattr(label_raw, "value"):
        label_raw = label_raw.value
    label = str(label_raw).strip().lower()
    return _LABEL_TO_BLOCK_TYPE.get(label, "other")


def _extract_heading_level(item: Any, block_type: str) -> Optional[int]:
    if block_type != "heading":
        return None
    label_raw = getattr(item, "label", "")
    if hasattr(label_raw, "value"):
        label_raw = label_raw.value
    if str(label_raw).strip().lower() == "title":
        return 1
    level = getattr(item, "level", None)
    if isinstance(level, int) and 1 <= level <= 6:
        return level
    return 2


def _extract_table_payload(item: Any, doc: Any) -> tuple[str, Optional[dict[str, Any]]]:
    """Extract structured table rows/headers plus Markdown text fallback."""
    markdown_text = ""
    if hasattr(item, "export_to_markdown"):
        try:
            markdown_text = str(item.export_to_markdown(doc=doc)).strip()
        except TypeError:
            markdown_text = str(item.export_to_markdown()).strip()
        except Exception:
            markdown_text = ""

    table_json: Optional[dict[str, Any]] = None
    data = getattr(item, "data", None)
    grid = getattr(data, "grid", None) if data is not None else None
    if isinstance(grid, list) and grid:
        rows: list[list[str]] = []
        for row in grid:
            if not isinstance(row, list):
                continue
            rows.append([str(getattr(cell, "text", cell)).strip() for cell in row])
        if rows:
            table_json = {
                "headers": rows[0],
                "rows": rows[1:],
                "row_count": len(rows),
                "col_count": max((len(r) for r in rows), default=0),
            }
            if not markdown_text:
                markdown_text = "\n".join(" | ".join(r) for r in rows)

    return markdown_text, table_json


def _extract_page_dimensions(doc: Any) -> dict[int, tuple[Optional[float], Optional[float]]]:
    dims: dict[int, tuple[Optional[float], Optional[float]]] = {}
    pages_attr = getattr(doc, "pages", None)
    if isinstance(pages_attr, dict):
        for key, page_obj in pages_attr.items():
            try:
                page_no = int(key)
            except (TypeError, ValueError):
                continue
            size = getattr(page_obj, "size", None)
            w = float(getattr(size, "width", 0.0)) if size is not None else None
            h = float(getattr(size, "height", 0.0)) if size is not None else None
            dims[page_no] = (w if w and w > 0 else None, h if h and h > 0 else None)
    return dims


def _extract_bbox_and_page(
    item: Any,
    page_dims: dict[int, tuple[Optional[float], Optional[float]]],
    *,
    extension: str,
) -> tuple[Optional[int], Any]:
    prov_list = getattr(item, "prov", None)
    if not prov_list or not isinstance(prov_list, list):
        return None, None

    prov = prov_list[0]
    page_no_raw = getattr(prov, "page_no", None)
    page_no: Optional[int] = int(page_no_raw) if isinstance(page_no_raw, int) and page_no_raw >= 1 else None
    if extension != ".pdf":
        # Keep DOCX blocks honestly unpaginated with no fabricated coordinates.
        return None, None

    bbox_obj = getattr(prov, "bbox", None)
    if bbox_obj is None or page_no is None:
        return page_no, None

    width_pt, height_pt = page_dims.get(page_no, (None, None))
    coord_origin = getattr(bbox_obj, "coord_origin", "BOTTOMLEFT")
    if hasattr(coord_origin, "value"):
        coord_origin = coord_origin.value

    normalized = normalize_bbox(
        left=getattr(bbox_obj, "l", 0.0),
        bottom=getattr(bbox_obj, "b", 0.0),
        right=getattr(bbox_obj, "r", 0.0),
        top=getattr(bbox_obj, "t", 0.0),
        page_width=width_pt,
        page_height=height_pt,
        coord_origin=str(coord_origin),
    )
    return page_no, normalized


def extract_docling_document(
    doc: Any,
    *,
    extension: str,
    parser_version: str,
    ocr_used: bool = False,
    ocr_engine: Optional[str] = None,
    ocr_reason: Optional[str] = None,
) -> ParsedDocument:
    """Convert a Docling document object into our typed ParsedDocument structure."""
    if doc is None or not hasattr(doc, "iterate_items"):
        raise DocumentParseError(
            "PARSER_INTERNAL_ERROR",
            "Parser returned an unsupported or malformed document object.",
        )

    page_dims = _extract_page_dimensions(doc) if extension == ".pdf" else {}
    image_pages: set[int] = set()
    blocks: list[ParsedBlock] = []
    page_texts: dict[int, list[str]] = {p: [] for p in page_dims}
    page_offsets: dict[int, int] = {p: 0 for p in page_dims}
    heading_stack: list[tuple[int, str]] = []
    block_order = 0

    try:
        iterator = list(doc.iterate_items())
    except Exception as exc:
        raise DocumentParseError(
            "PARSER_INTERNAL_ERROR",
            "Failed to iterate structured items from parsed document.",
        ) from exc

    for entry in iterator:
        item = entry[0] if isinstance(entry, tuple) else entry
        label_raw = getattr(item, "label", "")
        if hasattr(label_raw, "value"):
            label_raw = label_raw.value
        label_lower = str(label_raw).strip().lower()

        page_no, bbox = _extract_bbox_and_page(item, page_dims, extension=extension)
        if label_lower == "picture" and page_no is not None:
            image_pages.add(page_no)
            continue

        block_type = _map_block_type(item)
        heading_level = _extract_heading_level(item, block_type)
        table_json: Optional[dict[str, Any]] = None

        if block_type == "table":
            text_value, table_json = _extract_table_payload(item, doc)
        else:
            text_value = str(getattr(item, "text", "") or "").strip()

        if not text_value and table_json is None:
            continue

        if block_type == "heading" and heading_level is not None:
            heading_stack = [(lvl, txt) for lvl, txt in heading_stack if lvl < heading_level]
            heading_stack.append((heading_level, text_value))
        section_path = " > ".join(txt for _, txt in heading_stack) or None

        char_start: Optional[int] = None
        char_end: Optional[int] = None
        if extension == ".pdf" and page_no is not None:
            page_texts.setdefault(page_no, [])
            cur_offset = page_offsets.get(page_no, 0)
            if cur_offset > 0:
                cur_offset += 1  # newline separator between blocks
            char_start = cur_offset
            char_end = cur_offset + len(text_value)
            page_texts[page_no].append(text_value)
            page_offsets[page_no] = char_end

        docling_ref = getattr(item, "self_ref", None)
        blocks.append(
            ParsedBlock(
                block_order=block_order,
                block_type=block_type,
                text=text_value,
                page_number=page_no,
                heading_level=heading_level,
                section_path=section_path,
                table_json=table_json,
                char_start=char_start,
                char_end=char_end,
                bbox=bbox,
                docling_ref=str(docling_ref)[:128] if docling_ref is not None else None,
            )
        )
        block_order += 1

    pages: list[ParsedPage] = []
    if extension == ".pdf":
        all_page_nums = sorted(set(page_dims.keys()) | set(page_texts.keys()))
        for pno in all_page_nums:
            content = "\n".join(page_texts.get(pno, []))
            width_pt, height_pt = page_dims.get(pno, (None, None))
            pages.append(
                ParsedPage(
                    page_number=pno,
                    text_content=content,
                    char_count=len(content),
                    width_pt=width_pt,
                    height_pt=height_pt,
                    ocr_used=ocr_used,
                    ocr_engine=ocr_engine if ocr_used else None,
                    has_images=pno in image_pages,
                )
            )

    page_count = len(pages) if extension == ".pdf" else None
    parsed = ParsedDocument(
        parser_name="docling",
        parser_version=parser_version,
        page_count=page_count,
        pages=pages,
        blocks=blocks,
        ocr_used=ocr_used,
        ocr_engine=ocr_engine if ocr_used else None,
        ocr_reason=ocr_reason,
    )
    return replace(parsed, summary=build_parse_summary(parsed))


def _preflight_pdf(path: Path, *, max_page_count: int) -> int:
    try:
        reader = PdfReader(str(path), strict=False)
    except (PdfReadError, Exception) as exc:
        raise DocumentParseError(
            "CORRUPT_FILE",
            "The PDF file could not be read or appears corrupted.",
        ) from exc

    if reader.is_encrypted:
        raise DocumentParseError(
            "PASSWORD_PROTECTED_PDF",
            "Password-protected or encrypted PDFs are not supported.",
        )

    page_count = len(reader.pages)
    if page_count <= 0:
        raise DocumentParseError("EMPTY_DOCUMENT_OUTPUT", "The PDF document contains no pages.")
    if page_count > max_page_count:
        raise DocumentParseError(
            "PAGE_LIMIT_EXCEEDED",
            f"PDF exceeds the maximum allowed page count of {max_page_count} pages.",
        )
    return page_count


class DoclingDocumentParser(DocumentParser):
    """
    Layout-aware Docling parser for PDF and DOCX with:
    - Fast digital PDF pass first (no unnecessary OCR).
    - Deterministic OCR triggering based on configured minimum chars/page.
    - RapidOCR as primary OCR engine, with real Tesseract fallback if RapidOCR
      fails or returns insufficient text.
    - Strict page-limit, timeout, and empty/malformed output guards.
    """

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        runner: Optional[DoclingRunner] = None,
    ) -> None:
        cfg = settings or get_settings()
        self.max_page_count = cfg.max_page_count
        self.ocr_enabled = cfg.ocr_enabled
        self.ocr_primary_engine = cfg.ocr_primary_engine
        self.ocr_fallback_engine = cfg.ocr_fallback_engine
        self.ocr_min_chars_per_page = cfg.ocr_min_chars_per_page
        self.timeout_seconds = cfg.docling_soft_timeout_seconds
        self.runner: DoclingRunner = runner or RealDoclingRunner()

    def _run_conversion(
        self,
        path: Path,
        *,
        extension: str,
        do_ocr: bool,
        ocr_engine: Optional[str],
        ocr_reason: Optional[str] = None,
    ) -> ParsedDocument:
        raw_doc, parser_version = run_with_timeout(
            lambda: self.runner.convert(
                path,
                extension=extension,
                do_ocr=do_ocr,
                ocr_engine=ocr_engine,
            ),
            self.timeout_seconds,
        )
        return extract_docling_document(
            raw_doc,
            extension=extension,
            parser_version=parser_version,
            ocr_used=do_ocr,
            ocr_engine=ocr_engine if do_ocr else None,
            ocr_reason=ocr_reason,
        )

    def _run_ocr_with_fallback(
        self,
        path: Path,
        *,
        extension: str,
        ocr_reason: Optional[str],
    ) -> ParsedDocument:
        engines: list[str] = [self.ocr_primary_engine]
        if (
            self.ocr_fallback_engine != "none"
            and self.ocr_fallback_engine not in engines
        ):
            engines.append(self.ocr_fallback_engine)

        last_error: Optional[DocumentParseError] = None
        for idx, engine_name in enumerate(engines):
            try:
                ocr_doc = self._run_conversion(
                    path,
                    extension=extension,
                    do_ocr=True,
                    ocr_engine=engine_name,
                    ocr_reason=ocr_reason,
                )
                if has_meaningful_content(ocr_doc):
                    return ocr_doc
                last_error = DocumentParseError(
                    "OCR_EMPTY_OUTPUT",
                    f"OCR engine '{engine_name}' produced no readable text.",
                )
            except SoftTimeLimitExceeded:
                raise
            except DocumentParseError as exc:
                if exc.error_code == "PARSER_TIMEOUT":
                    raise
                last_error = exc
            except Exception as exc:
                last_error = DocumentParseError(
                    "OCR_FAILED",
                    f"OCR engine '{engine_name}' failed to process the document.",
                    retryable=True,
                )
                logger.warning(
                    "OCR engine failed",
                    extra={
                        "ocr_engine": engine_name,
                        "error_type": type(exc).__name__,
                        "event": "document.ocr_engine_failed",
                    },
                )

            if idx + 1 < len(engines):
                logger.info(
                    "Falling back to secondary OCR engine",
                    extra={
                        "ocr_engine": engines[idx + 1],
                        "error_code": last_error.error_code if last_error else None,
                        "event": "document.ocr_fallback_triggered",
                    },
                )

        raise last_error or DocumentParseError(
            "OCR_FAILED",
            "All configured OCR engines failed to extract readable text.",
        )

    def parse_path(self, path: Path, *, extension: str) -> ParsedDocument:
        ext = extension.lower()
        if ext not in {".pdf", ".docx"}:
            raise DocumentParseError(
                "UNSUPPORTED_FILE_TYPE",
                f"Unsupported file extension '{ext}'.",
            )

        started = time.monotonic()
        if ext == ".pdf":
            _preflight_pdf(path, max_page_count=self.max_page_count)

        # Pass 1: Digital parsing (never runs OCR unnecessarily).
        try:
            digital_doc = self._run_conversion(
                path,
                extension=ext,
                do_ocr=False,
                ocr_engine=None,
            )
        except SoftTimeLimitExceeded:
            raise
        except DocumentParseError:
            raise
        except Exception as exc:
            logger.error(
                "Digital document parsing failed",
                extra={
                    "error_type": type(exc).__name__,
                    "event": "document.digital_parse_failed",
                },
            )
            raise DocumentParseError(
                "PARSER_INTERNAL_ERROR",
                "Failed to parse document structure.",
            ) from exc

        should_ocr, ocr_reason = needs_ocr_fallback(
            digital_doc,
            min_chars_per_page=self.ocr_min_chars_per_page,
            extension=ext,
        )

        final_doc = digital_doc
        if should_ocr and self.ocr_enabled:
            final_doc = self._run_ocr_with_fallback(
                path,
                extension=ext,
                ocr_reason=ocr_reason,
            )
        elif not has_meaningful_content(digital_doc):
            raise DocumentParseError(
                "EMPTY_DOCUMENT_OUTPUT",
                "Document contains no readable text content.",
            )

        elapsed_ms = int((time.monotonic() - started) * 1000)
        summary = build_parse_summary(final_doc)
        return replace(final_doc, duration_ms=elapsed_ms, summary=summary)
