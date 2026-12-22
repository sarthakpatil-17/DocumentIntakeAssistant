import { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  GitCompare,
  Loader2,
  ShieldCheck,
  ShieldOff,
  X,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EvidenceSnippet } from "@/features/documents/DocumentIntelligenceModal";
import { ApiError, documentsApi } from "@/lib/api";
import type {
  ComparisonImpact,
  DiffChangeType,
  DocumentComparisonResponse,
  DocumentItem,
  DocumentVersion,
} from "@/lib/types";

interface CompareDocumentsModalProps {
  workspaceId: string;
  documents: DocumentItem[];
  isLocalOnly: boolean;
  onJumpToSource: (documentId: string, versionId: string, page: number | null) => void;
  onClose: () => void;
}

interface VersionOption {
  key: string;
  document: DocumentItem;
  version: DocumentVersion;
  label: string;
}

const CHANGE_BADGE_VARIANT: Record<DiffChangeType, "success" | "destructive" | "warning" | "default"> = {
  added: "success",
  removed: "destructive",
  modified: "warning",
  formatting_only: "default",
};

function impactVariant(impact: ComparisonImpact): "destructive" | "warning" | "info" {
  if (impact === "high") return "destructive";
  if (impact === "medium") return "warning";
  return "info";
}

function formatCategory(cat: string): string {
  return cat.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

export function CompareDocumentsModal({
  workspaceId,
  documents,
  isLocalOnly,
  onJumpToSource,
  onClose,
}: CompareDocumentsModalProps) {
  const options = useMemo<VersionOption[]>(() => {
    const out: VersionOption[] = [];
    for (const doc of documents) {
      for (const ver of doc.versions ?? []) {
        if (ver.processing_status === "completed") {
          out.push({
            key: `${doc.id}::${ver.id}`,
            document: doc,
            version: ver,
            label: `${doc.title} — v${ver.version_number} (${ver.original_filename})`,
          });
        }
      }
    }
    return out;
  }, [documents]);

  const [sourceKey, setSourceKey] = useState<string>(options[0]?.key ?? "");
  const [targetKey, setTargetKey] = useState<string>(options[1]?.key ?? options[0]?.key ?? "");
  const [diffFilter, setDiffFilter] = useState<DiffChangeType | "all">("all");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<DocumentComparisonResponse | null>(null);
  const [error, setError] = useState("");
  const [errorCode, setErrorCode] = useState<string | null>(null);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const handleCompare = async () => {
    const src = options.find((o) => o.key === sourceKey);
    const tgt = options.find((o) => o.key === targetKey);
    if (!src || !tgt) return;

    setLoading(true);
    setError("");
    setErrorCode(null);
    try {
      const res = await documentsApi.compare(workspaceId, {
        source_document_id: src.document.id,
        source_version_id: src.version.id,
        target_document_id: tgt.document.id,
        target_version_id: tgt.version.id,
      });
      setResult(res);
      setDiffFilter("all");
    } catch (err) {
      setResult(null);
      if (err instanceof ApiError) {
        setErrorCode(err.code);
        setError(err.message);
      } else {
        setErrorCode(null);
        setError("Failed to compare documents.");
      }
    } finally {
      setLoading(false);
    }
  };

  const filteredDiffs = useMemo(() => {
    if (!result) return [];
    if (diffFilter === "all") return result.diffs;
    return result.diffs.filter((d) => d.change_type === diffFilter);
  }, [result, diffFilter]);

  const isLocalBlocked = errorCode === "LLM_BLOCKED_LOCAL_ONLY";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-3 backdrop-blur-xs sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label="Compare documents"
    >
      <div className="flex max-h-[92vh] w-full max-w-6xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-5 py-4 sm:px-6">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <GitCompare className="h-4 w-4 text-slate-700" />
              <h2 className="text-base font-bold text-slate-900">Compare Documents</h2>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              Select two parsed documents or two versions of the same document to inspect content
              and clause changes with source evidence.
            </p>
          </div>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close compare modal">
            <X className="h-4 w-4" />
          </Button>
        </div>

        {/* Selector bar */}
        <div className="grid gap-3 border-b border-slate-100 bg-slate-50/70 px-5 py-4 sm:grid-cols-[1fr_1fr_auto] sm:items-end sm:px-6">
          <div className="space-y-1">
            <label htmlFor="cmp-source" className="text-xs font-medium text-slate-600">
              Document A (Source)
            </label>
            <select
              id="cmp-source"
              value={sourceKey}
              onChange={(e) => setSourceKey(e.target.value)}
              disabled={loading || options.length === 0}
              className="h-9 w-full rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 outline-none focus:border-slate-400"
            >
              {options.map((opt) => (
                <option key={opt.key} value={opt.key}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <label htmlFor="cmp-target" className="text-xs font-medium text-slate-600">
              Document B (Target)
            </label>
            <select
              id="cmp-target"
              value={targetKey}
              onChange={(e) => setTargetKey(e.target.value)}
              disabled={loading || options.length === 0}
              className="h-9 w-full rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 outline-none focus:border-slate-400"
            >
              {options.map((opt) => (
                <option key={opt.key} value={opt.key}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <Button
            onClick={handleCompare}
            disabled={loading || !sourceKey || !targetKey || options.length === 0}
          >
            {loading ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                Comparing...
              </>
            ) : (
              <>
                <GitCompare className="h-4 w-4" />
                Compare
              </>
            )}
          </Button>
        </div>

        {/* Body */}
        <div className="min-h-[260px] flex-1 space-y-5 overflow-y-auto px-5 py-5 sm:px-6">
          {isLocalOnly && (
            <div className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
              <ShieldOff className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
              <div>
                <p className="font-semibold">Local-only workspace policy active</p>
                <p className="mt-0.5 text-amber-800">
                  Cloud Gemini comparison classification is blocked for this workspace. Comparison
                  runs only when a local/mock provider is configured.
                </p>
              </div>
            </div>
          )}

          {options.length === 0 && (
            <div className="flex h-40 flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 text-center text-sm text-slate-500">
              No completed parsed documents are available to compare yet.
            </div>
          )}

          {loading && (
            <div className="flex h-48 items-center justify-center gap-2 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              Computing deterministic diff and classifying substantive changes...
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
                  {isLocalBlocked ? "Comparison blocked (Local-only workspace)" : "Comparison failed"}
                </p>
                <p className="mt-0.5 text-xs">
                  {errorCode ? `${errorCode}: ` : ""}
                  {error}
                </p>
              </div>
            </div>
          )}

          {!loading && !error && result && !result.sufficient_content && (
            <div className="flex h-40 items-center justify-center rounded-xl border border-dashed border-slate-200 bg-slate-50/50 text-sm text-slate-600">
              {result.message || "Insufficient parsed content to compare these documents."}
            </div>
          )}

          {!loading && !error && result && result.sufficient_content && (
            <div className="space-y-5">
              {/* Stats & summary */}
              <section className="rounded-xl border border-slate-200 bg-white p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="success">+{result.stats.added_count} Added</Badge>
                  <Badge variant="destructive">-{result.stats.removed_count} Removed</Badge>
                  <Badge variant="warning">~{result.stats.modified_count} Modified</Badge>
                  <Badge variant="default">
                    {result.stats.formatting_only_count} Formatting-only
                  </Badge>
                  <Badge variant="info">{result.stats.unchanged_count} Unchanged</Badge>
                </div>

                {(result.identical || result.formatting_only_differences) && (
                  <div className="mt-3 flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
                    <CheckCircle2 className="h-4 w-4 shrink-0" />
                    <span>{result.summary}</span>
                  </div>
                )}

                {!result.identical && !result.formatting_only_differences && result.summary && (
                  <p className="mt-3 text-sm leading-6 text-slate-700">{result.summary}</p>
                )}
              </section>

              {/* Important Changes (LLM-classified with dual verified quotes) */}
              {result.important_changes.length > 0 && (
                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="mb-3 text-xs font-bold uppercase tracking-wider text-slate-500">
                    Important & Contract Changes ({result.important_changes.length})
                  </h3>
                  <div className="space-y-4">
                    {result.important_changes.map((ch, idx) => (
                      <div
                        key={`${ch.diff_id}-${idx}`}
                        className="border-b border-slate-100 pb-4 last:border-b-0 last:pb-0"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant={impactVariant(ch.impact)} className="uppercase">
                            {ch.impact} impact
                          </Badge>
                          <Badge variant={CHANGE_BADGE_VARIANT[ch.change_type]} className="capitalize">
                            {ch.change_type}
                          </Badge>
                          <Badge>{formatCategory(ch.category)}</Badge>
                          <span className="text-sm font-semibold text-slate-900">{ch.title}</span>
                        </div>
                        <p className="mt-1.5 text-sm leading-6 text-slate-700">{ch.explanation}</p>
                        <div className="mt-2 grid gap-3 lg:grid-cols-2">
                          <div>
                            <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
                              Document A Evidence ({result.source.title} v{result.source.version_number})
                            </p>
                            {ch.source_evidence ? (
                              <EvidenceSnippet
                                evidence={ch.source_evidence}
                                onJumpToPage={(page) =>
                                  onJumpToSource(
                                    result.source.document_id,
                                    result.source.version_id,
                                    page
                                  )
                                }
                              />
                            ) : (
                              <p className="mt-2 text-xs text-slate-400">Not present in Document A.</p>
                            )}
                          </div>
                          <div>
                            <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
                              Document B Evidence ({result.target.title} v{result.target.version_number})
                            </p>
                            {ch.target_evidence ? (
                              <EvidenceSnippet
                                evidence={ch.target_evidence}
                                onJumpToPage={(page) =>
                                  onJumpToSource(
                                    result.target.document_id,
                                    result.target.version_id,
                                    page
                                  )
                                }
                              />
                            ) : (
                              <p className="mt-2 text-xs text-slate-400">Not present in Document B.</p>
                            )}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* Deterministic Content Diff */}
              {result.diffs.length > 0 && (
                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500">
                      Content Diff ({filteredDiffs.length})
                    </h3>
                    <div className="flex flex-wrap gap-1.5">
                      {(["all", "added", "removed", "modified", "formatting_only"] as const).map(
                        (f) => (
                          <Button
                            key={f}
                            variant={diffFilter === f ? "default" : "outline"}
                            size="sm"
                            onClick={() => setDiffFilter(f)}
                          >
                            {f === "formatting_only" ? "Formatting" : f}
                          </Button>
                        )
                      )}
                    </div>
                  </div>

                  {filteredDiffs.length === 0 ? (
                    <p className="text-xs text-slate-400">No diff items match this filter.</p>
                  ) : (
                    <div className="space-y-3">
                      {filteredDiffs.map((d) => (
                        <div
                          key={d.diff_id}
                          className="rounded-lg border border-slate-100 bg-slate-50/40 p-3"
                        >
                          <div className="mb-2 flex flex-wrap items-center gap-2">
                            <Badge variant={CHANGE_BADGE_VARIANT[d.change_type]}>
                              {d.diff_id} · {d.change_type.replace("_", " ")}
                            </Badge>
                            {d.similarity !== null && d.change_type === "modified" && (
                              <span className="text-[11px] text-slate-500">
                                {(d.similarity * 100).toFixed(0)}% similar
                              </span>
                            )}
                          </div>
                          <div className="grid gap-3 lg:grid-cols-2">
                            <div>
                              <p className="mb-1 text-[11px] font-medium text-slate-400">
                                Document A
                                {d.source_evidence?.page_start
                                  ? ` · p.${d.source_evidence.page_start}`
                                  : ""}
                                {d.source_evidence?.section_path
                                  ? ` · ${d.source_evidence.section_path}`
                                  : ""}
                              </p>
                              <p className="whitespace-pre-wrap rounded-md border border-slate-200 bg-white p-2.5 text-xs leading-5 text-slate-700">
                                {d.source_text ?? "—"}
                              </p>
                            </div>
                            <div>
                              <p className="mb-1 text-[11px] font-medium text-slate-400">
                                Document B
                                {d.target_evidence?.page_start
                                  ? ` · p.${d.target_evidence.page_start}`
                                  : ""}
                                {d.target_evidence?.section_path
                                  ? ` · ${d.target_evidence.section_path}`
                                  : ""}
                              </p>
                              <p className="whitespace-pre-wrap rounded-md border border-slate-200 bg-white p-2.5 text-xs leading-5 text-slate-700">
                                {d.target_text ?? "—"}
                              </p>
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              )}

              <div className="flex items-start gap-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-[11px] text-slate-500">
                <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" />
                <p>{result.disclaimer}</p>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        {result && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-slate-50/70 px-5 py-3 text-[11px] text-slate-500 sm:px-6">
            <span>
              Sources: {result.metadata.source_origin}/{result.metadata.target_origin} · LLM{" "}
              {result.metadata.llm_called
                ? `${result.llm_model} (${result.metadata.batches_processed} batch(es), ${result.metadata.diff_items_analyzed}/${result.metadata.total_substantive_diffs} diffs analyzed)`
                : "skipped (no substantive diffs)"}
              {result.metadata.truncated ? " · bounded sample" : ""}
            </span>
            {result.metadata.rejected_evidence_count > 0 && (
              <span>
                {result.metadata.rejected_evidence_count} unverified item(s) filtered out
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
