import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  Building2,
  Calendar,
  DollarSign,
  ExternalLink,
  FileText,
  Loader2,
  RefreshCw,
  ShieldCheck,
  ShieldOff,
  Sparkles,
  Tag,
  Users,
  X,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ApiError, documentsApi } from "@/lib/api";
import type {
  DocumentExtractionResponse,
  DocumentItem,
  DocumentVersion,
  ExtractionEvidence,
} from "@/lib/types";

interface DocumentIntelligenceModalProps {
  workspaceId: string;
  document: DocumentItem;
  version: DocumentVersion;
  isLocalOnly: boolean;
  onJumpToPage: (page: number | null) => void;
  onClose: () => void;
}

function formatLocation(ev: ExtractionEvidence): string {
  const parts: string[] = [];
  if (ev.page_start !== null && ev.page_end !== null && ev.page_start !== ev.page_end) {
    parts.push(`Pages ${ev.page_start}–${ev.page_end}`);
  } else if (ev.page_start !== null || ev.page_end !== null) {
    parts.push(`Page ${ev.page_start ?? ev.page_end}`);
  } else {
    parts.push("Unpaginated");
  }
  if (ev.section_path) {
    parts.push(ev.section_path);
  }
  return parts.join(" · ");
}

export function EvidenceSnippet({
  evidence,
  onJumpToPage,
}: {
  evidence: ExtractionEvidence;
  onJumpToPage: (page: number | null) => void;
}) {
  return (
    <div className="mt-2 space-y-1.5 rounded-lg border-l-2 border-slate-300 bg-slate-50 px-3 py-2 text-xs">
      <p className="italic text-slate-700">&ldquo;{evidence.quote}&rdquo;</p>
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
        <span className="truncate">
          [{evidence.source_id}] {formatLocation(evidence)}
        </span>
        <button
          type="button"
          onClick={() => onJumpToPage(evidence.page_start)}
          className="inline-flex shrink-0 items-center gap-1 font-medium text-slate-600 hover:text-slate-950"
        >
          <ExternalLink className="h-3 w-3" />
          View source
        </button>
      </div>
    </div>
  );
}

export function DocumentIntelligenceModal({
  workspaceId,
  document,
  version,
  isLocalOnly,
  onJumpToPage,
  onClose,
}: DocumentIntelligenceModalProps) {
  const [data, setData] = useState<DocumentExtractionResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [errorCode, setErrorCode] = useState<string | null>(null);

  const runExtraction = useCallback(async () => {
    setLoading(true);
    setError("");
    setErrorCode(null);
    try {
      const res = await documentsApi.extract(workspaceId, document.id, version.id);
      setData(res);
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorCode(err.code);
        setError(err.message);
      } else {
        setErrorCode(null);
        setError("Failed to extract structured information.");
      }
    } finally {
      setLoading(false);
    }
  }, [workspaceId, document.id, version.id]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  useEffect(() => {
    runExtraction();
  }, [runExtraction]);

  const isLocalBlocked = errorCode === "LLM_BLOCKED_LOCAL_ONLY";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-3 backdrop-blur-xs sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label={`Document intelligence for ${document.title}`}
    >
      <div className="flex max-h-[92vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-5 py-4 sm:px-6">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <Sparkles className="h-4 w-4 text-slate-700" />
              <h2 className="truncate text-base font-bold text-slate-900">
                Document Intelligence
              </h2>
              <Badge variant="info">v{version.version_number}</Badge>
            </div>
            <p className="mt-1 truncate text-xs text-slate-500">
              {document.title} · {version.original_filename}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={runExtraction} disabled={loading}>
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Re-extract
            </Button>
            <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close intelligence modal">
              <X className="h-4 w-4" />
            </Button>
          </div>
        </div>

        {/* Body */}
        <div className="min-h-[260px] flex-1 space-y-5 overflow-y-auto px-5 py-5 sm:px-6">
          {isLocalOnly && (
            <div className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
              <ShieldOff className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
              <div>
                <p className="font-semibold">Local-only workspace policy active</p>
                <p className="mt-0.5 text-amber-800">
                  Cloud Gemini extraction is blocked for this workspace. Extraction runs only when
                  a local/mock provider is configured.
                </p>
              </div>
            </div>
          )}

          {loading && (
            <div className="flex h-48 items-center justify-center gap-2 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              Extracting structured information and verifying source quotes...
            </div>
          )}

          {!loading && error && (
            <div
              role="alert"
              className={`flex items-start gap-2.5 rounded-xl border p-4 text-sm ${
                isLocalBlocked
                  ? "border-amber-200 bg-amber-50 text-amber-900"
                  : "border-red-200 bg-red-50 text-red-700"
              }`}
            >
              {isLocalBlocked ? (
                <ShieldOff className="mt-0.5 h-4 w-4 shrink-0" />
              ) : (
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              )}
              <div>
                <p className="font-semibold">
                  {isLocalBlocked
                    ? "Extraction blocked (Local-only workspace)"
                    : "Extraction failed"}
                </p>
                <p className="mt-0.5 text-xs">
                  {errorCode ? `${errorCode}: ` : ""}
                  {error}
                </p>
              </div>
            </div>
          )}

          {!loading && !error && data && !data.sufficient_content && (
            <div className="flex h-44 flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 bg-slate-50/50 text-center">
              <FileText className="mb-2 h-7 w-7 text-slate-300" />
              <p className="text-sm font-medium text-slate-700">Insufficient parsed content</p>
              <p className="mt-1 max-w-md text-xs text-slate-500">
                {data.message || "Not enough text was parsed from this document to extract facts."}
              </p>
            </div>
          )}

          {!loading && !error && data && data.sufficient_content && (
            <div className="space-y-5">
              {/* Document Metadata */}
              <section className="rounded-xl border border-slate-200 bg-white p-4">
                <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                  <FileText className="h-3.5 w-3.5" />
                  Document Information
                </h3>
                <div className="grid gap-4 sm:grid-cols-2">
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
                      Extracted Title
                    </p>
                    <p className="mt-1 text-sm font-semibold text-slate-900">
                      {data.document_title.found && data.document_title.value
                        ? data.document_title.value
                        : "Not found"}
                    </p>
                    {data.document_title.evidence && (
                      <EvidenceSnippet
                        evidence={data.document_title.evidence}
                        onJumpToPage={onJumpToPage}
                      />
                    )}
                  </div>
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
                      Extracted Document Type
                    </p>
                    <p className="mt-1 text-sm font-semibold text-slate-900">
                      {data.document_type.found && data.document_type.value
                        ? data.document_type.value
                        : "Not found"}
                    </p>
                    {data.document_type.evidence && (
                      <EvidenceSnippet
                        evidence={data.document_type.evidence}
                        onJumpToPage={onJumpToPage}
                      />
                    )}
                  </div>
                </div>
              </section>

              {/* Organizations & People */}
              <div className="grid gap-4 lg:grid-cols-2">
                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                    <Building2 className="h-3.5 w-3.5" />
                    Organizations ({data.organizations.length})
                  </h3>
                  {data.organizations.length === 0 ? (
                    <p className="text-xs text-slate-400">No organizations found.</p>
                  ) : (
                    <div className="space-y-3">
                      {data.organizations.map((org, idx) => (
                        <div key={`${org.name}-${idx}`} className="border-b border-slate-100 pb-3 last:border-b-0 last:pb-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-slate-900">{org.name}</span>
                            {org.role_or_context && (
                              <Badge>{org.role_or_context}</Badge>
                            )}
                          </div>
                          <EvidenceSnippet evidence={org.evidence} onJumpToPage={onJumpToPage} />
                        </div>
                      ))}
                    </div>
                  )}
                </section>

                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                    <Users className="h-3.5 w-3.5" />
                    People ({data.people.length})
                  </h3>
                  {data.people.length === 0 ? (
                    <p className="text-xs text-slate-400">No people found.</p>
                  ) : (
                    <div className="space-y-3">
                      {data.people.map((person, idx) => (
                        <div key={`${person.name}-${idx}`} className="border-b border-slate-100 pb-3 last:border-b-0 last:pb-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-slate-900">
                              {person.name}
                            </span>
                            {person.role_or_context && (
                              <Badge>{person.role_or_context}</Badge>
                            )}
                          </div>
                          <EvidenceSnippet evidence={person.evidence} onJumpToPage={onJumpToPage} />
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              </div>

              {/* Dates & Monetary Values */}
              <div className="grid gap-4 lg:grid-cols-2">
                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                    <Calendar className="h-3.5 w-3.5" />
                    Dates & Deadlines ({data.dates.length})
                  </h3>
                  {data.dates.length === 0 ? (
                    <p className="text-xs text-slate-400">No dates or deadlines found.</p>
                  ) : (
                    <div className="space-y-3">
                      {data.dates.map((dt, idx) => (
                        <div key={`${dt.date_text}-${idx}`} className="border-b border-slate-100 pb-3 last:border-b-0 last:pb-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-slate-900">
                              {dt.date_text}
                            </span>
                            <Badge variant="info">{dt.label}</Badge>
                            {dt.normalized_date && (
                              <span className="text-[11px] text-slate-500">
                                ({dt.normalized_date})
                              </span>
                            )}
                          </div>
                          <EvidenceSnippet evidence={dt.evidence} onJumpToPage={onJumpToPage} />
                        </div>
                      ))}
                    </div>
                  )}
                </section>

                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                    <DollarSign className="h-3.5 w-3.5" />
                    Monetary Values ({data.monetary_values.length})
                  </h3>
                  {data.monetary_values.length === 0 ? (
                    <p className="text-xs text-slate-400">No monetary values found.</p>
                  ) : (
                    <div className="space-y-3">
                      {data.monetary_values.map((mv, idx) => (
                        <div key={`${mv.amount_text}-${idx}`} className="border-b border-slate-100 pb-3 last:border-b-0 last:pb-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-slate-900">
                              {mv.amount_text}
                            </span>
                            {mv.currency && <Badge variant="success">{mv.currency}</Badge>}
                            <span className="text-xs text-slate-500">{mv.context}</span>
                          </div>
                          <EvidenceSnippet evidence={mv.evidence} onJumpToPage={onJumpToPage} />
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              </div>

              {/* Key Topics */}
              <section className="rounded-xl border border-slate-200 bg-white p-4">
                <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                  <Tag className="h-3.5 w-3.5" />
                  Key Topics & Terms ({data.key_topics.length})
                </h3>
                {data.key_topics.length === 0 ? (
                  <p className="text-xs text-slate-400">No key topics found.</p>
                ) : (
                  <div className="flex flex-wrap gap-2">
                    {data.key_topics.map((topic, idx) => (
                      <Badge
                        key={`${topic.term}-${idx}`}
                        variant={topic.category === "topic" ? "info" : "default"}
                        title={`[${topic.evidence.source_id}] ${formatLocation(topic.evidence)} — "${topic.evidence.quote}"`}
                      >
                        {topic.term}
                      </Badge>
                    ))}
                  </div>
                )}
              </section>

              {/* Section Summaries */}
              <section className="rounded-xl border border-slate-200 bg-white p-4">
                <h3 className="mb-3 text-xs font-bold uppercase tracking-wider text-slate-500">
                  Main Sections & Summaries ({data.sections.length})
                </h3>
                {data.sections.length === 0 ? (
                  <p className="text-xs text-slate-400">No section summaries found.</p>
                ) : (
                  <div className="space-y-4">
                    {data.sections.map((sec, idx) => (
                      <div key={`${sec.section_title}-${idx}`} className="border-b border-slate-100 pb-4 last:border-b-0 last:pb-0">
                        <p className="text-sm font-semibold text-slate-900">{sec.section_title}</p>
                        <p className="mt-1 text-sm leading-6 text-slate-700">{sec.summary}</p>
                        <EvidenceSnippet evidence={sec.evidence} onJumpToPage={onJumpToPage} />
                      </div>
                    ))}
                  </div>
                )}
              </section>

              <div className="flex items-start gap-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-[11px] text-slate-500">
                <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" />
                <p>{data.disclaimer}</p>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        {data && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-slate-50/70 px-5 py-3 text-[11px] text-slate-500 sm:px-6">
            <span>
              Model: {data.llm_model} ({data.llm_provider}) · Source: {data.metadata.source_origin} ·{" "}
              {data.metadata.source_units_processed}/{data.metadata.total_source_units} unit(s) in{" "}
              {data.metadata.batches_processed} batch(es)
              {data.metadata.truncated ? " (bounded sample of long document)" : ""}
            </span>
            {data.metadata.rejected_evidence_count > 0 && (
              <span>
                {data.metadata.rejected_evidence_count} unverified item(s) filtered out
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
