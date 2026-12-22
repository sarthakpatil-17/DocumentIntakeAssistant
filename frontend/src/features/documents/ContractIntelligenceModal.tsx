import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Calendar,
  FileCheck2,
  FileText,
  Loader2,
  RefreshCw,
  Scale,
  ShieldCheck,
  ShieldOff,
  Users,
  X,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EvidenceSnippet } from "@/features/documents/DocumentIntelligenceModal";
import { ApiError, documentsApi } from "@/lib/api";
import type {
  ClauseStatus,
  ContractAnalysisResponse,
  ContractObligation,
  DocumentItem,
  DocumentVersion,
  RiskSeverity,
} from "@/lib/types";

interface ContractIntelligenceModalProps {
  workspaceId: string;
  document: DocumentItem;
  version: DocumentVersion;
  isLocalOnly: boolean;
  onJumpToPage: (page: number | null) => void;
  onClose: () => void;
}

const CLAUSE_TYPE_LABELS: Record<string, string> = {
  payment: "Payment",
  confidentiality: "Confidentiality",
  termination: "Termination",
  renewal: "Renewal",
  liability: "Liability",
  indemnification: "Indemnification",
  intellectual_property: "Intellectual Property",
  dispute_resolution: "Dispute Resolution",
  governing_law: "Governing Law",
  other: "Other",
};

function formatClauseStatus(status: ClauseStatus): string {
  if (status === "found") return "Found";
  if (status === "not_located_in_sample") return "Not located in sample";
  return "Not found in document";
}

function severityVariant(severity: RiskSeverity): "destructive" | "warning" | "info" {
  if (severity === "high") return "destructive";
  if (severity === "medium") return "warning";
  return "info";
}

export function ContractIntelligenceModal({
  workspaceId,
  document,
  version,
  isLocalOnly,
  onJumpToPage,
  onClose,
}: ContractIntelligenceModalProps) {
  const [data, setData] = useState<ContractAnalysisResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [errorCode, setErrorCode] = useState<string | null>(null);

  const runAnalysis = useCallback(async () => {
    setLoading(true);
    setError("");
    setErrorCode(null);
    try {
      const res = await documentsApi.analyzeContract(workspaceId, document.id, version.id);
      setData(res);
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorCode(err.code);
        setError(err.message);
      } else {
        setErrorCode(null);
        setError("Failed to analyze contract.");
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
    runAnalysis();
  }, [runAnalysis]);

  const obligationsByParty = useMemo(() => {
    const map = new Map<string, ContractObligation[]>();
    for (const ob of data?.obligations ?? []) {
      const key = ob.party || "Unspecified party";
      const list = map.get(key) ?? [];
      list.push(ob);
      map.set(key, list);
    }
    return Array.from(map.entries());
  }, [data]);

  const isLocalBlocked = errorCode === "LLM_BLOCKED_LOCAL_ONLY";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-3 backdrop-blur-xs sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label={`Contract intelligence for ${document.title}`}
    >
      <div className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-5 py-4 sm:px-6">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <Scale className="h-4 w-4 text-slate-700" />
              <h2 className="truncate text-base font-bold text-slate-900">
                Contract Intelligence
              </h2>
              <Badge variant="info">v{version.version_number}</Badge>
            </div>
            <p className="mt-1 truncate text-xs text-slate-500">
              {document.title} · {version.original_filename}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={runAnalysis} disabled={loading}>
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Re-analyze
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={onClose}
              aria-label="Close contract intelligence modal"
            >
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
                  Cloud Gemini contract analysis is blocked for this workspace. Analysis runs only
                  when a local/mock provider is configured.
                </p>
              </div>
            </div>
          )}

          {loading && (
            <div className="flex h-48 items-center justify-center gap-2 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              Analyzing clauses, obligations, and risks with evidence verification...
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
                    ? "Contract analysis blocked (Local-only workspace)"
                    : "Contract analysis failed"}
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
                {data.message || "Not enough parsed text is available for contract analysis."}
              </p>
            </div>
          )}

          {!loading && !error && data && data.sufficient_content && (
            <div className="space-y-5">
              {/* Overview & Key Dates */}
              <section className="rounded-xl border border-slate-200 bg-white p-4">
                <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                  <FileCheck2 className="h-3.5 w-3.5" />
                  Contract Overview
                </h3>
                <div className="grid gap-4 sm:grid-cols-3">
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
                      Contract Type
                    </p>
                    <p className="mt-1 text-sm font-semibold text-slate-900">
                      {data.contract_type.status === "found" && data.contract_type.value
                        ? data.contract_type.value
                        : formatClauseStatus(data.contract_type.status)}
                    </p>
                    {data.contract_type.evidence && (
                      <EvidenceSnippet
                        evidence={data.contract_type.evidence}
                        onJumpToPage={onJumpToPage}
                      />
                    )}
                  </div>
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
                      Effective Date
                    </p>
                    <p className="mt-1 text-sm font-semibold text-slate-900">
                      {data.effective_date.status === "found" && data.effective_date.date_text
                        ? data.effective_date.date_text
                        : formatClauseStatus(data.effective_date.status)}
                    </p>
                    {data.effective_date.normalized_date && (
                      <p className="text-[11px] text-slate-500">
                        ISO: {data.effective_date.normalized_date}
                      </p>
                    )}
                    {data.effective_date.evidence && (
                      <EvidenceSnippet
                        evidence={data.effective_date.evidence}
                        onJumpToPage={onJumpToPage}
                      />
                    )}
                  </div>
                  <div>
                    <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
                      Expiry Date
                    </p>
                    <p className="mt-1 text-sm font-semibold text-slate-900">
                      {data.expiry_date.status === "found" && data.expiry_date.date_text
                        ? data.expiry_date.date_text
                        : formatClauseStatus(data.expiry_date.status)}
                    </p>
                    {data.expiry_date.normalized_date && (
                      <p className="text-[11px] text-slate-500">
                        ISO: {data.expiry_date.normalized_date}
                      </p>
                    )}
                    {data.expiry_date.evidence && (
                      <EvidenceSnippet
                        evidence={data.expiry_date.evidence}
                        onJumpToPage={onJumpToPage}
                      />
                    )}
                  </div>
                </div>

                {data.clause_coverage.length > 0 && (
                  <div className="mt-4 border-t border-slate-100 pt-3">
                    <p className="mb-2 text-[11px] font-medium uppercase tracking-wide text-slate-400">
                      Core Clause Coverage
                    </p>
                    <div className="flex flex-wrap gap-2">
                      {data.clause_coverage.map((cov) => (
                        <Badge
                          key={cov.clause_type}
                          variant={
                            cov.status === "found"
                              ? "success"
                              : cov.status === "not_located_in_sample"
                                ? "warning"
                                : "default"
                          }
                          title={formatClauseStatus(cov.status)}
                        >
                          {CLAUSE_TYPE_LABELS[cov.clause_type] ?? cov.clause_type}:{" "}
                          {cov.status === "found"
                            ? `${cov.count}`
                            : cov.status === "not_located_in_sample"
                              ? "unlocated"
                              : "absent"}
                        </Badge>
                      ))}
                    </div>
                  </div>
                )}
              </section>

              {/* Risk Findings */}
              <section className="rounded-xl border border-slate-200 bg-white p-4">
                <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  Potential Risk Findings ({data.risks.length})
                </h3>
                {data.risks.length === 0 ? (
                  <p className="text-xs text-slate-400">
                    No specific risk conditions were flagged in the analyzed text.
                  </p>
                ) : (
                  <div className="space-y-4">
                    {data.risks.map((risk, idx) => (
                      <div
                        key={`${risk.category}-${idx}`}
                        className="border-b border-slate-100 pb-4 last:border-b-0 last:pb-0"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant={severityVariant(risk.severity)} className="uppercase">
                            {risk.severity}
                          </Badge>
                          <span className="text-sm font-semibold text-slate-900">{risk.title}</span>
                          {risk.relevant_clause && <Badge>{risk.relevant_clause}</Badge>}
                          {!risk.clause_present && (
                            <Badge variant="default">Not found in document</Badge>
                          )}
                        </div>
                        <p className="mt-1.5 text-sm leading-6 text-slate-700">
                          {risk.explanation}
                        </p>
                        {risk.evidence && (
                          <EvidenceSnippet evidence={risk.evidence} onJumpToPage={onJumpToPage} />
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>

              {/* Parties & Deadlines */}
              <div className="grid gap-4 lg:grid-cols-2">
                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                    <Users className="h-3.5 w-3.5" />
                    Parties ({data.parties.length})
                  </h3>
                  {data.parties.length === 0 ? (
                    <p className="text-xs text-slate-400">No parties identified.</p>
                  ) : (
                    <div className="space-y-3">
                      {data.parties.map((party, idx) => (
                        <div
                          key={`${party.name}-${idx}`}
                          className="border-b border-slate-100 pb-3 last:border-b-0 last:pb-0"
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-slate-900">
                              {party.name}
                            </span>
                            {party.role && <Badge>{party.role}</Badge>}
                          </div>
                          <EvidenceSnippet evidence={party.evidence} onJumpToPage={onJumpToPage} />
                        </div>
                      ))}
                    </div>
                  )}
                </section>

                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="mb-3 flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                    <Calendar className="h-3.5 w-3.5" />
                    Key Deadlines & Conditions ({data.deadlines.length})
                  </h3>
                  {data.deadlines.length === 0 ? (
                    <p className="text-xs text-slate-400">No deadlines identified.</p>
                  ) : (
                    <div className="space-y-3">
                      {data.deadlines.map((dl, idx) => (
                        <div
                          key={`${dl.title}-${idx}`}
                          className="border-b border-slate-100 pb-3 last:border-b-0 last:pb-0"
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-slate-900">{dl.title}</span>
                            <Badge variant="info">{dl.date_or_timing}</Badge>
                            {dl.party && <Badge>{dl.party}</Badge>}
                          </div>
                          <EvidenceSnippet evidence={dl.evidence} onJumpToPage={onJumpToPage} />
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              </div>

              {/* Obligations by Party */}
              <section className="rounded-xl border border-slate-200 bg-white p-4">
                <h3 className="mb-3 text-xs font-bold uppercase tracking-wider text-slate-500">
                  Obligations by Party ({data.obligations.length})
                </h3>
                {obligationsByParty.length === 0 ? (
                  <p className="text-xs text-slate-400">No party obligations identified.</p>
                ) : (
                  <div className="space-y-4">
                    {obligationsByParty.map(([partyName, obs]) => (
                      <div key={partyName} className="space-y-2">
                        <p className="text-xs font-bold uppercase tracking-wide text-slate-700">
                          {partyName}
                        </p>
                        <div className="space-y-3 pl-2">
                          {obs.map((ob, idx) => (
                            <div
                              key={`${partyName}-${idx}`}
                              className="border-b border-slate-100 pb-3 last:border-b-0 last:pb-0"
                            >
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-sm text-slate-800">{ob.obligation}</span>
                                {ob.deadline_or_timing && (
                                  <Badge variant="info">{ob.deadline_or_timing}</Badge>
                                )}
                              </div>
                              <EvidenceSnippet evidence={ob.evidence} onJumpToPage={onJumpToPage} />
                            </div>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>

              {/* Important Clauses */}
              <section className="rounded-xl border border-slate-200 bg-white p-4">
                <h3 className="mb-3 text-xs font-bold uppercase tracking-wider text-slate-500">
                  Important Clauses ({data.clauses.length})
                </h3>
                {data.clauses.length === 0 ? (
                  <p className="text-xs text-slate-400">No clauses identified.</p>
                ) : (
                  <div className="space-y-4">
                    {data.clauses.map((cl, idx) => (
                      <div
                        key={`${cl.clause_type}-${idx}`}
                        className="border-b border-slate-100 pb-4 last:border-b-0 last:pb-0"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant="info">
                            {CLAUSE_TYPE_LABELS[cl.clause_type] ?? cl.clause_type}
                          </Badge>
                          <span className="text-sm font-semibold text-slate-900">{cl.title}</span>
                          {cl.notice_period && (
                            <Badge>Notice: {cl.notice_period}</Badge>
                          )}
                          {cl.auto_renewal === true && (
                            <Badge variant="warning">Auto-renewal</Badge>
                          )}
                        </div>
                        <p className="mt-1 text-sm leading-6 text-slate-700">{cl.summary}</p>
                        <EvidenceSnippet evidence={cl.evidence} onJumpToPage={onJumpToPage} />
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
              {data.metadata.truncated
                ? " (bounded sample — unlocated clauses are marked, not treated as absent)"
                : ""}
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
