import { useEffect, useMemo, useState } from "react";
import { AlertCircle, ChevronLeft, ChevronRight, FileText, Loader2, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ProcessingStatusBadge } from "@/features/documents/ProcessingStatusBadge";
import { ApiError, documentsApi } from "@/lib/api";
import { BLOCK_TYPE_LABELS } from "@/lib/format";
import type {
  BlockType,
  DocumentBlock,
  DocumentItem,
  DocumentParsedContentResponse,
  DocumentVersion,
} from "@/lib/types";

interface ParsedContentViewerProps {
  workspaceId: string;
  document: DocumentItem;
  version: DocumentVersion;
  initialPage?: number | null;
  onClose: () => void;
}

const BLOCK_TYPES: BlockType[] = [
  "heading",
  "paragraph",
  "list_item",
  "table",
  "header",
  "footer",
  "caption",
  "other",
];

const PAGE_SIZE = 25;

function BlockRenderer({ block }: { block: DocumentBlock }) {
  if (block.block_type === "heading") {
    const level = block.heading_level ?? 2;
    const sizeClass =
      level === 1
        ? "text-lg font-bold text-slate-950"
        : level === 2
          ? "text-base font-bold text-slate-900"
          : "text-sm font-semibold text-slate-800";
    return (
      <div className="space-y-1">
        <div className="flex items-center gap-2">
          <Badge variant="info">H{level}</Badge>
          {block.section_path && (
            <span className="truncate text-[11px] text-slate-400">{block.section_path}</span>
          )}
        </div>
        <p className={sizeClass}>{block.text}</p>
      </div>
    );
  }

  if (block.block_type === "list_item") {
    return (
      <div className="flex items-start gap-2.5 pl-2 text-sm leading-6 text-slate-700">
        <span className="mt-2.5 h-1.5 w-1.5 shrink-0 rounded-full bg-slate-400" />
        <span>{block.text}</span>
      </div>
    );
  }

  if (block.block_type === "table") {
    const headers = block.table_json?.headers ?? [];
    const rows = block.table_json?.rows ?? [];
    if (headers.length > 0 || rows.length > 0) {
      return (
        <div className="space-y-1.5">
          <Badge>Table</Badge>
          <div className="overflow-x-auto rounded-lg border border-slate-200">
            <table className="min-w-full divide-y divide-slate-200 text-xs">
              {headers.length > 0 && (
                <thead className="bg-slate-50">
                  <tr>
                    {headers.map((cell, idx) => (
                      <th
                        key={idx}
                        className="px-3 py-2 text-left font-semibold text-slate-700"
                      >
                        {cell}
                      </th>
                    ))}
                  </tr>
                </thead>
              )}
              <tbody className="divide-y divide-slate-100 bg-white">
                {rows.map((row, rIdx) => (
                  <tr key={rIdx}>
                    {row.map((cell, cIdx) => (
                      <td key={cIdx} className="px-3 py-2 text-slate-600">
                        {cell}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      );
    }
    return (
      <pre className="overflow-x-auto rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
        {block.text}
      </pre>
    );
  }

  if (block.block_type === "header" || block.block_type === "footer" || block.block_type === "caption") {
    return (
      <div className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-500">
        <span className="mr-2 font-semibold uppercase tracking-wide text-slate-400">
          {BLOCK_TYPE_LABELS[block.block_type]}
        </span>
        {block.text}
      </div>
    );
  }

  return <p className="whitespace-pre-wrap text-sm leading-6 text-slate-700">{block.text}</p>;
}

export function ParsedContentViewer({
  workspaceId,
  document,
  version,
  initialPage = null,
  onClose,
}: ParsedContentViewerProps) {
  const [selectedPage, setSelectedPage] = useState<number | "all">(
    initialPage !== null && initialPage >= 1 ? initialPage : "all"
  );
  const [selectedBlockType, setSelectedBlockType] = useState<BlockType | "all">("all");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<DocumentParsedContentResponse | null>(null);
  const [knownPages, setKnownPages] = useState<number[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  useEffect(() => {
    if (initialPage === null) return;
    let active = true;
    documentsApi
      .getParsed(workspaceId, document.id, version.id, { limit: 1, offset: 0 })
      .then((res) => {
        if (active && res.pages.length > 0) {
          setKnownPages(res.pages.map((p) => p.page_number));
        }
      })
      .catch(() => {
        // Non-fatal: page selector falls back to current page response.
      });
    return () => {
      active = false;
    };
  }, [workspaceId, document.id, version.id, initialPage]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    documentsApi
      .getParsed(workspaceId, document.id, version.id, {
        page: selectedPage === "all" ? undefined : selectedPage,
        block_type: selectedBlockType === "all" ? undefined : selectedBlockType,
        limit: PAGE_SIZE,
        offset,
      })
      .then((res) => {
        if (!active) return;
        setData(res);
        if (selectedPage === "all" && res.pages.length > 0) {
          setKnownPages(res.pages.map((p) => p.page_number));
        }
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError) {
          setError(err.code ? `${err.message} (${err.code})` : err.message);
        } else {
          setError("Failed to load parsed content.");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [workspaceId, document.id, version.id, selectedPage, selectedBlockType, offset]);

  const groupedBlocks = useMemo(() => {
    const groups = new Map<string, { title: string; blocks: DocumentBlock[] }>();
    for (const block of data?.blocks ?? []) {
      const key = block.page_number !== null ? `page-${block.page_number}` : "unpaginated";
      const title =
        block.page_number !== null ? `Page ${block.page_number}` : "Document Content (Unpaginated)";
      const existing = groups.get(key);
      if (existing) {
        existing.blocks.push(block);
      } else {
        groups.set(key, { title, blocks: [block] });
      }
    }
    return Array.from(groups.entries());
  }, [data]);

  const totalBlocks = data?.total_blocks ?? 0;
  const pageIndex = Math.floor(offset / PAGE_SIZE) + 1;
  const totalPages = Math.max(1, Math.ceil(totalBlocks / PAGE_SIZE));

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-3 backdrop-blur-xs sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label={`Parsed content for ${document.title}`}
    >
      <div className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-5 py-4 sm:px-6">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <FileText className="h-4 w-4 text-slate-500" />
              <h2 className="truncate text-base font-bold text-slate-900">{document.title}</h2>
              <ProcessingStatusBadge
                status={version.processing_status}
                ocrUsed={version.ocr_used}
                ocrEngine={version.ocr_engine}
              />
            </div>
            <p className="mt-1 text-xs text-slate-500">
              {version.original_filename}
              {version.page_count !== null ? ` · ${version.page_count} page(s)` : " · Unpaginated DOCX"}
              {version.parser_name ? ` · Parser: ${version.parser_name}` : ""}
              {version.parse_duration_ms !== null ? ` (${version.parse_duration_ms} ms)` : ""}
            </p>
          </div>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close parsed viewer">
            <X className="h-4 w-4" />
          </Button>
        </div>

        {/* Filters */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 bg-slate-50/70 px-5 py-3 sm:px-6">
          <div className="flex flex-wrap items-center gap-2">
            {knownPages.length > 0 && (
              <select
                aria-label="Filter by page"
                value={selectedPage}
                onChange={(e) => {
                  const val = e.target.value;
                  setSelectedPage(val === "all" ? "all" : Number(val));
                  setOffset(0);
                }}
                className="h-8 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 outline-none focus:border-slate-400"
              >
                <option value="all">All pages ({knownPages.length})</option>
                {knownPages.map((pno) => (
                  <option key={pno} value={pno}>
                    Page {pno}
                  </option>
                ))}
              </select>
            )}

            <select
              aria-label="Filter by block type"
              value={selectedBlockType}
              onChange={(e) => {
                setSelectedBlockType(e.target.value as BlockType | "all");
                setOffset(0);
              }}
              className="h-8 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 outline-none focus:border-slate-400"
            >
              <option value="all">All block types</option>
              {BLOCK_TYPES.map((bt) => (
                <option key={bt} value={bt}>
                  {BLOCK_TYPE_LABELS[bt]}
                </option>
              ))}
            </select>
          </div>

          <span className="text-xs text-slate-500">
            {totalBlocks} matching block{totalBlocks === 1 ? "" : "s"}
          </span>
        </div>

        {/* Content */}
        <div className="min-h-[260px] flex-1 overflow-y-auto px-5 py-5 sm:px-6">
          {loading && (
            <div className="flex h-48 items-center justify-center gap-2 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading parsed content...
            </div>
          )}

          {!loading && error && (
            <div className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {!loading && !error && groupedBlocks.length === 0 && (
            <div className="flex h-48 flex-col items-center justify-center text-center text-sm text-slate-500">
              <p className="font-medium text-slate-700">No blocks match the current filters.</p>
              <p className="mt-1 text-xs text-slate-400">
                Try selecting a different page or clearing the block-type filter.
              </p>
            </div>
          )}

          {!loading && !error && groupedBlocks.length > 0 && (
            <div className="space-y-6">
              {groupedBlocks.map(([groupKey, group]) => (
                <section
                  key={groupKey}
                  className="rounded-xl border border-slate-200 bg-white p-4 sm:p-5"
                >
                  <h3 className="mb-4 border-b border-slate-100 pb-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                    {group.title}
                  </h3>
                  <div className="space-y-4">
                    {group.blocks.map((block) => (
                      <BlockRenderer key={block.id} block={block} />
                    ))}
                  </div>
                </section>
              ))}
            </div>
          )}
        </div>

        {/* Pagination Footer */}
        <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50/70 px-5 py-3 sm:px-6">
          <span className="text-xs text-slate-500">
            Page {pageIndex} of {totalPages}
          </span>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={loading || offset === 0}
              onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              Prev
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={loading || offset + PAGE_SIZE >= totalBlocks}
              onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
            >
              Next
              <ChevronRight className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
