import { useRef, useState, type ChangeEvent, type DragEvent, type FormEvent } from "react";
import { AlertCircle, FileUp, Loader2, UploadCloud, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { documentsApi, ApiError } from "@/lib/api";
import {
  DOCUMENT_TYPE_LABELS,
  MAX_UPLOAD_BYTES,
  formatBytes,
  formatFileExtension,
  validateClientUploadFile,
} from "@/lib/format";
import type { DocumentType, DocumentUploadResponse } from "@/lib/types";

interface DocumentUploadCardProps {
  workspaceId: string;
  onUploaded: (response: DocumentUploadResponse) => void;
}

const CONTRACT_TYPE_OPTIONS: DocumentType[] = [
  "unknown",
  "nda",
  "msa",
  "employment",
  "commercial_lease",
  "generic_contract",
];

export function DocumentUploadCard({ workspaceId, onUploaded }: DocumentUploadCardProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [documentType, setDocumentType] = useState<DocumentType>("unknown");
  const [dragActive, setDragActive] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState("");
  const [successMessage, setSuccessMessage] = useState("");

  const selectFile = (candidate: File | null) => {
    setError("");
    setSuccessMessage("");
    setProgress(0);
    if (!candidate) {
      setFile(null);
      return;
    }
    const validationError = validateClientUploadFile(candidate);
    if (validationError) {
      setFile(null);
      setError(validationError);
      return;
    }
    setFile(candidate);
    if (!title.trim()) {
      const stem = candidate.name.replace(/\.[^.]+$/, "");
      setTitle(stem.slice(0, 120));
    }
  };

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    selectFile(event.target.files?.[0] ?? null);
    event.target.value = "";
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragActive(false);
    if (uploading) return;
    selectFile(event.dataTransfer.files?.[0] ?? null);
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!file || uploading) return;

    const validationError = validateClientUploadFile(file);
    if (validationError) {
      setError(validationError);
      return;
    }

    setError("");
    setSuccessMessage("");
    setUploading(true);
    setProgress(0);

    try {
      const res = await documentsApi.uploadWithProgress(
        workspaceId,
        { file, title: title.trim() || undefined, documentType },
        (pct) => setProgress(pct)
      );
      setSuccessMessage(`"${res.document.title}" uploaded and queued for parsing.`);
      setFile(null);
      setTitle("");
      setDocumentType("unknown");
      setProgress(0);
      onUploaded(res);
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.code ? `${err.message} (${err.code})` : err.message);
      } else {
        setError("Failed to upload document. Please try again.");
      }
    } finally {
      setUploading(false);
    }
  };

  return (
    <Card>
      <CardHeader className="pb-4">
        <CardTitle className="flex items-center gap-2 text-base">
          <UploadCloud className="h-4 w-4 text-slate-700" />
          Upload Document
        </CardTitle>
        <CardDescription>
          Upload PDF or DOCX contracts (max {formatBytes(MAX_UPLOAD_BYTES)}). Files are validated
          server-side, stored privately, and parsed asynchronously with OCR fallback for scans.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div
            onDragOver={(e) => {
              e.preventDefault();
              if (!uploading) setDragActive(true);
            }}
            onDragLeave={() => setDragActive(false)}
            onDrop={handleDrop}
            onClick={() => !uploading && inputRef.current?.click()}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if ((e.key === "Enter" || e.key === " ") && !uploading) {
                e.preventDefault();
                inputRef.current?.click();
              }
            }}
            className={`flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-4 py-6 text-center transition ${
              dragActive
                ? "border-slate-900 bg-slate-100"
                : "border-slate-200 bg-slate-50/70 hover:border-slate-300 hover:bg-slate-50"
            } ${uploading ? "cursor-not-allowed opacity-70" : ""}`}
          >
            <input
              ref={inputRef}
              type="file"
              accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
              onChange={handleFileChange}
              disabled={uploading}
              className="hidden"
            />
            {file ? (
              <div className="flex w-full max-w-md items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white px-3 py-2 text-left">
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium text-slate-900">{file.name}</p>
                  <p className="text-xs text-slate-500">
                    {formatFileExtension(file.name)} · {formatBytes(file.size)}
                  </p>
                </div>
                {!uploading && (
                  <button
                    type="button"
                    aria-label="Remove selected file"
                    onClick={(e) => {
                      e.stopPropagation();
                      selectFile(null);
                    }}
                    className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                  >
                    <X className="h-4 w-4" />
                  </button>
                )}
              </div>
            ) : (
              <>
                <FileUp className="mb-2 h-7 w-7 text-slate-400" />
                <p className="text-sm font-medium text-slate-700">
                  Drag and drop a PDF or DOCX here, or click to browse
                </p>
                <p className="mt-1 text-xs text-slate-400">
                  Encrypted PDFs, macro-enabled .docm files, and files over 25 MB are rejected
                </p>
              </>
            )}
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="upload-title">Document Title</Label>
              <Input
                id="upload-title"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g., Mutual NDA — Acme Corp"
                disabled={uploading}
                maxLength={255}
              />
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="upload-doc-type">Document Type</Label>
              <select
                id="upload-doc-type"
                value={documentType}
                onChange={(e) => setDocumentType(e.target.value as DocumentType)}
                disabled={uploading}
                className="flex h-10 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 shadow-xs outline-none focus:border-slate-400 focus:ring-2 focus:ring-slate-200 disabled:opacity-50"
              >
                {CONTRACT_TYPE_OPTIONS.map((opt) => (
                  <option key={opt} value={opt}>
                    {DOCUMENT_TYPE_LABELS[opt]}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {uploading && (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs text-slate-600">
                <span className="flex items-center gap-1.5 font-medium">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Uploading...
                </span>
                <span className="font-mono">{progress}%</span>
              </div>
              <div className="h-2 overflow-hidden rounded-full bg-slate-100">
                <div
                  className="h-full rounded-full bg-slate-900 transition-all duration-200"
                  style={{ width: `${progress}%` }}
                />
              </div>
            </div>
          )}

          {error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-700"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {successMessage && (
            <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2.5 text-xs font-medium text-emerald-700">
              {successMessage}
            </div>
          )}

          <div className="flex justify-end">
            <Button type="submit" disabled={!file || uploading}>
              {uploading ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  Uploading...
                </>
              ) : (
                <>
                  <UploadCloud className="h-4 w-4" />
                  Upload &amp; Queue Parse
                </>
              )}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
