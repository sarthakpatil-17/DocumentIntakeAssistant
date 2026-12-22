import io
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Optional

from pypdf import PdfWriter
import pytest

from app.core.config import Settings
from app.services.parsing import (
    DoclingDocumentParser,
    DocumentParseError,
    FakeDocumentParser,
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
    extract_docling_document,
    needs_ocr_fallback,
    normalize_bbox,
)


def _make_pdf_bytes(page_count: int = 1, *, password: Optional[str] = None) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=612, height=792)
    if password:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _bbox(l: float, b: float, r: float, t: float, origin: str = "BOTTOMLEFT"):
    return SimpleNamespace(l=l, b=b, r=r, t=t, coord_origin=origin)


def _prov(page_no: int, bbox=None):
    return [SimpleNamespace(page_no=page_no, bbox=bbox)]


class _MockTableItem:
    def __init__(self, rows: list[list[str]], page_no: int = 1, bbox=None, self_ref="#/tables/0"):
        self.label = "table"
        self.prov = _prov(page_no, bbox)
        self.self_ref = self_ref
        self.data = SimpleNamespace(
            grid=[[SimpleNamespace(text=c) for c in r] for r in rows]
        )

    def export_to_markdown(self, doc=None):
        lines = [" | ".join(self.data.grid[0][i].text for i in range(len(self.data.grid[0])))]
        for row in self.data.grid[1:]:
            lines.append(" | ".join(cell.text for cell in row))
        return "\n".join(lines)


class _MockDoclingDoc:
    def __init__(self, items: list, pages: dict | None = None):
        self._items = items
        self.pages = pages or {
            1: SimpleNamespace(size=SimpleNamespace(width=612.0, height=792.0)),
            2: SimpleNamespace(size=SimpleNamespace(width=612.0, height=792.0)),
        }

    def iterate_items(self):
        return [(item, 0) for item in self._items]


class _ScriptedDoclingRunner:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []

    def convert(self, path: Path, *, extension: str, do_ocr: bool, ocr_engine: Optional[str]):
        self.calls.append(
            {
                "path": path,
                "exists": path.exists(),
                "extension": extension,
                "do_ocr": do_ocr,
                "ocr_engine": ocr_engine,
            }
        )
        return self._handler(path, extension=extension, do_ocr=do_ocr, ocr_engine=ocr_engine)


def _rich_multipage_doc():
    return _MockDoclingDoc(
        items=[
            SimpleNamespace(
                label="title",
                text="Master Services Agreement",
                prov=_prov(1, _bbox(72, 700, 540, 740)),
                self_ref="#/texts/0",
            ),
            SimpleNamespace(
                label="section_header",
                level=2,
                text="1. Payment Terms",
                prov=_prov(1, _bbox(72, 620, 300, 650)),
                self_ref="#/texts/1",
            ),
            SimpleNamespace(
                label="text",
                text="Client shall pay all undisputed invoices within thirty (30) days of receipt at the address listed in Exhibit A.",
                prov=_prov(1, _bbox(72, 540, 540, 600)),
                self_ref="#/texts/2",
            ),
            SimpleNamespace(
                label="list_item",
                text="Invoices must be delivered electronically in PDF format with itemized line items.",
                prov=_prov(2, _bbox(90, 680, 540, 710)),
                self_ref="#/texts/3",
            ),
            _MockTableItem(
                rows=[["Milestone", "Amount"], ["Phase 1", "$10,000"], ["Phase 2", "$15,000"]],
                page_no=2,
                bbox=_bbox(72, 500, 540, 640),
            ),
        ]
    )


def _empty_scanned_doc():
    return _MockDoclingDoc(
        items=[
            SimpleNamespace(
                label="picture",
                text="",
                prov=_prov(1, _bbox(0, 0, 612, 792)),
                self_ref="#/pictures/0",
            )
        ],
        pages={1: SimpleNamespace(size=SimpleNamespace(width=612.0, height=792.0))},
    )


def _ocr_recovered_doc():
    return _MockDoclingDoc(
        items=[
            SimpleNamespace(
                label="text",
                text="This Mutual Non-Disclosure Agreement is entered into as of January 1, 2026 between Alpha Corp and Beta LLC.",
                prov=_prov(1, _bbox(60, 650, 550, 720)),
                self_ref="#/texts/0",
            )
        ],
        pages={1: SimpleNamespace(size=SimpleNamespace(width=612.0, height=792.0))},
    )


# ---------------------------------------------------------------------------
# Geometry & OCR Heuristic Tests
# ---------------------------------------------------------------------------
def test_normalize_bbox_bottomleft_and_topleft():
    bl = normalize_bbox(61.2, 79.2, 306.0, 158.4, 612.0, 792.0, coord_origin="BOTTOMLEFT")
    assert bl is not None
    assert bl.to_dict() == {"x0": 0.1, "y0": 0.8, "x1": 0.5, "y1": 0.9}

    tl = normalize_bbox(61.2, 79.2, 306.0, 158.4, 612.0, 792.0, coord_origin="TOPLEFT")
    assert tl is not None
    assert tl.to_dict() == {"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.2}

    # Clamped & invalid dims
    assert normalize_bbox(-10, -10, 999, 999, 100, 100, coord_origin="TOPLEFT").to_dict() == {
        "x0": 0.0,
        "y0": 0.0,
        "x1": 1.0,
        "y1": 1.0,
    }
    assert normalize_bbox(10, 10, 20, 20, None, 100) is None
    assert normalize_bbox(10, 10, 10, 20, 100, 100) is None


def test_needs_ocr_fallback_rules():
    digital = ParsedDocument(
        parser_name="docling",
        parser_version="2.0",
        page_count=1,
        pages=[ParsedPage(page_number=1, text_content="x" * 120, char_count=120, has_images=True)],
        blocks=[],
    )
    assert needs_ocr_fallback(digital, min_chars_per_page=50, extension=".pdf") == (False, None)
    assert needs_ocr_fallback(digital, min_chars_per_page=50, extension=".docx") == (False, None)

    low_density = ParsedDocument(
        parser_name="docling",
        parser_version="2.0",
        page_count=1,
        pages=[ParsedPage(page_number=1, text_content="hi", char_count=2)],
        blocks=[],
    )
    assert needs_ocr_fallback(low_density, min_chars_per_page=50, extension=".pdf") == (
        True,
        "low_text_density",
    )

    mixed_scan = ParsedDocument(
        parser_name="docling",
        parser_version="2.0",
        page_count=2,
        pages=[
            ParsedPage(page_number=1, text_content="x" * 300, char_count=300),
            ParsedPage(page_number=2, text_content="", char_count=0, has_images=True),
        ],
        blocks=[],
    )
    assert needs_ocr_fallback(mixed_scan, min_chars_per_page=50, extension=".pdf") == (
        True,
        "image_page_low_text",
    )


# ---------------------------------------------------------------------------
# Digital PDF, Scanned PDF + RapidOCR, Tesseract Fallback & DOCX Tests
# ---------------------------------------------------------------------------
def test_digital_multipage_pdf_skips_ocr_and_preserves_structure():
    settings = Settings(_env_file=None, ocr_min_chars_per_page=50)
    runner = _ScriptedDoclingRunner(lambda *a, **kw: (_rich_multipage_doc(), "2.159.1"))
    parser = DoclingDocumentParser(settings=settings, runner=runner)

    doc = parser.parse_bytes(_make_pdf_bytes(page_count=2), filename="msa.pdf", extension=".pdf")

    # Fast digital pass ONLY — OCR must NOT run!
    assert len(runner.calls) == 1
    assert runner.calls[0]["do_ocr"] is False
    assert doc.ocr_used is False
    assert doc.ocr_engine is None
    assert doc.page_count == 2
    assert len(doc.pages) == 2
    assert doc.pages[0].width_pt == 612.0
    assert doc.pages[0].height_pt == 792.0

    # Verify headings, section_path, paragraph, list item, table, and bboxes
    assert [b.block_type for b in doc.blocks] == [
        "heading",
        "heading",
        "paragraph",
        "list_item",
        "table",
    ]
    assert doc.blocks[0].heading_level == 1
    assert doc.blocks[1].heading_level == 2
    assert doc.blocks[2].section_path == "Master Services Agreement > 1. Payment Terms"
    assert doc.blocks[4].table_json is not None
    assert doc.blocks[4].table_json["headers"] == ["Milestone", "Amount"]
    assert doc.blocks[4].table_json["row_count"] == 3
    assert doc.blocks[0].bbox is not None
    assert 0.0 <= doc.blocks[0].bbox.y0 < doc.blocks[0].bbox.y1 <= 1.0
    assert doc.summary["table_count"] == 1
    assert doc.summary["heading_count"] == 2

    # Ephemeral temp file cleaned up after parse_bytes returned
    assert not runner.calls[0]["path"].exists()


def test_scanned_pdf_uses_rapidocr_primary():
    settings = Settings(_env_file=None, ocr_min_chars_per_page=50, ocr_primary_engine="rapidocr")

    def handler(path, *, extension, do_ocr, ocr_engine):
        if not do_ocr:
            return _empty_scanned_doc(), "2.159.1"
        if ocr_engine == "rapidocr":
            return _ocr_recovered_doc(), "2.159.1"
        raise AssertionError("Tesseract fallback should not run when RapidOCR succeeds!")

    runner = _ScriptedDoclingRunner(handler)
    parser = DoclingDocumentParser(settings=settings, runner=runner)
    doc = parser.parse_bytes(_make_pdf_bytes(page_count=1), filename="scan.pdf", extension=".pdf")

    assert [(c["do_ocr"], c["ocr_engine"]) for c in runner.calls] == [
        (False, None),
        (True, "rapidocr"),
    ]
    assert doc.ocr_used is True
    assert doc.ocr_engine == "rapidocr"
    assert doc.ocr_reason == "low_text_density"
    assert doc.pages[0].ocr_used is True
    assert doc.pages[0].ocr_engine == "rapidocr"
    assert "Mutual Non-Disclosure Agreement" in doc.blocks[0].text


def test_tesseract_fallback_runs_when_rapidocr_fails():
    settings = Settings(
        _env_file=None,
        ocr_min_chars_per_page=50,
        ocr_primary_engine="rapidocr",
        ocr_fallback_engine="tesseract",
    )

    def handler(path, *, extension, do_ocr, ocr_engine):
        if not do_ocr:
            return _empty_scanned_doc(), "2.159.1"
        if ocr_engine == "rapidocr":
            raise RuntimeError("ONNX runtime failed")
        if ocr_engine == "tesseract":
            return _ocr_recovered_doc(), "2.159.1"
        raise AssertionError(f"Unexpected engine: {ocr_engine}")

    runner = _ScriptedDoclingRunner(handler)
    parser = DoclingDocumentParser(settings=settings, runner=runner)
    doc = parser.parse_bytes(_make_pdf_bytes(page_count=1), filename="scan.pdf", extension=".pdf")

    assert [(c["do_ocr"], c["ocr_engine"]) for c in runner.calls] == [
        (False, None),
        (True, "rapidocr"),
        (True, "tesseract"),
    ]
    assert doc.ocr_used is True
    assert doc.ocr_engine == "tesseract"
    assert "Alpha Corp" in doc.blocks[0].text


def test_scanned_pdf_fails_cleanly_when_both_ocr_engines_empty_or_fail():
    settings = Settings(_env_file=None, ocr_min_chars_per_page=50)
    runner = _ScriptedDoclingRunner(lambda *a, **kw: (_empty_scanned_doc(), "2.159.1"))
    parser = DoclingDocumentParser(settings=settings, runner=runner)

    with pytest.raises(DocumentParseError) as exc:
        parser.parse_bytes(_make_pdf_bytes(page_count=1), filename="blank_scan.pdf", extension=".pdf")
    assert exc.value.error_code == "OCR_EMPTY_OUTPUT"
    assert not runner.calls[0]["path"].exists()


def test_docx_parsing_skips_ocr_and_keeps_unpaginated_honesty():
    settings = Settings(_env_file=None)
    runner = _ScriptedDoclingRunner(lambda *a, **kw: (_rich_multipage_doc(), "2.159.1"))
    parser = DoclingDocumentParser(settings=settings, runner=runner)

    doc = parser.parse_bytes(b"PK\x03\x04dummy-docx-bytes", filename="contract.docx", extension=".docx")
    assert len(runner.calls) == 1
    assert runner.calls[0]["do_ocr"] is False
    assert doc.ocr_used is False
    assert doc.page_count is None
    assert doc.pages == []
    assert all(b.page_number is None and b.bbox is None for b in doc.blocks)
    assert doc.summary["table_count"] == 1
    assert not runner.calls[0]["path"].exists()


def test_empty_malformed_timeout_and_preflight_errors_clean_up_temp_files():
    # Malformed parser payload
    with pytest.raises(DocumentParseError) as exc:
        extract_docling_document(object(), extension=".pdf", parser_version="2.0")
    assert exc.value.error_code == "PARSER_INTERNAL_ERROR"

    # Timeout
    settings = Settings(_env_file=None, docling_soft_timeout_seconds=1)

    def slow_handler(*a, **kw):
        time.sleep(2.5)
        return _rich_multipage_doc(), "2.159.1"

    runner = _ScriptedDoclingRunner(slow_handler)
    parser = DoclingDocumentParser(settings=settings, runner=runner)
    with pytest.raises(DocumentParseError) as exc:
        parser.parse_bytes(_make_pdf_bytes(page_count=1), filename="slow.pdf", extension=".pdf")
    assert exc.value.error_code == "PARSER_TIMEOUT"
    assert exc.value.retryable is True
    assert not runner.calls[0]["path"].exists()

    # Encrypted PDF pre-flight
    with pytest.raises(DocumentParseError) as exc:
        parser.parse_bytes(_make_pdf_bytes(page_count=1, password="secret"), filename="enc.pdf", extension=".pdf")
    assert exc.value.error_code == "PASSWORD_PROTECTED_PDF"

    # Page limit pre-flight
    small_limit_parser = DoclingDocumentParser(
        settings=Settings(_env_file=None, max_page_count=2),
        runner=runner,
    )
    with pytest.raises(DocumentParseError) as exc:
        small_limit_parser.parse_bytes(_make_pdf_bytes(page_count=3), filename="many.pdf", extension=".pdf")
    assert exc.value.error_code == "PAGE_LIMIT_EXCEEDED"

    # FakeDocumentParser temp cleanup on error
    fake = FakeDocumentParser(error=DocumentParseError("CORRUPT_FILE", "bad file"))
    with pytest.raises(DocumentParseError):
        fake.parse_bytes(b"%PDF-1.4", filename="x.pdf", extension=".pdf")
    assert not fake.calls[0][0].exists()


def test_real_docling_runner_configures_tesseract_eng_lang(monkeypatch, tmp_path: Path):
    """Regression test: RealDoclingRunner must pass lang=['eng'] to TesseractCliOcrOptions."""
    import sys
    import types

    from app.services.parsing.docling_parser import RealDoclingRunner

    captured: dict = {}

    class _FakeInputFormat:
        PDF = "pdf"

    class _FakePdfPipelineOptions:
        def __init__(self):
            self.do_table_structure = False
            self.do_ocr = False
            self.ocr_options = None

    class _FakeRapidOcrOptions:
        pass

    class _FakeTesseractCliOcrOptions:
        def __init__(self, **kwargs):
            captured["tesseract_kwargs"] = kwargs
            self.lang = kwargs.get("lang")

    class _FakePdfFormatOption:
        def __init__(self, pipeline_options):
            captured["pipeline_options"] = pipeline_options
            self.pipeline_options = pipeline_options

    class _FakeDocumentConverter:
        def __init__(self, format_options=None):
            captured["format_options"] = format_options

        def convert(self, path: str):
            return SimpleNamespace(document=_ocr_recovered_doc())

    base_models = types.ModuleType("docling.datamodel.base_models")
    base_models.InputFormat = _FakeInputFormat
    pipeline_opts = types.ModuleType("docling.datamodel.pipeline_options")
    pipeline_opts.PdfPipelineOptions = _FakePdfPipelineOptions
    pipeline_opts.RapidOcrOptions = _FakeRapidOcrOptions
    pipeline_opts.TesseractCliOcrOptions = _FakeTesseractCliOcrOptions
    converter_mod = types.ModuleType("docling.document_converter")
    converter_mod.DocumentConverter = _FakeDocumentConverter
    converter_mod.PdfFormatOption = _FakePdfFormatOption

    monkeypatch.setitem(sys.modules, "docling", types.ModuleType("docling"))
    monkeypatch.setitem(sys.modules, "docling.datamodel", types.ModuleType("docling.datamodel"))
    monkeypatch.setitem(sys.modules, "docling.datamodel.base_models", base_models)
    monkeypatch.setitem(sys.modules, "docling.datamodel.pipeline_options", pipeline_opts)
    monkeypatch.setitem(sys.modules, "docling.document_converter", converter_mod)

    dummy_pdf = tmp_path / "scan.pdf"
    dummy_pdf.write_bytes(_make_pdf_bytes(page_count=1))

    doc, _ver = RealDoclingRunner().convert(
        dummy_pdf,
        extension=".pdf",
        do_ocr=True,
        ocr_engine="tesseract",
    )
    assert doc is not None
    assert captured["tesseract_kwargs"] == {"lang": ["eng"]}
    assert captured["pipeline_options"].do_ocr is True
    assert captured["pipeline_options"].ocr_options.lang == ["eng"]
