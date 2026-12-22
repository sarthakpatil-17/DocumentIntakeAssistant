from collections import Counter
from dataclasses import dataclass
import math
import re
from typing import Literal, Optional
from uuid import UUID

from pgvector.sqlalchemy import Vector as PG_VECTOR
from sqlalchemy import Float, Text, bindparam, case, cast, func, literal_column, select
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.orm import Session, defer

from app.db.models import (
    Document,
    DocumentChunk,
    DocumentStatus,
    DocumentVersion,
    Workspace,
)
from app.schemas.document import SearchResponse, SearchResultItem
from app.services.audit import record_audit_event
from app.services.embeddings import (
    EmbeddingError,
    EmbeddingProvider,
    assert_cloud_embeddings_allowed,
)


DEFAULT_RRF_K = 60
_VALID_SEARCH_MODES = frozenset({"hybrid", "semantic", "keyword"})
_FTS_NORMALIZATION_BM25_STYLE = 1 | 32  # divide by 1+log(length), then rank/(rank+1) into [0, 1)
_PHRASE_BOOST_WEIGHT = 0.25

_SEARCH_VECTOR_COL = literal_column("document_chunks.search_vector")

_SQLITE_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "do", "does",
        "for", "from", "had", "has", "have", "in", "into", "is", "it", "no",
        "not", "of", "on", "or", "such", "that", "the", "their", "then",
        "there", "these", "they", "this", "to", "was", "what", "when", "where",
        "which", "who", "will", "with",
    }
)


@dataclass(frozen=True)
class _RankedChunkHit:
    chunk_id: UUID
    chunk_index: int
    score: float
    text: str
    document_id: UUID
    document_title: str
    document_type: str
    document_version_id: UUID
    version_number: int
    page_start: Optional[int]
    page_end: Optional[int]
    section_path: Optional[str]
    source_block_ids: list[str]
    bbox_json: Optional[dict[str, float]]


@dataclass
class _FusedCandidate:
    hit: _RankedChunkHit
    semantic_score: Optional[float] = None
    keyword_score: Optional[float] = None
    semantic_rank: Optional[int] = None
    keyword_rank: Optional[int] = None
    rrf_score: float = 0.0


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    sim = dot / (norm_a * norm_b)
    return max(0.0, min(1.0, sim))


def _make_hit(
    chunk: DocumentChunk,
    doc: Document,
    version: DocumentVersion,
    score: float,
) -> _RankedChunkHit:
    return _RankedChunkHit(
        chunk_id=chunk.id,
        chunk_index=chunk.chunk_index,
        score=max(0.0, min(1.0, float(score))),
        text=chunk.text,
        document_id=doc.id,
        document_title=doc.title,
        document_type=doc.document_type,
        document_version_id=version.id,
        version_number=version.version_number,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        section_path=chunk.section_path,
        source_block_ids=list(chunk.source_block_ids_json or []),
        bbox_json=chunk.primary_bbox_json,
    )


def _candidate_pool_size(top_k: int) -> int:
    return min(max(top_k * 3, 20), 60)


def _should_allow_or_fallback(query: str) -> bool:
    """
    Allow relaxed OR keyword fallback only for unquoted natural-language
    multi-word queries without explicit operators or identifier punctuation.
    """
    if '"' in query:
        return False
    if re.search(r"\bOR\b", query):
        return False
    if re.search(r"(?:^|\s)-[^\s]", query):
        return False
    if re.search(r"[@/_]|(?<=\w)-(?=\w)", query):
        return False
    tokens = [t for t in query.split() if any(ch.isalnum() for ch in t)]
    return len(tokens) >= 2


def _build_pg_strict_fts_stmt(base_filters: list, query: str, candidate_k: int):
    strict_q = func.websearch_to_tsquery("english", query)
    phrase_q = func.phraseto_tsquery("english", query)
    base_rank = func.ts_rank_cd(_SEARCH_VECTOR_COL, strict_q, _FTS_NORMALIZATION_BM25_STYLE)
    phrase_boost = case(
        (
            (func.numnode(phrase_q) > 1) & _SEARCH_VECTOR_COL.op("@@")(phrase_q),
            _PHRASE_BOOST_WEIGHT
            * func.ts_rank_cd(_SEARCH_VECTOR_COL, phrase_q, _FTS_NORMALIZATION_BM25_STYLE),
        ),
        else_=0.0,
    )
    rank_expr = (base_rank + phrase_boost).label("keyword_rank_score")
    return (
        select(DocumentChunk, Document, DocumentVersion, rank_expr)
        .options(defer(DocumentChunk.embedding))
        .join(Document, Document.id == DocumentChunk.document_id)
        .join(DocumentVersion, DocumentVersion.id == DocumentChunk.document_version_id)
        .where(*base_filters)
        .where(func.numnode(strict_q) > 0)
        .where(_SEARCH_VECTOR_COL.op("@@")(strict_q))
        .order_by(rank_expr.desc(), DocumentChunk.chunk_index.asc(), DocumentChunk.id.asc())
        .limit(candidate_k)
    )


def _build_pg_or_fts_stmt(base_filters: list, query: str, candidate_k: int):
    # Convert PostgreSQL's own stemmed plainto_tsquery conjunction into an OR query
    # so natural-language questions still match partial term overlap safely.
    plain_q = func.plainto_tsquery("english", query)
    or_q = cast(
        func.replace(cast(plain_q, Text), " & ", " | "),
        TSQUERY,
    )
    rank_expr = func.ts_rank_cd(
        _SEARCH_VECTOR_COL, or_q, _FTS_NORMALIZATION_BM25_STYLE
    ).label("keyword_rank_score")
    return (
        select(DocumentChunk, Document, DocumentVersion, rank_expr)
        .options(defer(DocumentChunk.embedding))
        .join(Document, Document.id == DocumentChunk.document_id)
        .join(DocumentVersion, DocumentVersion.id == DocumentChunk.document_version_id)
        .where(*base_filters)
        .where(func.numnode(plain_q) > 0)
        .where(_SEARCH_VECTOR_COL.op("@@")(or_q))
        .order_by(rank_expr.desc(), DocumentChunk.chunk_index.asc(), DocumentChunk.id.asc())
        .limit(candidate_k)
    )


def _run_postgres_semantic_search(
    db: Session,
    *,
    base_filters: list,
    query_vec: list[float],
    active_model: str,
    active_dim: int,
    candidate_k: int,
    min_score: Optional[float],
) -> list[_RankedChunkHit]:
    query_param = bindparam("query_embedding", value=query_vec, type_=PG_VECTOR(active_dim))
    distance_expr = DocumentChunk.embedding.op("<=>", return_type=Float)(query_param)
    stmt = (
        select(DocumentChunk, Document, DocumentVersion, distance_expr.label("distance"))
        .options(defer(DocumentChunk.embedding))
        .join(Document, Document.id == DocumentChunk.document_id)
        .join(DocumentVersion, DocumentVersion.id == DocumentChunk.document_version_id)
        .where(
            *base_filters,
            DocumentChunk.embedding.is_not(None),
            DocumentChunk.embedding_model == active_model,
            DocumentChunk.embedding_dim == active_dim,
        )
    )
    if min_score is not None:
        stmt = stmt.where((1.0 - distance_expr) >= min_score)
    else:
        stmt = stmt.where((1.0 - distance_expr) > 0.0)

    rows = db.execute(
        stmt.order_by(
            distance_expr.asc(), DocumentChunk.chunk_index.asc(), DocumentChunk.id.asc()
        ).limit(candidate_k)
    ).all()

    hits: list[_RankedChunkHit] = []
    for chunk, doc, version, distance in rows:
        score = max(0.0, min(1.0, 1.0 - float(distance)))
        if score <= 0.0:
            continue
        if min_score is not None and score < min_score:
            continue
        hits.append(_make_hit(chunk, doc, version, score))
    return hits


def _run_postgres_keyword_search(
    db: Session,
    *,
    base_filters: list,
    query: str,
    candidate_k: int,
) -> tuple[list[_RankedChunkHit], bool]:
    rows = db.execute(_build_pg_strict_fts_stmt(base_filters, query, candidate_k)).all()
    fallback_used = False

    if not rows and _should_allow_or_fallback(query):
        rows = db.execute(_build_pg_or_fts_stmt(base_filters, query, candidate_k)).all()
        fallback_used = bool(rows)

    hits = [_make_hit(chunk, doc, version, float(rank)) for chunk, doc, version, rank in rows]
    return hits, fallback_used


def _normalize_ws(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().lower()


def _sqlite_tokenize(text: str) -> list[str]:
    raw_tokens = re.findall(r"[a-z0-9][a-z0-9_.\-@/+]*", text.lower())
    return [t.rstrip(".,;:!?") for t in raw_tokens if t.rstrip(".,;:!?")]


def _sqlite_stem(token: str) -> str:
    if any(ch in token for ch in "@/_-.") or any(ch.isdigit() for ch in token):
        return token
    for suffix in ("ation", "tions", "tion", "ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def _run_sqlite_keyword_search(
    rows: list[tuple[DocumentChunk, Document, DocumentVersion]],
    *,
    query: str,
    candidate_k: int,
) -> tuple[list[_RankedChunkHit], bool]:
    """
    SQLite-compatible BM25-style keyword matcher strictly for unit/integration tests.
    Mirrors PostgreSQL's strict phrase/AND semantics with natural-language OR fallback.
    """
    phrases = [_normalize_ws(p) for p in re.findall(r'"([^"]+)"', query) if p.strip()]
    remainder = re.sub(r'"[^"]*"', " ", query)

    neg_terms: set[str] = set()
    pos_tokens: list[str] = []
    for raw_tok in remainder.split():
        if raw_tok.upper() == "OR":
            continue
        if raw_tok.startswith("-") and len(raw_tok) > 1:
            for t in _sqlite_tokenize(raw_tok[1:]):
                neg_terms.add(_sqlite_stem(t))
        else:
            for t in _sqlite_tokenize(raw_tok):
                if t not in _SQLITE_STOPWORDS:
                    pos_tokens.append(_sqlite_stem(t))

    if not phrases and not pos_tokens:
        return [], False

    unique_pos = list(dict.fromkeys(pos_tokens))
    doc_entries: list[tuple[DocumentChunk, Document, DocumentVersion, str, Counter[str], int]] = []
    doc_freq: Counter[str] = Counter()

    for chunk, doc, version in rows:
        combined = f"{chunk.section_path or ''}\n{chunk.text or ''}"
        norm_text = _normalize_ws(combined)
        stems = [_sqlite_stem(t) for t in _sqlite_tokenize(combined)]
        tf = Counter(stems)
        doc_entries.append((chunk, doc, version, norm_text, tf, len(stems)))
        for term in unique_pos:
            if tf.get(term, 0) > 0:
                doc_freq[term] += 1

    total_docs = max(len(doc_entries), 1)
    avgdl = max(sum(e[5] for e in doc_entries) / total_docs, 1.0)
    k1, b = 1.2, 0.75

    def _score_entries(*, require_all_terms: bool) -> list[tuple[float, int, str, _RankedChunkHit]]:
        scored: list[tuple[float, int, str, _RankedChunkHit]] = []
        phrase_query_norm = _normalize_ws(query) if len(unique_pos) > 1 else ""
        for chunk, doc, version, norm_text, tf, dl in doc_entries:
            if any(p not in norm_text for p in phrases):
                continue
            if any(neg in tf for neg in neg_terms):
                continue

            matched_terms = [t for t in unique_pos if tf.get(t, 0) > 0]
            if unique_pos:
                if require_all_terms and len(matched_terms) < len(unique_pos):
                    continue
                if not require_all_terms and not matched_terms and not phrases:
                    continue

            bm25 = 0.0
            for term in matched_terms:
                freq = tf[term]
                df = doc_freq[term]
                idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
                denom = freq + k1 * (1.0 - b + b * (dl / avgdl))
                bm25 += idf * (freq * (k1 + 1.0)) / denom

            if phrases:
                bm25 += 0.5 * len(phrases)
            elif phrase_query_norm and phrase_query_norm in norm_text:
                bm25 *= 1.25

            if bm25 <= 0.0:
                continue
            norm_score = bm25 / (bm25 + 1.0)
            scored.append(
                (
                    norm_score,
                    chunk.chunk_index,
                    str(chunk.id),
                    _make_hit(chunk, doc, version, norm_score),
                )
            )
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        return scored[:candidate_k]

    strict_scored = _score_entries(require_all_terms=True)
    fallback_used = False
    if not strict_scored and _should_allow_or_fallback(query):
        strict_scored = _score_entries(require_all_terms=False)
        fallback_used = bool(strict_scored)

    return [item[3] for item in strict_scored], fallback_used


def _fuse_rrf(
    semantic_hits: list[_RankedChunkHit],
    keyword_hits: list[_RankedChunkHit],
    *,
    search_mode: Literal["hybrid", "semantic", "keyword"],
    rrf_k: int = DEFAULT_RRF_K,
    top_k: int,
) -> list[SearchResultItem]:
    """
    Combine semantic and keyword rankings with Reciprocal Rank Fusion (RRF),
    deduplicating strictly by `chunk_id`.
    """
    candidates: dict[UUID, _FusedCandidate] = {}

    for rank_idx, hit in enumerate(semantic_hits, start=1):
        rrf_contrib = 1.0 / (rrf_k + rank_idx)
        entry = candidates.get(hit.chunk_id)
        if entry is None:
            entry = _FusedCandidate(hit=hit)
            candidates[hit.chunk_id] = entry
        entry.semantic_score = round(hit.score, 6)
        entry.semantic_rank = rank_idx
        entry.rrf_score += rrf_contrib

    for rank_idx, hit in enumerate(keyword_hits, start=1):
        rrf_contrib = 1.0 / (rrf_k + rank_idx)
        entry = candidates.get(hit.chunk_id)
        if entry is None:
            entry = _FusedCandidate(hit=hit)
            candidates[hit.chunk_id] = entry
        entry.keyword_score = round(hit.score, 6)
        entry.keyword_rank = rank_idx
        entry.rrf_score += rrf_contrib

    max_dual_rrf = 2.0 / (rrf_k + 1.0)
    ordered = list(candidates.values())

    if search_mode == "semantic":
        ordered.sort(
            key=lambda c: (
                -(c.semantic_score or 0.0),
                c.hit.chunk_index,
                str(c.hit.chunk_id),
            )
        )
    elif search_mode == "keyword":
        ordered.sort(
            key=lambda c: (
                -(c.keyword_score or 0.0),
                c.hit.chunk_index,
                str(c.hit.chunk_id),
            )
        )
    else:
        ordered.sort(
            key=lambda c: (
                -c.rrf_score,
                -(c.semantic_score or 0.0),
                -(c.keyword_score or 0.0),
                c.hit.chunk_index,
                str(c.hit.chunk_id),
            )
        )

    results: list[SearchResultItem] = []
    for cand in ordered[:top_k]:
        has_sem = cand.semantic_rank is not None
        has_kw = cand.keyword_rank is not None
        if has_sem and has_kw:
            match_type: Literal["hybrid", "semantic", "keyword"] = "hybrid"
        elif has_sem:
            match_type = "semantic"
        else:
            match_type = "keyword"

        if search_mode == "semantic":
            display_score = cand.semantic_score or 0.0
        elif search_mode == "keyword":
            display_score = cand.keyword_score or 0.0
        else:
            display_score = max(0.0, min(1.0, cand.rrf_score / max_dual_rrf))

        h = cand.hit
        results.append(
            SearchResultItem(
                chunk_id=h.chunk_id,
                score=round(display_score, 6),
                semantic_score=cand.semantic_score,
                keyword_score=cand.keyword_score,
                rrf_score=round(cand.rrf_score, 6),
                semantic_rank=cand.semantic_rank,
                keyword_rank=cand.keyword_rank,
                match_type=match_type,
                text=h.text,
                document_id=h.document_id,
                document_title=h.document_title,
                document_type=h.document_type,
                document_version_id=h.document_version_id,
                version_number=h.version_number,
                page_start=h.page_start,
                page_end=h.page_end,
                section_path=h.section_path,
                source_block_ids=list(h.source_block_ids),
                bbox_json=h.bbox_json,
            )
        )
    return results


def _score_note_for_mode(mode: Literal["hybrid", "semantic", "keyword"]) -> str:
    if mode == "semantic":
        return "Scores reflect vector retrieval similarity (0-1), not legal correctness or confidence."
    if mode == "keyword":
        return (
            "Scores reflect normalized PostgreSQL full-text keyword ranking (0-1), "
            "not legal correctness or confidence."
        )
    return (
        "Scores reflect normalized hybrid Reciprocal Rank Fusion (0-1) combining semantic "
        "similarity and keyword ranking, not legal correctness or confidence."
    )


def search_workspace_chunks(
    db: Session,
    *,
    workspace: Workspace,
    actor_user_id: Optional[UUID],
    request_id: Optional[str],
    ip_addr: Optional[str],
    embedding_provider: EmbeddingProvider,
    query: str,
    top_k: int = 8,
    document_ids: Optional[list[UUID]] = None,
    document_types: Optional[list[str]] = None,
    min_score: Optional[float] = None,
    search_mode: Literal["hybrid", "semantic", "keyword"] = "hybrid",
    rrf_k: int = DEFAULT_RRF_K,
) -> SearchResponse:
    """
    Execute workspace-isolated hybrid search across current, non-deleted
    document versions by fusing pgvector cosine similarity with PostgreSQL
    full-text search (`tsvector` + `ts_rank_cd`) via Reciprocal Rank Fusion.

    Never logs query text or returned chunk contents.
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        raise EmbeddingError("EMBEDDING_EMPTY_QUERY", "Search query cannot be empty.")

    if search_mode not in _VALID_SEARCH_MODES:
        raise EmbeddingError(
            "SEARCH_INVALID_MODE",
            f"Unsupported search_mode '{search_mode}'. Must be hybrid, semantic, or keyword.",
        )

    use_semantic = search_mode in ("hybrid", "semantic")
    use_keyword = search_mode in ("hybrid", "keyword")

    emb_provider_name = "none"
    active_model = "none"
    active_dim = 0
    query_vec: Optional[list[float]] = None

    if use_semantic:
        # Hard-block cloud embedding calls for local_only workspaces before any network call.
        assert_cloud_embeddings_allowed(
            workspace.data_residency_policy,
            provider_name=embedding_provider.provider_name,
        )
        emb_result = embedding_provider.embed_query(cleaned_query)
        query_vec = emb_result.vectors[0]
        emb_provider_name = emb_result.provider
        active_model = emb_result.model
        active_dim = emb_result.dimension

    base_filters = [
        DocumentChunk.workspace_id == workspace.id,
        Document.workspace_id == workspace.id,
        Document.status != DocumentStatus.DELETED.value,
        Document.current_version_id == DocumentChunk.document_version_id,
        DocumentVersion.workspace_id == workspace.id,
    ]
    if document_ids:
        base_filters.append(Document.id.in_(document_ids))
    if document_types:
        base_filters.append(Document.document_type.in_(document_types))

    candidate_k = _candidate_pool_size(top_k) if search_mode == "hybrid" else top_k
    is_postgres = db.get_bind().dialect.name == "postgresql"

    semantic_hits: list[_RankedChunkHit] = []
    keyword_hits: list[_RankedChunkHit] = []
    keyword_fallback_used = False

    if is_postgres:
        if use_semantic and query_vec is not None:
            semantic_hits = _run_postgres_semantic_search(
                db,
                base_filters=base_filters,
                query_vec=query_vec,
                active_model=active_model,
                active_dim=active_dim,
                candidate_k=candidate_k,
                min_score=min_score,
            )
        if use_keyword:
            keyword_hits, keyword_fallback_used = _run_postgres_keyword_search(
                db,
                base_filters=base_filters,
                query=cleaned_query,
                candidate_k=candidate_k,
            )
    else:
        # Single SQLite query loads current workspace chunks for unit/integration tests.
        stmt = (
            select(DocumentChunk, Document, DocumentVersion)
            .join(Document, Document.id == DocumentChunk.document_id)
            .join(DocumentVersion, DocumentVersion.id == DocumentChunk.document_version_id)
            .where(*base_filters)
        )
        if not use_semantic:
            stmt = stmt.options(defer(DocumentChunk.embedding))
        rows = db.execute(stmt).all()

        if use_semantic and query_vec is not None:
            scored_sem: list[tuple[float, int, str, _RankedChunkHit]] = []
            for chunk, doc, version in rows:
                if (
                    not chunk.embedding
                    or chunk.embedding_model != active_model
                    or chunk.embedding_dim != active_dim
                    or len(chunk.embedding) != active_dim
                ):
                    continue
                score = _cosine_similarity(query_vec, list(chunk.embedding))
                if score <= 0.0:
                    continue
                if min_score is not None and score < min_score:
                    continue
                scored_sem.append(
                    (
                        score,
                        chunk.chunk_index,
                        str(chunk.id),
                        _make_hit(chunk, doc, version, score),
                    )
                )
            scored_sem.sort(key=lambda item: (-item[0], item[1], item[2]))
            semantic_hits = [item[3] for item in scored_sem[:candidate_k]]

        if use_keyword:
            keyword_hits, keyword_fallback_used = _run_sqlite_keyword_search(
                rows,
                query=cleaned_query,
                candidate_k=candidate_k,
            )

    results = _fuse_rrf(
        semantic_hits,
        keyword_hits,
        search_mode=search_mode,
        rrf_k=rrf_k,
        top_k=top_k,
    )

    record_audit_event(
        db,
        action="document.search_executed",
        resource_type="workspace",
        resource_id=str(workspace.id),
        workspace_id=workspace.id,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip_addr=ip_addr,
        metadata={
            "search_mode": search_mode,
            "top_k": top_k,
            "result_count": len(results),
            "semantic_result_count": len(semantic_hits),
            "keyword_result_count": len(keyword_hits),
            "hybrid_match_count": sum(1 for r in results if r.match_type == "hybrid"),
            "keyword_fallback_used": keyword_fallback_used,
            "rrf_k": rrf_k,
            "embedding_provider": emb_provider_name,
            "embedding_model": active_model,
            "embedding_dim": active_dim,
        },
        commit=True,
    )

    return SearchResponse(
        results=results,
        total=len(results),
        embedding_provider=emb_provider_name,
        embedding_model=active_model,
        embedding_dim=active_dim,
        search_mode=search_mode,
        rrf_k=rrf_k,
        semantic_result_count=len(semantic_hits),
        keyword_result_count=len(keyword_hits),
        keyword_fallback_used=keyword_fallback_used,
        score_note=_score_note_for_mode(search_mode),
    )
