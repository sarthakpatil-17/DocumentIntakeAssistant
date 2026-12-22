import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertCircle,
  AlertTriangle,
  BookOpen,
  ExternalLink,
  FileQuestion,
  Loader2,
  MessageSquareText,
  Quote,
  Send,
  ShieldCheck,
  ShieldOff,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/features/auth/AuthContext";
import { ApiError, qaApi } from "@/lib/api";
import { DOCUMENT_TYPE_LABELS, formatDocumentType } from "@/lib/format";
import type { DocumentType, QAResponse } from "@/lib/types";

const TOP_K_OPTIONS = [1, 3, 5, 6, 8, 10, 12];

function formatPageRange(start: number | null, end: number | null): string {
  if (start === null && end === null) return "Unpaginated DOCX";
  if (start !== null && end !== null && start !== end) return `Pages ${start}–${end}`;
  return `Page ${start ?? end}`;
}

function getErrorHeading(status: number | null, code: string | null): string {
  if (code === "LLM_BLOCKED_LOCAL_ONLY" || code === "EMBEDDING_BLOCKED_LOCAL_ONLY") {
    return "Cloud AI processing blocked (Local-only workspace)";
  }
  if (status === 401) return "Authentication required";
  if (status === 403) return "Access denied";
  if (status === 404) return "Workspace not found or inaccessible";
  if (status === 409) return "Request blocked by workspace policy";
  if (
    code === "LLM_NOT_CONFIGURED" ||
    code === "LLM_AUTH_ERROR" ||
    code === "LLM_TRANSIENT_FAILURE" ||
    status === 503
  ) {
    return "AI service temporarily unavailable";
  }
  if (code?.startsWith("LLM_") || status === 502) {
    return "Answer generation failed";
  }
  return "Question answering failed";
}

export function QAPage() {
  const { activeWorkspace } = useAuth();
  const navigate = useNavigate();
  const workspaceId = activeWorkspace?.workspace_id ?? "";
  const isLocalOnly = activeWorkspace?.data_residency_policy === "local_only";

  const [question, setQuestion] = useState("");
  const [documentType, setDocumentType] = useState<DocumentType | "all">("all");
  const [topK, setTopK] = useState<number>(6);
  const [loading, setLoading] = useState(false);
  const [response, setResponse] = useState<QAResponse | null>(null);
  const [lastQuestion, setLastQuestion] = useState("");
  const [error, setError] = useState("");
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);

  // Clear previous workspace results when switching workspaces.
  useEffect(() => {
    setResponse(null);
    setLastQuestion("");
    setError("");
    setErrorCode(null);
    setErrorStatus(null);
  }, [workspaceId]);

  const citationIdsByChunk = useMemo(() => {
    const map = new Map<string, string[]>();
    if (!response) return map;
    for (const cit of response.citations) {
      const existing = map.get(cit.chunk_id) ?? [];
      existing.push(cit.citation_id);
      map.set(cit.chunk_id, existing);
    }
    return map;
  }, [response]);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = question.trim();
    if (!workspaceId || !trimmed || loading) return;

    setLoading(true);
    setError("");
    setErrorCode(null);
    setErrorStatus(null);

    try {
      const res = await qaApi.ask(workspaceId, {
        question: trimmed,
        top_k: topK,
        document_types: documentType === "all" ? undefined : [documentType],
      });
      setResponse(res);
      setLastQuestion(trimmed);
    } catch (err) {
      // Keep the previous answer visible if a follow-up request fails.
      if (err instanceof ApiError) {
        setErrorStatus(err.status);
        setErrorCode(err.code);
        setError(err.message);
      } else {
        setErrorStatus(null);
        setErrorCode(null);
        setError("Unable to reach the question-answering service. Please try again.");
      }
    } finally {
      setLoading(false);
    }
  };

  const handleViewInDocument = (
    documentId: string,
    documentVersionId: string,
    pageStart: number | null
  ) => {
    const params = new URLSearchParams({
      doc: documentId,
      version: documentVersionId,
    });
    if (pageStart !== null && pageStart >= 1) {
      params.set("page", String(pageStart));
    }
    navigate(`/documents?${params.toString()}`);
  };

  const isLocalBlockedError =
    errorCode === "LLM_BLOCKED_LOCAL_ONLY" || errorCode === "EMBEDDING_BLOCKED_LOCAL_ONLY";

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-slate-950">Document Q&A</h1>
        <p className="mt-1 text-sm text-slate-500">
          Ask natural-language questions grounded strictly in your workspace&apos;s indexed
          documents, with source citations.
        </p>
      </div>

      {isLocalOnly && (
        <div className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
          <ShieldOff className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <p className="font-semibold">Local-only workspace policy active</p>
            <p className="mt-0.5 text-amber-800">
              Cloud Gemini LLM and embedding calls are blocked for this workspace. Q&A is available
              only when a local/mock provider is configured.
            </p>
          </div>
        </div>
      )}

      <Card>
        <CardHeader className="pb-4">
          <CardTitle className="flex items-center gap-2 text-base">
            <MessageSquareText className="h-4 w-4 text-slate-700" />
            Ask a Question
          </CardTitle>
          <CardDescription>
            Answers use only current, non-deleted indexed document versions within this workspace.
            If evidence is insufficient, the assistant will abstain.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-3">
            <div className="flex flex-col gap-3 sm:flex-row">
              <Input
                aria-label="Document question"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="e.g., What is the termination notice period for convenience?"
                maxLength={2000}
                disabled={loading}
                className="flex-1"
              />
              <Button type="submit" disabled={loading || !question.trim()}>
                {loading ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Asking...
                  </>
                ) : (
                  <>
                    <Send className="h-4 w-4" />
                    Ask
                  </>
                )}
              </Button>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <div className="flex items-center gap-2">
                <label htmlFor="qa-doc-type" className="text-xs font-medium text-slate-600">
                  Document type
                </label>
                <select
                  id="qa-doc-type"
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
                <label htmlFor="qa-top-k" className="text-xs font-medium text-slate-600">
                  Max evidence chunks
                </label>
                <select
                  id="qa-top-k"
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

              {response && !loading && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="ml-auto text-xs text-slate-500"
                  onClick={() => setQuestion("")}
                  disabled={!question}
                >
                  Clear input
                </Button>
              )}
            </div>
          </form>
        </CardContent>
      </Card>

      {loading && (
        <div className="flex items-center gap-2.5 rounded-xl border border-slate-200 bg-white px-4 py-3 text-sm text-slate-600">
          <Loader2 className="h-4 w-4 animate-spin text-slate-500" />
          <span>
            {response
              ? "Retrieving evidence and generating your updated answer..."
              : "Retrieving relevant document evidence and generating an answer..."}
          </span>
        </div>
      )}

      {error && (
        <div
          role="alert"
          className={`flex items-start gap-2.5 rounded-xl border p-4 text-sm ${
            isLocalBlockedError
              ? "border-amber-200 bg-amber-50 text-amber-900"
              : "border-red-200 bg-red-50 text-red-700"
          }`}
        >
          {isLocalBlockedError ? (
            <ShieldOff className="mt-0.5 h-4 w-4 shrink-0" />
          ) : (
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          )}
          <div>
            <p className="font-semibold">{getErrorHeading(errorStatus, errorCode)}</p>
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
            <FileQuestion className="mb-2 h-8 w-8 text-slate-300" />
            <p className="text-sm font-medium text-slate-700">Ask about your indexed documents</p>
            <p className="mt-1 max-w-md text-xs text-slate-400">
              Submit a question above to generate a concise, citation-backed answer from your
              workspace contracts.
            </p>
          </CardContent>
        </Card>
      )}

      {response && (
        <div className="space-y-6">
          <Card
            className={
              response.sufficient_evidence
                ? "border-slate-200"
                : "border-amber-200 bg-amber-50/40"
            }
          >
            <CardHeader className="pb-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <CardTitle className="text-base">Answer</CardTitle>
                  {response.sufficient_evidence ? (
                    <Badge variant="success">Grounded Answer</Badge>
                  ) : (
                    <Badge variant="warning">Insufficient Evidence</Badge>
                  )}
                </div>
                <span className="text-[11px] text-slate-500">
                  LLM: {response.llm_model} ({response.llm_provider}) · Embeddings:{" "}
                  {response.embedding_model} ({response.embedding_dim}d)
                </span>
              </div>
              {lastQuestion && (
                <CardDescription className="pt-1 text-xs text-slate-600">
                  Question: <span className="font-medium text-slate-800">{lastQuestion}</span>
                </CardDescription>
              )}
            </CardHeader>
            <CardContent className="space-y-4">
              {response.sufficient_evidence ? (
                <p className="whitespace-pre-wrap text-sm leading-6 text-slate-800">
                  {response.answer}
                </p>
              ) : (
                <div className="flex items-start gap-2.5 rounded-lg border border-amber-200 bg-amber-50 p-3.5 text-sm text-amber-900">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
                  <p className="leading-6">{response.answer}</p>
                </div>
              )}

              <div className="flex items-start gap-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-[11px] text-slate-500">
                <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" />
                <p>{response.disclaimer}</p>
              </div>
            </CardContent>
          </Card>

          {response.citations.length > 0 && (
            <section className="space-y-3" aria-label="Evidence citations">
              <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <Quote className="h-4 w-4 text-slate-600" />
                Evidence Citations ({response.citations.length})
              </h2>

              <div className="space-y-3">
                {response.citations.map((cit) => (
                  <Card key={cit.citation_id}>
                    <CardHeader className="pb-3">
                      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                        <div className="min-w-0 space-y-1.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge variant="default">[{cit.citation_id}]</Badge>
                            <CardTitle className="truncate text-sm">
                              {cit.document_title}
                            </CardTitle>
                            <Badge>{formatDocumentType(cit.document_type)}</Badge>
                            <Badge variant="info">v{cit.version_number}</Badge>
                          </div>
                          <CardDescription className="text-xs">
                            {formatPageRange(cit.page_start, cit.page_end)}
                            {cit.section_path ? ` · ${cit.section_path}` : ""}
                            {cit.source_block_ids.length > 0
                              ? ` · ${cit.source_block_ids.length} source block${cit.source_block_ids.length === 1 ? "" : "s"}`
                              : ""}
                          </CardDescription>
                        </div>

                        <Button
                          variant="outline"
                          size="sm"
                          className="shrink-0"
                          onClick={() =>
                            handleViewInDocument(
                              cit.document_id,
                              cit.document_version_id,
                              cit.page_start
                            )
                          }
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                          View in Document
                        </Button>
                      </div>
                    </CardHeader>

                    {(cit.quote || cit.claim) && (
                      <CardContent className="space-y-2 pt-0">
                        {cit.quote && (
                          <blockquote className="rounded-lg border-l-2 border-slate-300 bg-slate-50 px-3.5 py-2.5 text-sm italic leading-6 text-slate-700">
                            &ldquo;{cit.quote}&rdquo;
                          </blockquote>
                        )}
                        {cit.claim && cit.claim !== cit.quote && (
                          <p className="text-xs text-slate-500">
                            <span className="font-medium text-slate-600">Supported claim:</span>{" "}
                            {cit.claim}
                          </p>
                        )}
                      </CardContent>
                    )}
                  </Card>
                ))}
              </div>
            </section>
          )}

          <section className="space-y-3" aria-label="Retrieved source excerpts">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <BookOpen className="h-4 w-4 text-slate-600" />
                Retrieved Sources ({response.sources.length})
              </h2>
              {response.sources.length > 0 && (
                <span className="text-[11px] text-slate-500">{response.score_note}</span>
              )}
            </div>

            {response.sources.length === 0 ? (
              <Card>
                <CardContent className="py-6 text-center text-xs text-slate-500">
                  No matching indexed excerpts were retrieved for this question. Ensure completed
                  documents are indexed in the Documents view.
                </CardContent>
              </Card>
            ) : (
              <div className="space-y-3">
                {response.sources.map((src) => {
                  const matchedCitationIds = citationIdsByChunk.get(src.chunk_id) ?? [];
                  return (
                    <Card key={src.chunk_id}>
                      <CardHeader className="pb-2.5">
                        <div className="flex flex-wrap items-center gap-2">
                          {matchedCitationIds.map((cid) => (
                            <Badge key={cid} variant="default">
                              [{cid}]
                            </Badge>
                          ))}
                          <CardTitle className="text-sm">{src.document_title}</CardTitle>
                          <Badge>{formatDocumentType(src.document_type)}</Badge>
                          <Badge variant="info">v{src.version_number}</Badge>
                          <Badge
                            variant="success"
                            title="Cosine vector similarity (not legal confidence)"
                          >
                            {(src.score * 100).toFixed(1)}% match ({src.score.toFixed(3)})
                          </Badge>
                        </div>
                        <CardDescription className="text-xs">
                          {formatPageRange(src.page_start, src.page_end)}
                          {src.section_path ? ` · ${src.section_path}` : ""}
                        </CardDescription>
                      </CardHeader>
                      <CardContent className="pt-0">
                        <p className="whitespace-pre-wrap rounded-lg border border-slate-100 bg-slate-50/70 p-3 text-sm leading-6 text-slate-700">
                          {src.text}
                        </p>
                      </CardContent>
                    </Card>
                  );
                })}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
