import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useAuth } from "@/features/auth/AuthContext";

export function DashboardPage() {
  const { activeWorkspace, workspaces } = useAuth();

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-slate-950">Workspace Overview</h1>
        <p className="mt-1 text-sm text-slate-500">
          Legal and contract document intelligence with workspace isolation, RBAC, audit logging,
          async parsing, hybrid search, and evidence-grounded AI workflows.
        </p>
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardHeader>
            <CardDescription>Active Role</CardDescription>
            <CardTitle className="capitalize">{activeWorkspace?.role ?? "—"}</CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Permissions are enforced server-side on every <code>/api/v1</code> request.
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardDescription>Data Residency Policy</CardDescription>
            <CardTitle className="text-base">
              <Badge
                variant={
                  activeWorkspace?.data_residency_policy === "local_only" ? "warning" : "success"
                }
              >
                {activeWorkspace?.data_residency_policy ?? "local_only"}
              </Badge>
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Local-only workspaces block cloud LLM and embedding inference calls in Release 1.
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardDescription>Accessible Workspaces</CardDescription>
            <CardTitle>{workspaces.length}</CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Use Documents, Search, and Q&amp;A to upload, parse, index, compare, and analyze
            workspace contracts.
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
