import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  Database,
  Download,
  Eye,
  FileText,
  GitCompare,
  Loader2,
  RefreshCw,
  RotateCcw,
  Scale,
  Sparkles,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useAuth } from "@/features/auth/AuthContext";
import { CompareDocumentsModal } from "@/features/documents/CompareDocumentsModal";
import { ContractIntelligenceModal } from "@/features/documents/ContractIntelligenceModal";
import { DocumentIntelligenceModal } from "@/features/documents/DocumentIntelligenceModal";
import { DocumentUploadCard } from "@/features/documents/DocumentUploadCard";
import { IndexingStatusBadge } from "@/features/documents/IndexingStatusBadge";
import { ParsedContentViewer } from "@/features/documents/ParsedContentViewer";
import { ProcessingStatusBadge } from "@/features/documents/ProcessingStatusBadge";
import { ApiError, documentsApi } from "@/lib/api";
import {
  DOCUMENT_TYPE_LABELS,
  PROCESSING_STATUS_LABELS,
  formatBytes,
  formatDateTime,
  formatDocumentType,
  formatFileExtension,
  isActiveIndexingStatus,
  isActiveProcessingStatus,
} from "@/lib/format";
import type {
  DocumentItem,
  DocumentType,
  DocumentVersion,
  ProcessingStatus,
} from "@/lib/types";

const POLL_INTERVAL_MS = 4000;

function getCurrentVersion(doc: DocumentItem): DocumentVersion | null {
  if (!doc.versions || doc.versions.length === 0) return null;
  if (doc.current_version_id) {
    const matched = doc.versions.find((v) => v.id === doc.current_version_id);
    if (matched) return matched;
  }
  return doc.versions[doc.versions.length - 1] ?? null;
}

export function DocumentsPage() {
  const { activeWorkspace } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const workspaceId = activeWorkspace?.workspace_id ?? "";
  const canMutate =
    activeWorkspace?.role === "admin" ||
    activeWorkspace?.role === "reviewer" ||
    activeWorkspace?.role === "analyst";

  const [items, setItems] = useState<DocumentItem[]>([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState<ProcessingStatus | "all">("all");
  const [typeFilter, setTypeFilter] = useState<DocumentType | "all">("all");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [retryingVersionId, setRetryingVersionId] = useState<string | null>(null);
  const [indexingVersionId, setIndexingVersionId] = useState<string | null>(null);
  const [downloadingVersionId, setDownloadingVersionId] = useState<string | null>(null);
  const [viewerTarget, setViewerTarget] = useState<{
    document: DocumentItem;
    version: DocumentVersion;
    initialPage?: number | null;
  } | null>(null);
  const [intelligenceTarget, setIntelligenceTarget] = useState<{
    document: DocumentItem;
    version: DocumentVersion;
  } | null>(null);
  const [contractTarget, setContractTarget] = useState<{
    document: DocumentItem;
    version: DocumentVersion;
  } | null>(null);
  const [compareOpen, setCompareOpen] = useState(false);

  const pollingInFlightRef = useRef(false);
  const fetchSeqRef = useRef(0);

  const fetchDocuments = useCallback(async () => {
    if (!workspaceId) return;
    const seq = ++fetchSeqRef.current;
    setLoading(true);
    setError("");
    try {
      const res = await documentsApi.list(workspaceId, {
        processing_status: statusFilter === "all" ? undefined : statusFilter,
        document_type: typeFilter === "all" ? undefined : typeFilter,
        limit: 50,
        offset: 0,
      });
      if (seq !== fetchSeqRef.current) return;
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      if (seq !== fetchSeqRef.current) return;
      setError(err instanceof Error ? err.message : "Failed to load documents.");
    } finally {
      if (seq === fetchSeqRef.current) {
        setLoading(false);
      }
    }
  }, [workspaceId, statusFilter, typeFilter]);

  // Reset UI state when active workspace changes.
  useEffect(() => {
    setViewerTarget(null);
    setIntelligenceTarget(null);
    setContractTarget(null);
    setCompareOpen(false);
    setActionError("");
    fetchDocuments();
  }, [fetchDocuments]);

  const activeTargets = useMemo(() => {
    const targets: Array<{ docId: string; versionId: string }> = [];
    for (const doc of items) {
      const ver = getCurrentVersion(doc);
      if (
        ver &&
        (isActiveProcessingStatus(ver.processing_status) ||
          isActiveIndexingStatus(ver.indexing_status))
      ) {
        targets.push({ docId: doc.id, versionId: ver.id });
      }
    }
    return targets;
  }, [items]);

  // Open parsed viewer when navigating from SearchPage ("View in Document").
  useEffect(() => {
    const targetDocId = searchParams.get("doc");
    if (!targetDocId || items.length === 0) return;

    const matchedDoc = items.find((d) => d.id === targetDocId);
    if (!matchedDoc) return;

    const targetVerId = searchParams.get("version");
    const matchedVer =
      (targetVerId && matchedDoc.versions.find((v) => v.id === targetVerId)) ||
      getCurrentVersion(matchedDoc);
    if (!matchedVer || matchedVer.processing_status !== "completed") return;

    const pageParam = searchParams.get("page");
    const parsedPage = pageParam ? Number(pageParam) : null;
    const initialPage =
      parsedPage !== null && Number.isInteger(parsedPage) && parsedPage >= 1
        ? parsedPage
        : null;

    setViewerTarget({ document: matchedDoc, version: matchedVer, initialPage });
    const nextParams = new URLSearchParams(searchParams);
    nextParams.delete("doc");
    nextParams.delete("version");
    nextParams.delete("page");
    setSearchParams(nextParams, { replace: true });
  }, [items, searchParams, setSearchParams]);

  const activeTargetsKey = activeTargets
    .map((t) => `${t.docId}:${t.versionId}`)
    .join(",");

  // Smart status polling: only runs while at least one document is uploaded/queued/processing,
  // pauses when browser tab is hidden, and never sends overlapping poll requests.
  useEffect(() => {
    if (!workspaceId || !activeTargetsKey) return;

    const targets = activeTargetsKey.split(",").map((pair) => {
      const [docId, versionId] = pair.split(":");
      return { docId, versionId };
    });

    let cancelled = false;
    const pollOnce = async () => {
      if (cancelled || pollingInFlightRef.current || document.visibilityState === "hidden") {
        return;
      }
      pollingInFlightRef.current = true;
      try {
        const updates = await Promise.all(
          targets.map(async (target) => {
            try {
              const status = await documentsApi.getStatus(
                workspaceId,
                target.docId,
                target.versionId
              );
              return { docId: target.docId, status };
            } catch {
              return null;
            }
          })
        );
        if (cancelled) return;
        const statusMap = new Map(
          updates
            .filter((entry): entry is NonNullable<typeof entry> => entry !== null)
            .map((entry) => [entry.docId, entry.status])
        );
        if (statusMap.size > 0) {
          setItems((prev) =>
            prev.map((doc) => {
              const nextStatus = statusMap.get(doc.id);
              if (!nextStatus) return doc;
              return {
                ...doc,
                versions: doc.versions.map((ver) =>
                  ver.id === nextStatus.id ? { ...ver, ...nextStatus } : ver
                ),
              };
            })
          );
        }
      } finally {
        pollingInFlightRef.current = false;
      }
    };

    const timer = window.setInterval(pollOnce, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [workspaceId, activeTargetsKey]);

  const handleRetry = async (doc: DocumentItem, version: DocumentVersion) => {
    if (!workspaceId || !canMutate) return;
    setActionError("");
    setRetryingVersionId(version.id);
    try {
      const res = await documentsApi.retry(workspaceId, doc.id, version.id);
      setItems((prev) =>
        prev.map((item) =>
          item.id === doc.id
            ? {
                ...item,
                versions: item.versions.map((ver) =>
                  ver.id === res.version.id ? { ...ver, ...res.version } : ver
                ),
              }
            : item
        )
      );
    } catch (err) {
      if (err instanceof ApiError) {
        setActionError(err.code ? `${err.message} (${err.code})` : err.message);
      } else {
        setActionError("Unable to retry document processing.");
      }
    } finally {
      setRetryingVersionId(null);
    }
  };

  const handleIndex = async (doc: DocumentItem, version: DocumentVersion) => {
    if (!workspaceId || !canMutate) return;
    setActionError("");
    setIndexingVersionId(version.id);
    try {
      const res = await documentsApi.index(workspaceId, doc.id, version.id);
      setItems((prev) =>
        prev.map((item) =>
          item.id === doc.id
            ? {
                ...item,
                versions: item.versions.map((ver) =>
                  ver.id === res.version.id ? { ...ver, ...res.version } : ver
                ),
              }
            : item
        )
      );
    } catch (err) {
      if (err instanceof ApiError) {
        setActionError(err.code ? `${err.message} (${err.code})` : err.message);
      } else {
        setActionError("Unable to enqueue document indexing.");
      }
    } finally {
      setIndexingVersionId(null);
    }
  };

  const handleDownload = async (doc: DocumentItem, version: DocumentVersion) => {
    if (!workspaceId) return;
    setActionError("");
    setDownloadingVersionId(version.id);
    try {
      await documentsApi.downloadFile(workspaceId, doc.id, version.id, version.original_filename);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to download file.");
    } finally {
      setDownloadingVersionId(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-950">Documents</h1>
          <p className="mt-1 text-sm text-slate-500">
            Secure PDF and DOCX ingestion, async parsing status, and structured document preview.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => setCompareOpen(true)}
            disabled={items.length === 0}
          >
            <GitCompare className="h-3.5 w-3.5" />
            Compare
          </Button>
          <Button variant="outline" size="sm" onClick={fetchDocuments} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        </div>
      </div>

      {canMutate ? (
        <DocumentUploadCard
          workspaceId={workspaceId}
          onUploaded={() => {
            fetchDocuments();
          }}
        />
      ) : (
        <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-600">
          You have <strong className="capitalize">{activeWorkspace?.role}</strong> access in this
          workspace. Uploading and retrying document processing require Analyst, Reviewer, or Admin
          permissions.
        </div>
      )}

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle className="text-base">Workspace Documents ({total})</CardTitle>
            <CardDescription>
              {activeTargets.length > 0
                ? `Auto-refreshing status for ${activeTargets.length} active job${activeTargets.length === 1 ? "" : "s"} every 4s.`
                : "Showing uploaded contracts and their latest parsing status."}
            </CardDescription>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Filter by processing status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as ProcessingStatus | "all")}
              className="h-9 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 outline-none focus:border-slate-400"
            >
              <option value="all">All statuses</option>
              {(Object.keys(PROCESSING_STATUS_LABELS) as ProcessingStatus[]).map((st) => (
                <option key={st} value={st}>
                  {PROCESSING_STATUS_LABELS[st]}
                </option>
              ))}
            </select>

            <select
              aria-label="Filter by document type"
              value={typeFilter}
              onChange={(e) => setTypeFilter(e.target.value as DocumentType | "all")}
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
        </CardHeader>

        <CardContent>
          {actionError && (
            <div
              role="alert"
              className="mb-4 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-700"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{actionError}</span>
            </div>
          )}

          {loading && items.length === 0 && (
            <div className="flex h-36 items-center justify-center gap-2 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading workspace documents...
            </div>
          )}

          {!loading && error && (
            <div className="flex flex-col items-start gap-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">
              <div className="flex items-center gap-2">
                <AlertCircle className="h-4 w-4 shrink-0" />
                <span>{error}</span>
              </div>
              <Button variant="outline" size="sm" onClick={fetchDocuments}>
                Try Again
              </Button>
            </div>
          )}

          {!loading && !error && items.length === 0 && (
            <div className="flex h-40 flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 bg-slate-50/50 text-center">
              <FileText className="mb-2 h-7 w-7 text-slate-300" />
              <p className="text-sm font-medium text-slate-700">No documents found</p>
              <p className="mt-1 text-xs text-slate-400">
                {statusFilter !== "all" || typeFilter !== "all"
                  ? "Try clearing your filters to see all documents."
                  : canMutate
                    ? "Upload a PDF or DOCX contract above to start parsing."
                    : "Documents uploaded by analysts or reviewers will appear here."}
              </p>
            </div>
          )}

          {!error && items.length > 0 && (
            <div className="divide-y divide-slate-100">
              {items.map((doc) => {
                const version = getCurrentVersion(doc);
                return (
                  <div
                    key={doc.id}
                    className="flex flex-col gap-3 py-4 lg:flex-row lg:items-center lg:justify-between"
                  >
                    <div className="min-w-0 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="truncate text-sm font-semibold text-slate-900">{doc.title}</p>
                        <Badge>{formatDocumentType(doc.document_type)}</Badge>
                        {version && (
                          <ProcessingStatusBadge
                            status={version.processing_status}
                            ocrUsed={version.ocr_used}
                            ocrEngine={version.ocr_engine}
                          />
                        )}
                        {version &&
                          (version.processing_status === "completed" ||
                            (version.indexing_status &&
                              version.indexing_status !== "not_indexed")) && (
                            <IndexingStatusBadge
                              status={version.indexing_status ?? "not_indexed"}
                              chunkCount={version.chunk_count}
                            />
                          )}
                      </div>

                      {version && (
                        <p className="text-xs text-slate-500">
                          <span className="font-medium text-slate-700">
                            {version.original_filename}
                          </span>{" "}
                          · {formatFileExtension(version.original_filename)} ·{" "}
                          {formatBytes(version.byte_size)}
                          {version.page_count !== null ? ` · ${version.page_count} pg` : ""} ·
                          Uploaded {formatDateTime(version.created_at)}
                        </p>
                      )}

                      {version?.processing_status === "failed" && version.error_detail_safe && (
                        <div className="flex items-start gap-1.5 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                          <span>
                            {version.error_code ? `${version.error_code}: ` : ""}
                            {version.error_detail_safe}
                          </span>
                        </div>
                      )}

                      {version?.indexing_status === "failed" && version.indexing_error_detail_safe && (
                        <div className="flex items-start gap-1.5 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                          <span>
                            Indexing: {version.indexing_error_code ? `${version.indexing_error_code}: ` : ""}
                            {version.indexing_error_detail_safe}
                          </span>
                        </div>
                      )}

                      {version?.indexing_status === "blocked_local_only" &&
                        version.indexing_error_detail_safe && (
                          <div className="flex items-start gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs text-amber-800">
                            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                            <span>
                              {version.indexing_error_code ? `${version.indexing_error_code}: ` : ""}
                              {version.indexing_error_detail_safe}
                            </span>
                          </div>
                        )}
                    </div>

                    {version && (
                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={version.processing_status !== "completed"}
                          title={
                            version.processing_status === "completed"
                              ? "Inspect parsed pages, headings, and tables"
                              : "Available after parsing completes"
                          }
                          onClick={() => setViewerTarget({ document: doc, version })}
                        >
                          <Eye className="h-3.5 w-3.5" />
                          View Parsed
                        </Button>

                        {version.processing_status === "completed" && (
                          <>
                            <Button
                              variant="outline"
                              size="sm"
                              title="Extract structured document intelligence with source evidence"
                              onClick={() => setIntelligenceTarget({ document: doc, version })}
                            >
                              <Sparkles className="h-3.5 w-3.5" />
                              Intelligence
                            </Button>
                            <Button
                              variant="outline"
                              size="sm"
                              title="Analyze contract clauses, obligations, and risks"
                              onClick={() => setContractTarget({ document: doc, version })}
                            >
                              <Scale className="h-3.5 w-3.5" />
                              Contract
                            </Button>
                          </>
                        )}

                        <Button
                          variant="outline"
                          size="sm"
                          disabled={downloadingVersionId === version.id}
                          onClick={() => handleDownload(doc, version)}
                        >
                          {downloadingVersionId === version.id ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Download className="h-3.5 w-3.5" />
                          )}
                          Download
                        </Button>

                        {version.processing_status === "completed" && canMutate && (
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={
                              indexingVersionId === version.id ||
                              isActiveIndexingStatus(version.indexing_status)
                            }
                            onClick={() => handleIndex(doc, version)}
                          >
                            {indexingVersionId === version.id ||
                            isActiveIndexingStatus(version.indexing_status) ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <Database className="h-3.5 w-3.5" />
                            )}
                            {version.indexing_status === "indexed" ||
                            version.indexing_status === "blocked_local_only"
                              ? "Re-index"
                              : version.indexing_status === "failed"
                                ? "Retry Index"
                                : "Index"}
                          </Button>
                        )}

                        {version.processing_status === "failed" && canMutate && (
                          <Button
                            variant="default"
                            size="sm"
                            disabled={retryingVersionId === version.id}
                            onClick={() => handleRetry(doc, version)}
                          >
                            {retryingVersionId === version.id ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <RotateCcw className="h-3.5 w-3.5" />
                            )}
                            Retry
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {viewerTarget && (
        <ParsedContentViewer
          workspaceId={workspaceId}
          document={viewerTarget.document}
          version={viewerTarget.version}
          initialPage={viewerTarget.initialPage}
          onClose={() => setViewerTarget(null)}
        />
      )}

      {intelligenceTarget && (
        <DocumentIntelligenceModal
          workspaceId={workspaceId}
          document={intelligenceTarget.document}
          version={intelligenceTarget.version}
          isLocalOnly={activeWorkspace?.data_residency_policy === "local_only"}
          onJumpToPage={(page) => {
            const target = intelligenceTarget;
            setIntelligenceTarget(null);
            setViewerTarget({
              document: target.document,
              version: target.version,
              initialPage: page,
            });
          }}
          onClose={() => setIntelligenceTarget(null)}
        />
      )}

      {contractTarget && (
        <ContractIntelligenceModal
          workspaceId={workspaceId}
          document={contractTarget.document}
          version={contractTarget.version}
          isLocalOnly={activeWorkspace?.data_residency_policy === "local_only"}
          onJumpToPage={(page) => {
            const target = contractTarget;
            setContractTarget(null);
            setViewerTarget({
              document: target.document,
              version: target.version,
              initialPage: page,
            });
          }}
          onClose={() => setContractTarget(null)}
        />
      )}

      {compareOpen && (
        <CompareDocumentsModal
          workspaceId={workspaceId}
          documents={items}
          isLocalOnly={activeWorkspace?.data_residency_policy === "local_only"}
          onJumpToSource={(docId, verId, page) => {
            const matchedDoc = items.find((d) => d.id === docId);
            const matchedVer = matchedDoc?.versions.find((v) => v.id === verId);
            setCompareOpen(false);
            if (matchedDoc && matchedVer) {
              setViewerTarget({
                document: matchedDoc,
                version: matchedVer,
                initialPage: page,
              });
            }
          }}
          onClose={() => setCompareOpen(false)}
        />
      )}
    </div>
  );
}
