import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useAuth } from "@/features/auth/AuthContext";
import { workspaceApi } from "@/lib/api";
import type { AuditLogItem } from "@/lib/types";

export function AuditLogsPage() {
  const { activeWorkspace } = useAuth();
  const [items, setItems] = useState<AuditLogItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!activeWorkspace) return;
    if (activeWorkspace.role !== "admin") {
      setError("Admin role is required to view workspace audit logs.");
      return;
    }
    let active = true;
    setLoading(true);
    setError("");
    workspaceApi
      .listAuditLogs(activeWorkspace.workspace_id)
      .then((res) => {
        if (active) setItems(res.items);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load audit logs.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [activeWorkspace]);

  return (
    <Card>
      <CardHeader>
        <CardTitle>Audit Logs</CardTitle>
        <CardDescription>
          Append-only workspace security and activity log (DB mutations blocked).
        </CardDescription>
      </CardHeader>
      <CardContent>
        {loading && <p className="text-sm text-slate-500">Loading audit events...</p>}
        {error && <p className="text-sm text-red-600">{error}</p>}
        {!loading && !error && items.length === 0 && (
          <p className="text-sm text-slate-500">No audit events recorded yet.</p>
        )}
        {!loading && !error && items.length > 0 && (
          <div className="divide-y divide-slate-100">
            {items.map((event) => (
              <div key={event.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
                <div>
                  <div className="flex items-center gap-2">
                    <Badge>{event.action}</Badge>
                    <span className="text-xs text-slate-500">{event.resource_type}</span>
                  </div>
                  <p className="mt-1 font-mono text-[11px] text-slate-400">
                    {new Date(event.created_at).toLocaleString()}
                    {event.request_id ? ` · ${event.request_id}` : ""}
                  </p>
                </div>
                <span className="font-mono text-[11px] text-slate-500">
                  {event.resource_id ?? "—"}
                </span>
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
