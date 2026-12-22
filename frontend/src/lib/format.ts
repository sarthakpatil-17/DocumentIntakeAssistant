import type { BlockType, DocumentType, IndexingStatus, ProcessingStatus } from "@/lib/types";

export const MAX_UPLOAD_BYTES = 26_214_400; // 25 MB (matches backend default)

export const ALLOWED_EXTENSIONS: Record<string, string> = {
  ".pdf": "application/pdf",
  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
};

export const DOCUMENT_TYPE_LABELS: Record<DocumentType, string> = {
  unknown: "Auto / Unclassified",
  nda: "NDA",
  msa: "MSA",
  employment: "Employment Agreement",
  commercial_lease: "Commercial Lease",
  generic_contract: "Generic Contract",
};

export const BLOCK_TYPE_LABELS: Record<BlockType, string> = {
  heading: "Heading",
  paragraph: "Paragraph",
  list_item: "List Item",
  table: "Table",
  header: "Header",
  footer: "Footer",
  caption: "Caption",
  other: "Other",
};

export const PROCESSING_STATUS_LABELS: Record<ProcessingStatus, string> = {
  uploaded: "Uploaded",
  queued: "Queued",
  processing: "Processing",
  completed: "Completed",
  failed: "Failed",
};

export const INDEXING_STATUS_LABELS: Record<IndexingStatus, string> = {
  not_indexed: "Not indexed",
  queued: "Queued",
  indexing: "Indexing",
  indexed: "Indexed",
  blocked_local_only: "Local-only",
  failed: "Failed",
};

export function isActiveProcessingStatus(status: ProcessingStatus): boolean {
  return status === "uploaded" || status === "queued" || status === "processing";
}

export function isActiveIndexingStatus(status: IndexingStatus | undefined): boolean {
  return status === "queued" || status === "indexing";
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatFileExtension(filename: string): string {
  const idx = filename.lastIndexOf(".");
  if (idx === -1) return "FILE";
  return filename.slice(idx + 1).toUpperCase();
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "—";
  return parsed.toLocaleString();
}

export function formatDocumentType(docType: string): string {
  return DOCUMENT_TYPE_LABELS[docType as DocumentType] ?? docType;
}

export function validateClientUploadFile(file: File): string | null {
  const lower = file.name.toLowerCase();
  const matchedExt = Object.keys(ALLOWED_EXTENSIONS).find((ext) => lower.endsWith(ext));
  if (!matchedExt) {
    return "Only PDF (.pdf) and Word (.docx) files are supported.";
  }
  if (file.size <= 0) {
    return "The selected file is empty.";
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return `File exceeds the maximum allowed size of ${formatBytes(MAX_UPLOAD_BYTES)}.`;
  }
  return null;
}

export function resolveUploadMimeType(file: File): string {
  const lower = file.name.toLowerCase();
  const matchedExt = Object.keys(ALLOWED_EXTENSIONS).find((ext) => lower.endsWith(ext));
  if (matchedExt) return ALLOWED_EXTENSIONS[matchedExt];
  return file.type || "application/octet-stream";
}
