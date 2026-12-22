import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertCircle,
  ExternalLink,
  FileSearch,
  Loader2,
  Search,
  ShieldOff,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/features/auth/AuthContext";
import { ApiError, searchApi } from "@/lib/api";
import { DOCUMENT_TYPE_LABELS, formatDocumentType } from "@/lib/format";
import type { DocumentType, SearchResponse, SearchResultItem } from "@/lib/types";

const TOP_K_OPTIONS = [1, 3, 5, 8, 10, 15, 20];

function formatPageRange(start: number | null, end: number | null): string {
  if (start === null && end === null) return "Unpaginated DOCX";
  if (start !== null && end !== null && start !== end) return `Pages ${start}–${end}`;
  return `Page ${start ?? end}`;
}

function formatScoreBreakdown(item: SearchResultItem): string {
  const parts: string[] = [];
  if (typeof item.semantic_score === "number") {
    parts.push(`semantic: ${(item.semantic_score * 100).toFixed(1)}%`);
  }
  if (typeof item.keyword_score === "number") {
    parts.push(`keyword: ${(item.keyword_score * 100).toFixed(1)}%`);
  }
  if (typeof item.rrf_score === "number") {
    parts.push(`RRF: ${item.rrf_score.toFixed(4)}`);
  }
  return parts.length > 0
    ? `${parts.join(" · ")} (not legal confidence)`
    : "Retrieval relevance score (not legal confidence)";
}

export function SearchPage() {
  const { activeWorkspace } = useAuth();
  const navigate = useNavigate();
  const workspaceId = activeWorkspace?.workspace_id ?? "";
  const isLocalOnly = activeWorkspace?.data_residency_policy === "local_only";

  const [query, setQuery] = useState("");
  const [documentType, setDocumentType] = useState<DocumentType | "all">("all");
  const [topK, setTopK] = useState<number>(8);
  const [loading, setLoading] = useState(false);
  const [response, setResponse] = useState<SearchResponse | null>(null);
  const [error, setError] = useState("");
  const [errorCode, setErrorCode] = useState<string | null>(null);

  // Reset results when switching workspaces.
  useEffect(() => {
    setResponse(null);
    setError("");
    setErrorCode(null);
  }, [workspaceId]);

  const handleSearch = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = query.trim();
    if (!workspaceId || !trimmed || loading) return;

    setLoading(true);
    setError("");
    setErrorCode(null);
    try {
      const res = await searchApi.search(workspaceId, {
        query: trimmed,
        top_k: topK,
        document_types: documentType === "all" ? undefined : [documentType],
      });
      setResponse(res);
    } catch (err) {
      setResponse(null);
      if (err instanceof ApiError) {
        setErrorCode(err.code);
        setError(err.message);
      } else {
        setErrorCode(null);
        setError("Failed to execute semantic search.");
      }
    } finally {
      setLoading(false);
    }
  };

  const handleViewInDocument = (item: SearchResultItem) => {
    const params = new URLSearchParams({
      doc: item.document_id,
      version: item.document_version_id,
    });
    if (item.page_start !== null && item.page_start >= 1) {
      params.set("page", String(item.page_start));
    }
    navigate(`/documents?${params.toString()}`);
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-slate-950">Semantic Search</h1>
        <p className="mt-1 text-sm text-slate-500">
          Retrieve relevant passages across indexed workspace documents with page and source block
          evidence links.
        </p>
      </div>

      {isLocalOnly && (
        <div className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
          <ShieldOff className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <p className="font-semibold">Local-only workspace policy active</p>
            <p className="mt-0.5 text-amber-800">
              Cloud Gemini embedding calls are blocked for this workspace. Semantic search is
              available only when an offline/local embedding provider is configured.
            </p>
          </div>
        </div>
      )}

      <Card>
        <CardHeader className="pb-4">
          <CardTitle className="flex items-center gap-2 text-base">
            <Search className="h-4 w-4 text-slate-700" />
            Search Indexed Documents
          </CardTitle>
          <CardDescription>
            Vector similarity matches current non-deleted document versions only. Similarity scores
            do not represent legal correctness or confidence.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSearch} className="space-y-3">
            <div className="flex flex-col gap-3 sm:flex-row">
              <Input
                aria-label="Semantic search query"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="e.g., termination notice period, confidentiality obligations, governing law..."
                maxLength={2000}
                disabled={loading}
                className="flex-1"
              />
              <Button type="submit" disabled={loading || !query.trim()}>
                {loading ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Searching...
                  </>
                ) : (
                  <>
                    <Search className="h-4 w-4" />
                    Search
                  </>
                )}
              </Button>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <div className="flex items-center gap-2">
                <label
                  htmlFor="search-doc-type"
                  className="text-xs font-medium text-slate-600"
                >
                  Document type
                </label>
                <select
                  id="search-doc-type"
                  value={documentType}
                  onChange={(e) => setDocumentType(e.target.value as DocumentType | "all")}
                  disabled={loading}
                  className="h-9 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 outline-none focus:border-slate-400"
                >
                  <option value="all">All types</option>
                  {(Object.keys(DOCUMENT_TYPE_LABELS) as DocumentType[]).map((dt) => (
                    <option key={dt} value={dt}>
                      {DOCUMENT_TYPE_LABELS[dt]}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex items-center gap-2">
                <label htmlFor="search-top-k" className="text-xs font-medium text-slate-600">
                  Top results
                </label>
                <select
                  id="search-top-k"
                  value={topK}
                  onChange={(e) => setTopK(Number(e.target.value))}
                  disabled={loading}
                  className="h-9 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 outline-none focus:border-slate-400"
                >
                  {TOP_K_OPTIONS.map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </form>
        </CardContent>
      </Card>

      {loading && (
        <Card>
          <CardContent className="flex h-40 items-center justify-center gap-2 text-sm text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin" />
            Embedding query and searching indexed chunks...
          </CardContent>
        </Card>
      )}

      {!loading && error && (
        <div
          role="alert"
          className={`flex items-start gap-2.5 rounded-xl border p-4 text-sm ${
            errorCode === "EMBEDDING_BLOCKED_LOCAL_ONLY"
              ? "border-amber-200 bg-amber-50 text-amber-900"
              : "border-red-200 bg-red-50 text-red-700"
          }`}
        >
          {errorCode === "EMBEDDING_BLOCKED_LOCAL_ONLY" ? (
            <ShieldOff className="mt-0.5 h-4 w-4 shrink-0" />
          ) : (
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          )}
          <div>
            <p className="font-semibold">
              {errorCode === "EMBEDDING_BLOCKED_LOCAL_ONLY"
                ? "Semantic search unavailable (Local-only workspace)"
                : "Search failed"}
            </p>
            <p className="mt-0.5 text-xs">
              {errorCode ? `${errorCode}: ` : ""}
              {error}
            </p>
          </div>
        </div>
      )}

      {!loading && !error && !response && (
        <Card>
          <CardContent className="flex h-44 flex-col items-center justify-center text-center">
            <FileSearch className="mb-2 h-8 w-8 text-slate-300" />
            <p className="text-sm font-medium text-slate-700">Search your indexed contracts</p>
            <p className="mt-1 max-w-md text-xs text-slate-400">
              Enter a legal concept, clause name, or question above to retrieve ranked passages with
              direct links to their source page.
            </p>
          </CardContent>
        </Card>
      )}

      {!loading && !error && response && response.results.length === 0 && (
        <Card>
          <CardContent className="flex h-44 flex-col items-center justify-center text-center">
            <FileSearch className="mb-2 h-8 w-8 text-slate-300" />
            <p className="text-sm font-medium text-slate-700">No matching passages found</p>
            <p className="mt-1 max-w-md text-xs text-slate-400">
              Make sure your completed documents are indexed in the Documents view, or try broadening
              your query or document-type filter.
            </p>
          </CardContent>
        </Card>
      )}

      {!loading && !error && response && response.results.length > 0 && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
            <span>
              Showing <strong>{response.total}</strong> result{response.total === 1 ? "" : "s"} ·{" "}
              {response.embedding_model} ({response.embedding_dim}d)
            </span>
            <span>{response.score_note}</span>
          </div>

          {response.results.map((item) => (
            <Card key={item.chunk_id}>
              <CardHeader className="pb-3">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <CardTitle className="truncate text-base">{item.document_title}</CardTitle>
                      <Badge>{formatDocumentType(item.document_type)}</Badge>
                      <Badge variant="info">v{item.version_number}</Badge>
                      <Badge variant="success" title={formatScoreBreakdown(item)}>
                        {(item.score * 100).toFixed(1)}% match ({item.score.toFixed(3)})
                      </Badge>
                      {item.match_type && (
                        <Badge variant="default" className="capitalize">
                          {item.match_type}
                        </Badge>
                      )}
                    </div>
                    <CardDescription className="text-xs">
                      {formatPageRange(item.page_start, item.page_end)}
                      {item.section_path ? ` · ${item.section_path}` : ""}
                      {item.source_block_ids.length > 0
                        ? ` · ${item.source_block_ids.length} source block${item.source_block_ids.length === 1 ? "" : "s"}`
                        : ""}
                    </CardDescription>
                  </div>

                  <Button
                    variant="outline"
                    size="sm"
                    className="shrink-0"
                    onClick={() => handleViewInDocument(item)}
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                    View in Document
                  </Button>
                </div>
              </CardHeader>
              <CardContent>
                <p className="whitespace-pre-wrap rounded-lg border border-slate-100 bg-slate-50/70 p-3.5 text-sm leading-6 text-slate-700">
                  {item.text}
                </p>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
