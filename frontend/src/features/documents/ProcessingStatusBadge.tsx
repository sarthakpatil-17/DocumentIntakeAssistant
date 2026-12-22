import { AlertCircle, CheckCircle2, Clock, Loader2, Upload } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { PROCESSING_STATUS_LABELS } from "@/lib/format";
import type { ProcessingStatus } from "@/lib/types";

interface ProcessingStatusBadgeProps {
  status: ProcessingStatus;
  ocrUsed?: boolean;
  ocrEngine?: string | null;
}

export function ProcessingStatusBadge({
  status,
  ocrUsed,
  ocrEngine,
}: ProcessingStatusBadgeProps) {
  const variant =
    status === "completed"
      ? "success"
      : status === "failed"
        ? "destructive"
        : status === "processing"
          ? "info"
          : status === "queued"
            ? "warning"
            : "default";

  const Icon =
    status === "completed"
      ? CheckCircle2
      : status === "failed"
        ? AlertCircle
        : status === "processing"
          ? Loader2
          : status === "queued"
            ? Clock
            : Upload;

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Badge variant={variant} className="gap-1">
        <Icon className={`h-3 w-3 ${status === "processing" ? "animate-spin" : ""}`} />
        {PROCESSING_STATUS_LABELS[status] ?? status}
      </Badge>
      {ocrUsed && (
        <Badge variant="info" title={ocrEngine ? `OCR engine: ${ocrEngine}` : "OCR applied"}>
          OCR{ocrEngine ? ` · ${ocrEngine}` : ""}
        </Badge>
      )}
    </div>
  );
}
