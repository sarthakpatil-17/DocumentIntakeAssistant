import { AlertCircle, CheckCircle2, Clock, Database, Loader2, ShieldOff } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { INDEXING_STATUS_LABELS } from "@/lib/format";
import type { IndexingStatus } from "@/lib/types";

interface IndexingStatusBadgeProps {
  status: IndexingStatus;
  chunkCount?: number;
}

export function IndexingStatusBadge({ status, chunkCount }: IndexingStatusBadgeProps) {
  const variant =
    status === "indexed"
      ? "success"
      : status === "failed"
        ? "destructive"
        : status === "indexing"
          ? "info"
          : status === "queued" || status === "blocked_local_only"
            ? "warning"
            : "default";

  const Icon =
    status === "indexed"
      ? CheckCircle2
      : status === "failed"
        ? AlertCircle
        : status === "indexing"
          ? Loader2
          : status === "queued"
            ? Clock
            : status === "blocked_local_only"
              ? ShieldOff
              : Database;

  const label = INDEXING_STATUS_LABELS[status] ?? status;

  return (
    <Badge
      variant={variant}
      className="gap-1"
      title={
        status === "blocked_local_only"
          ? "Cloud embeddings are disabled for local-only workspaces."
          : `Search index status: ${label}`
      }
    >
      <Icon className={`h-3 w-3 ${status === "indexing" ? "animate-spin" : ""}`} />
      {label}
      {status === "indexed" && typeof chunkCount === "number" ? ` · ${chunkCount}` : ""}
    </Badge>
  );
}
