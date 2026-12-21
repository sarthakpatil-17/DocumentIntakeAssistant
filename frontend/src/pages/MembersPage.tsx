import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useAuth } from "@/features/auth/AuthContext";
import { workspaceApi } from "@/lib/api";
import type { WorkspaceMember } from "@/lib/types";

export function MembersPage() {
  const { activeWorkspace } = useAuth();
  const [members, setMembers] = useState<WorkspaceMember[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!activeWorkspace) return;
    let active = true;
    setLoading(true);
    setError("");
    workspaceApi
      .listMembers(activeWorkspace.workspace_id)
      .then((res) => {
        if (active) setMembers(res);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load members.");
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
        <CardTitle>Workspace Members</CardTitle>
        <CardDescription>
          Roles: Admin, Reviewer, Analyst, and Viewer (enforced by backend RBAC).
        </CardDescription>
      </CardHeader>
      <CardContent>
        {loading && <p className="text-sm text-slate-500">Loading members...</p>}
        {error && <p className="text-sm text-red-600">{error}</p>}
        {!loading && !error && (
          <div className="divide-y divide-slate-100">
            {members.map((member) => (
              <div key={member.id} className="flex items-center justify-between py-3">
                <div>
                  <p className="text-sm font-semibold text-slate-900">{member.full_name}</p>
                  <p className="text-xs text-slate-500">{member.email}</p>
                </div>
                <Badge variant="info">{member.role}</Badge>
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
