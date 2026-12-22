from collections.abc import Sequence
from dataclasses import dataclass
import re
from typing import Any, Optional, Protocol


DEFAULT_TARGET_CHUNK_CHARS = 1600
DEFAULT_OVERLAP_CHARS = 200
DEFAULT_HARD_MAX_CHARS = 4000
DEFAULT_HEADING_SPLIT_MIN_CHARS = 400


class BlockLike(Protocol):
    """Structural interface satisfied by SQLAlchemy DocumentBlock instances."""

    id: Any
    block_order: int
    block_type: str
    text: str
    page_number: Optional[int]
    heading_level: Optional[int]
    section_path: Optional[str]
    char_start: Optional[int]
    char_end: Optional[int]
    bbox_json: Optional[dict[str, float]]


@dataclass(frozen=True)
class ChunkDraft:
    """Deterministic retrieval chunk derived from one or more DocumentBlock rows."""

    chunk_index: int
    text: str
    token_estimate: int
    page_start: Optional[int]
    page_end: Optional[int]
    section_path: Optional[str]
    source_block_ids: list[str]
    primary_bbox: Optional[dict[str, float]]
    char_start: Optional[int]
    char_end: Optional[int]


@dataclass(frozen=True)
class _Segment:
    block_id: str
    block_type: str
    text: str
    page_number: Optional[int]
    section_path: Optional[str]
    bbox_json: Optional[dict[str, float]]
    char_start: Optional[int]
    char_end: Optional[int]


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _non_ws_len(segments: Sequence[_Segment]) -> int:
    return sum(len("".join(seg.text.split())) for seg in segments)


def _joined_len(segments: Sequence[_Segment]) -> int:
    if not segments:
        return 0
    return sum(len(seg.text) for seg in segments) + (len(segments) - 1)


def _copy_bbox(bbox: Optional[dict[str, float]]) -> Optional[dict[str, float]]:
    if not bbox:
        return None
    return {str(k): float(v) for k, v in bbox.items()}


def _split_long_line(text: str, max_chars: int, overlap_chars: int) -> list[tuple[int, int, str]]:
    """Split a single long text segment into (start, end, slice) pieces preferring word breaks."""
    n = len(text)
    if n <= max_chars:
        return [(0, n, text)]

    pieces: list[tuple[int, int, str]] = []
    start = 0
    safe_overlap = min(max(overlap_chars, 0), max_chars // 2)

    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            split_at = text.rfind("\n", start, end)
            if split_at <= start:
                split_at = text.rfind(" ", start, end)
            if split_at > start:
                end = split_at

        piece = text[start:end].strip()
        if piece:
            # Compute trimmed relative offsets accurately.
            lead_trim = len(text[start:end]) - len(text[start:end].lstrip())
            piece_start = start + lead_trim
            piece_end = piece_start + len(piece)
            pieces.append((piece_start, piece_end, piece))

        if end >= n:
            break

        next_start = max(start + 1, end - safe_overlap)
        if next_start < end:
            # Align overlap start forward to a word boundary when possible.
            space_after = text.find(" ", next_start, end)
            if space_after != -1 and space_after + 1 < end:
                next_start = space_after + 1
        start = next_start

    return pieces


def _is_markdown_table_separator(line: str) -> bool:
    stripped = line.strip()
    if "-" not in stripped or "|" not in stripped:
        return False
    return bool(re.fullmatch(r"[\s|:\-]+", stripped))


def _split_oversized_table(
    text: str,
    max_chars: int,
    overlap_chars: int,
) -> list[tuple[int, int, str]]:
    """
    Split an oversized table strictly on newline row boundaries whenever possible.
    For Markdown pipe tables, repeats the header + separator rows on continuation
    chunks so downstream retrieval and QA retain column semantics.
    """
    raw_lines = text.splitlines(keepends=True)
    if len(raw_lines) <= 1:
        return _split_long_line(text, max_chars, overlap_chars)

    header_prefix = ""
    if (
        len(raw_lines) >= 3
        and "|" in raw_lines[0]
        and _is_markdown_table_separator(raw_lines[1])
    ):
        candidate_header = raw_lines[0] + raw_lines[1]
        if len(candidate_header) <= max_chars // 3:
            header_prefix = candidate_header

    pieces: list[tuple[int, int, str]] = []
    cur_lines: list[tuple[int, int, str]] = []
    cur_len = 0
    offset = 0

    def _flush() -> None:
        if not cur_lines:
            return
        start = cur_lines[0][0]
        end = cur_lines[-1][1]
        joined = "".join(t for _, _, t in cur_lines).strip()
        if not joined:
            return
        if pieces and header_prefix and not joined.startswith(header_prefix.strip()):
            joined = (header_prefix + joined).strip()
        pieces.append((start, end, joined))

    for raw_line in raw_lines:
        line_start = offset
        line_end = offset + len(raw_line)
        offset = line_end
        stripped = raw_line.strip()
        if not stripped:
            continue

        if len(raw_line) > max_chars:
            _flush()
            cur_lines = []
            cur_len = 0
            for rs, re_pos, sub in _split_long_line(raw_line.rstrip("\r\n"), max_chars, overlap_chars):
                if pieces and header_prefix and len(header_prefix) + len(sub) <= max_chars:
                    sub = (header_prefix + sub).strip()
                pieces.append((line_start + rs, line_start + re_pos, sub))
            continue

        effective_max = (
            max_chars - len(header_prefix)
            if (pieces and header_prefix)
            else max_chars
        )
        if cur_lines and cur_len + len(raw_line) > effective_max:
            _flush()
            cur_lines = []
            cur_len = 0

        cur_lines.append((line_start, line_end, raw_line))
        cur_len += len(raw_line)

    _flush()
    return pieces


def _split_block_into_segments(
    block: BlockLike,
    *,
    hard_max_chars: int,
    overlap_chars: int,
) -> list[_Segment]:
    cleaned = (block.text or "").strip()
    if not cleaned:
        return []

    block_id = str(block.id)
    bbox = _copy_bbox(block.bbox_json)
    if len(cleaned) <= hard_max_chars:
        return [
            _Segment(
                block_id=block_id,
                block_type=block.block_type,
                text=cleaned,
                page_number=block.page_number,
                section_path=block.section_path,
                bbox_json=bbox,
                char_start=block.char_start,
                char_end=block.char_end,
            )
        ]

    if block.block_type == "table":
        parts = _split_oversized_table(cleaned, hard_max_chars, overlap_chars)
    else:
        parts = _split_long_line(cleaned, hard_max_chars, overlap_chars)

    segments: list[_Segment] = []
    for rel_start, rel_end, part_text in parts:
        c_start = (block.char_start + rel_start) if block.char_start is not None else None
        c_end = (block.char_start + rel_end) if block.char_start is not None else None
        segments.append(
            _Segment(
                block_id=block_id,
                block_type=block.block_type,
                text=part_text,
                page_number=block.page_number,
                section_path=block.section_path,
                bbox_json=bbox,
                char_start=c_start,
                char_end=c_end,
            )
        )
    return segments


def _build_overlap_segments(
    segments: Sequence[_Segment],
    *,
    overlap_chars: int,
) -> list[_Segment]:
    """
    Build trailing overlap preferring whole block boundaries.
    Skips tables to avoid duplicating large tabular blocks across chunks.
    """
    if overlap_chars <= 0 or not segments:
        return []

    chosen: list[_Segment] = []
    total = 0
    for seg in reversed(segments):
        if seg.block_type == "table":
            break
        added = len(seg.text) if not chosen else len(seg.text) + 1
        if total + added <= overlap_chars:
            chosen.append(seg)
            total += added
        elif not chosen:
            # Last block exceeds overlap_chars: keep whole block if reasonably sized
            # (<= 2x overlap), otherwise slice its tail on a word boundary.
            if len(seg.text) <= overlap_chars * 2:
                chosen.append(seg)
            else:
                tail_start = max(0, len(seg.text) - overlap_chars)
                space_idx = seg.text.find(" ", tail_start)
                if space_idx != -1 and space_idx + 1 < len(seg.text):
                    tail_start = space_idx + 1
                tail_text = seg.text[tail_start:].strip()
                if tail_text:
                    c_start = (seg.char_start + tail_start) if seg.char_start is not None else None
                    chosen.append(
                        _Segment(
                            block_id=seg.block_id,
                            block_type=seg.block_type,
                            text=tail_text,
                            page_number=seg.page_number,
                            section_path=seg.section_path,
                            bbox_json=seg.bbox_json,
                            char_start=c_start,
                            char_end=seg.char_end,
                        )
                    )
            break
        else:
            break

    chosen.reverse()
    return chosen


def _emit_chunk(chunk_index: int, segments: Sequence[_Segment]) -> ChunkDraft:
    text = "\n".join(seg.text for seg in segments)

    page_nums = [seg.page_number for seg in segments if seg.page_number is not None]
    page_start = min(page_nums) if page_nums else None
    page_end = max(page_nums) if page_nums else None

    seen_ids: set[str] = set()
    source_block_ids: list[str] = []
    for seg in segments:
        if seg.block_id not in seen_ids:
            seen_ids.add(seg.block_id)
            source_block_ids.append(seg.block_id)

    section_path = next((seg.section_path for seg in segments if seg.section_path), None)
    primary_bbox = _copy_bbox(next((seg.bbox_json for seg in segments if seg.bbox_json), None))

    char_start: Optional[int] = None
    char_end: Optional[int] = None
    if page_start is not None and page_start == page_end:
        starts = [seg.char_start for seg in segments if seg.char_start is not None]
        ends = [seg.char_end for seg in segments if seg.char_end is not None]
        if starts and ends:
            char_start = min(starts)
            char_end = max(ends)
    elif segments[0].char_start is not None and segments[-1].char_end is not None:
        char_start = segments[0].char_start
        char_end = segments[-1].char_end

    return ChunkDraft(
        chunk_index=chunk_index,
        text=text,
        token_estimate=_estimate_tokens(text),
        page_start=page_start,
        page_end=page_end,
        section_path=section_path,
        source_block_ids=source_block_ids,
        primary_bbox=primary_bbox,
        char_start=char_start,
        char_end=char_end,
    )


def build_chunks_from_blocks(
    blocks: Sequence[BlockLike],
    *,
    target_chars: int = DEFAULT_TARGET_CHUNK_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
    hard_max_chars: int = DEFAULT_HARD_MAX_CHARS,
    heading_split_min_chars: int = DEFAULT_HEADING_SPLIT_MIN_CHARS,
) -> list[ChunkDraft]:
    """
    Deterministically group ordered DocumentBlock records into retrieval chunks.

    - Processes blocks in `(block_order, str(id))` order; skips empty blocks.
    - Groups contiguous blocks targeting `target_chars` (~1600 chars).
    - Starts a new chunk at major headings (`heading_level <= 2`) when the current
      chunk already holds at least `heading_split_min_chars` non-whitespace chars.
    - Keeps tables intact unless a single table exceeds `hard_max_chars` (~4000 chars),
      in which case it splits strictly on row boundaries whenever possible.
    - Adds ~`overlap_chars` trailing overlap on size-triggered splits (preferring whole
      block boundaries); no overlap is carried across major heading transitions.
    - Preserves PDF page ranges, bounding boxes, character offsets, section path, and
      source block IDs; leaves page fields as `None` for unpaginated DOCX blocks.
    """
    if target_chars <= 0 or hard_max_chars < target_chars:
        raise ValueError("Require 0 < target_chars <= hard_max_chars.")

    ordered = sorted(blocks, key=lambda b: (b.block_order, str(b.id)))
    chunks: list[ChunkDraft] = []
    buffer: list[_Segment] = []

    def _flush(*, keep_overlap: bool, next_seg_len: int = 0) -> None:
        nonlocal buffer
        if not buffer:
            return
        chunks.append(_emit_chunk(len(chunks), buffer))
        if keep_overlap:
            overlap = _build_overlap_segments(buffer, overlap_chars=overlap_chars)
            # Only carry overlap if adding the next segment won't immediately overflow.
            if overlap and next_seg_len > 0 and (_joined_len(overlap) + 1 + next_seg_len <= hard_max_chars):
                buffer = overlap
            else:
                buffer = []
        else:
            buffer = []

    for block in ordered:
        block_text = (block.text or "").strip()
        if not block_text:
            continue

        is_major_heading = (
            block.block_type == "heading"
            and block.heading_level is not None
            and block.heading_level <= 2
        )

        # Oversized single block (e.g. giant table or huge paragraph)
        if len(block_text) > hard_max_chars:
            pending_headings: list[_Segment] = []
            if (
                buffer
                and _non_ws_len(buffer) <= 200
                and all(s.block_type == "heading" for s in buffer)
            ):
                pending_headings = buffer
                buffer = []
            else:
                _flush(keep_overlap=False)

            split_segments = _split_block_into_segments(
                block, hard_max_chars=hard_max_chars, overlap_chars=overlap_chars
            )
            for idx, seg in enumerate(split_segments):
                if idx == 0 and pending_headings:
                    chunks.append(_emit_chunk(len(chunks), pending_headings + [seg]))
                else:
                    chunks.append(_emit_chunk(len(chunks), [seg]))
            continue

        segments = _split_block_into_segments(
            block, hard_max_chars=hard_max_chars, overlap_chars=overlap_chars
        )
        if not segments:
            continue
        seg = segments[0]

        if is_major_heading and buffer and _non_ws_len(buffer) >= heading_split_min_chars:
            _flush(keep_overlap=False)
        elif buffer and (_joined_len(buffer) + 1 + len(seg.text) > target_chars):
            # Keep heading splits and large intact tables clean without partial-prose overlap.
            keep_overlap = not is_major_heading and not (
                seg.block_type == "table" and len(seg.text) >= target_chars
            )
            _flush(keep_overlap=keep_overlap, next_seg_len=len(seg.text))

        buffer.append(seg)

    _flush(keep_overlap=False)
    return chunks
