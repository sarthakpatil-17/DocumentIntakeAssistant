from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.chunking import (
    DEFAULT_HARD_MAX_CHARS,
    DEFAULT_OVERLAP_CHARS,
    DEFAULT_TARGET_CHUNK_CHARS,
    build_chunks_from_blocks,
)


def _blk(
    order: int,
    text: str,
    *,
    block_type: str = "paragraph",
    page_number: int | None = 1,
    heading_level: int | None = None,
    section_path: str | None = None,
    char_start: int | None = None,
    char_end: int | None = None,
    bbox_json: dict[str, float] | None = None,
    block_id: str | None = None,
):
    return SimpleNamespace(
        id=block_id or str(uuid4()),
        block_order=order,
        block_type=block_type,
        text=text,
        page_number=page_number,
        heading_level=heading_level,
        section_path=section_path,
        char_start=char_start,
        char_end=char_end,
        bbox_json=bbox_json,
    )


def test_deterministic_output_and_ordering_regardless_of_input_order():
    b0 = _blk(0, "Section 1 Introduction", block_type="heading", heading_level=1, section_path="Section 1 Introduction", page_number=1, char_start=0, char_end=22, bbox_json={"x0": 0.1, "y0": 0.1, "x1": 0.9, "y1": 0.15}, block_id="00000000-0000-0000-0000-000000000001")
    b1 = _blk(1, "Alpha clause. " * 20, section_path="Section 1 Introduction", page_number=1, char_start=23, char_end=303, block_id="00000000-0000-0000-0000-000000000002")
    b2 = _blk(2, "Beta clause. " * 20, section_path="Section 1 Introduction", page_number=2, char_start=0, char_end=260, block_id="00000000-0000-0000-0000-000000000003")

    chunks_a = build_chunks_from_blocks([b0, b1, b2])
    chunks_b = build_chunks_from_blocks([b2, b0, b1])

    assert chunks_a == chunks_b
    assert len(chunks_a) == 1
    c = chunks_a[0]
    assert c.chunk_index == 0
    assert c.page_start == 1
    assert c.page_end == 2
    assert c.section_path == "Section 1 Introduction"
    assert c.source_block_ids == [b0.id, b1.id, b2.id]
    assert c.primary_bbox == {"x0": 0.1, "y0": 0.1, "x1": 0.9, "y1": 0.15}
    assert c.token_estimate == max(1, len(c.text) // 4)


def test_major_heading_boundary_split_and_no_cross_heading_overlap():
    h1 = _blk(0, "1. Definitions", block_type="heading", heading_level=1, section_path="1. Definitions")
    p1 = _blk(1, "Confidential Information means any non-public technical data. " * 10, section_path="1. Definitions")
    h2 = _blk(2, "2. Term and Termination", block_type="heading", heading_level=2, section_path="2. Term and Termination")
    p2 = _blk(3, "This Agreement remains effective for three years.", section_path="2. Term and Termination")

    chunks = build_chunks_from_blocks([h1, p1, h2, p2])
    assert len(chunks) == 2
    assert chunks[0].section_path == "1. Definitions"
    assert chunks[1].section_path == "2. Term and Termination"
    assert chunks[1].text.startswith("2. Term and Termination")
    # Ensure no block overlap crossed the major heading boundary
    assert set(chunks[0].source_block_ids).isdisjoint(set(chunks[1].source_block_ids))


def test_minor_heading_or_short_chunk_does_not_force_split():
    h1 = _blk(0, "1. Intro", block_type="heading", heading_level=1, section_path="1. Intro")
    p1 = _blk(1, "Short intro.", section_path="1. Intro")
    h2 = _blk(2, "2. Scope", block_type="heading", heading_level=2, section_path="2. Scope")
    p2 = _blk(3, "Details follow here.", section_path="2. Scope")

    chunks = build_chunks_from_blocks([h1, p1, h2, p2])
    assert len(chunks) == 1
    assert chunks[0].source_block_ids == [h1.id, p1.id, h2.id, p2.id]


def test_chunk_overlap_prefers_block_boundaries_on_size_splits():
    blocks = [
        _blk(i, f"Paragraph {i}: " + ("clause text " * 14).strip(), page_number=(i // 3) + 1)
        for i in range(15)
    ]
    valid_ids = {b.id for b in blocks}

    chunks = build_chunks_from_blocks(
        blocks,
        target_chars=DEFAULT_TARGET_CHUNK_CHARS,
        overlap_chars=DEFAULT_OVERLAP_CHARS,
    )
    assert len(chunks) >= 2
    for idx, ch in enumerate(chunks):
        assert ch.chunk_index == idx
        assert ch.source_block_ids
        assert set(ch.source_block_ids).issubset(valid_ids)
        assert ch.page_start is not None and ch.page_end is not None
        assert ch.page_end >= ch.page_start

    # Adjacent size-split chunks share at least one overlapping trailing block.
    overlap_ids = set(chunks[0].source_block_ids) & set(chunks[1].source_block_ids)
    assert len(overlap_ids) >= 1


def test_table_kept_intact_up_to_hard_max_and_split_on_rows_when_oversized():
    intro = _blk(0, "Pricing summary below. " * 25, page_number=1)
    # ~2400 chars: exceeds target (1600) but below hard_max (4000) -> MUST remain intact in one chunk
    medium_table_rows = ["Item | Price | Notes"] + [f"Service {i:02d} | $1000 | Standard annual fee" for i in range(60)]
    medium_table_text = "\n".join(medium_table_rows)
    assert DEFAULT_TARGET_CHUNK_CHARS < len(medium_table_text) < DEFAULT_HARD_MAX_CHARS
    tbl = _blk(1, medium_table_text, block_type="table", page_number=2)

    chunks = build_chunks_from_blocks([intro, tbl])
    assert len(chunks) == 2
    assert chunks[1].text == medium_table_text
    assert chunks[1].source_block_ids == [tbl.id]
    assert chunks[1].page_start == 2 and chunks[1].page_end == 2

    # Oversized table (> 4000 chars): splits cleanly on newline row boundaries (no torn rows)
    big_rows = [f"ROW-{i:03d} | Obligation description for schedule line item {i:03d} | 30 days" for i in range(100)]
    big_table = _blk(0, "\n".join(big_rows), block_type="table", page_number=3, char_start=100, char_end=100 + len("\n".join(big_rows)))
    assert len(big_table.text) > DEFAULT_HARD_MAX_CHARS

    big_chunks = build_chunks_from_blocks([big_table])
    assert len(big_chunks) >= 2
    for ch in big_chunks:
        assert len(ch.text) <= DEFAULT_HARD_MAX_CHARS
        assert ch.source_block_ids == [big_table.id]
        assert ch.page_start == 3 and ch.page_end == 3
        for line in ch.text.splitlines():
            assert line.startswith("ROW-")
            assert line.endswith("30 days")


def test_docx_unpaginated_content_keeps_page_and_bbox_none():
    blocks = [
        _blk(0, "Non-Disclosure Agreement", block_type="heading", heading_level=1, page_number=None, section_path="Non-Disclosure Agreement"),
        _blk(1, "Receiving Party agrees to protect all confidential materials.", page_number=None, section_path="Non-Disclosure Agreement"),
    ]
    chunks = build_chunks_from_blocks(blocks)
    assert len(chunks) == 1
    assert chunks[0].page_start is None
    assert chunks[0].page_end is None
    assert chunks[0].primary_bbox is None
    assert chunks[0].char_start is None
    assert chunks[0].char_end is None
    assert chunks[0].source_block_ids == [b.id for b in blocks]


def test_empty_blocks_skipped_and_oversized_paragraph_splits_cleanly():
    empty_blocks = [_blk(0, ""), _blk(1, "   \n\t  ")]
    assert build_chunks_from_blocks(empty_blocks) == []

    long_para = _blk(
        2,
        " ".join(f"word{i}" for i in range(1200)),
        page_number=4,
        char_start=0,
        char_end=10000,
        bbox_json={"x0": 0.05, "y0": 0.1, "x1": 0.95, "y1": 0.9},
    )
    assert len(long_para.text) > DEFAULT_HARD_MAX_CHARS

    chunks = build_chunks_from_blocks([empty_blocks[0], empty_blocks[1], long_para])
    assert len(chunks) >= 2
    for ch in chunks:
        assert len(ch.text) <= DEFAULT_HARD_MAX_CHARS
        assert ch.source_block_ids == [long_para.id]
        assert ch.page_start == 4 and ch.page_end == 4
        assert ch.primary_bbox == {"x0": 0.05, "y0": 0.1, "x1": 0.95, "y1": 0.9}
        assert ch.char_start is not None and ch.char_end is not None and ch.char_end > ch.char_start


def test_invalid_chunk_config_rejected():
    with pytest.raises(ValueError):
        build_chunks_from_blocks([], target_chars=0)
    with pytest.raises(ValueError):
        build_chunks_from_blocks([], target_chars=2000, hard_max_chars=1000)
