import { useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import {
  FileText,
  History,
  LayoutDashboard,
  LogOut,
  Menu,
  MessageSquare,
  MessageSquareText,
  Search,
  ShieldCheck,
  Users,
  X,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/features/auth/AuthContext";
import { cn } from "@/lib/utils";

const navItems = [
  { to: "/", label: "Overview", icon: LayoutDashboard, end: true },
  { to: "/documents", label: "Documents", icon: FileText },
  { to: "/search", label: "Search", icon: Search },
  { to: "/qa", label: "Q&A", icon: MessageSquareText },
  { to: "/members", label: "Members", icon: Users },
  { to: "/audit-logs", label: "Audit Logs", icon: History, adminOnly: true },
  { to: "/legacy", label: "Legacy Intake", icon: MessageSquare },
];

export function AppLayout() {
  const { user, workspaces, activeWorkspace, selectWorkspace, logout } = useAuth();
  const navigate = useNavigate();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const handleLogout = async () => {
    setMobileMenuOpen(false);
    await logout();
    navigate("/login", { replace: true });
  };

  const visibleNavItems = navItems.filter(
    (item) => !item.adminOnly || activeWorkspace?.role === "admin"
  );

  return (
    <div className="flex min-h-screen bg-[#f7f8fc] text-slate-900">
      <aside className="hidden w-64 shrink-0 flex-col border-r border-slate-200 bg-white lg:flex">
        <div className="flex h-16 items-center gap-3 border-b border-slate-100 px-5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-900 text-white">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <p className="text-sm font-bold tracking-tight">DocuMind AI</p>
            <p className="text-[11px] text-slate-400">Legal Intelligence</p>
          </div>
        </div>

        <div className="border-b border-slate-100 p-4">
          <label
            htmlFor="workspace-select"
            className="mb-1.5 block text-[10px] font-bold uppercase tracking-wider text-slate-400"
          >
            Active Workspace
          </label>
          <select
            id="workspace-select"
            value={activeWorkspace?.workspace_id ?? ""}
            onChange={(e) => selectWorkspace(e.target.value)}
            className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs font-medium text-slate-800 outline-none focus:border-slate-400"
          >
            {workspaces.map((ws) => (
              <option key={ws.workspace_id} value={ws.workspace_id}>
                {ws.workspace_name}
              </option>
            ))}
          </select>
          {activeWorkspace && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              <Badge variant="info">{activeWorkspace.role}</Badge>
              <Badge
                variant={
                  activeWorkspace.data_residency_policy === "local_only" ? "warning" : "success"
                }
              >
                {activeWorkspace.data_residency_policy === "local_only" ? "Local Only" : "Cloud OK"}
              </Badge>
            </div>
          )}
        </div>

        <nav className="flex-1 space-y-1 p-3">
          {visibleNavItems.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) =>
                  cn(
                    "flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                    isActive
                      ? "bg-slate-900 text-white"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  )
                }
              >
                <Icon className="h-4 w-4" />
                {item.label}
              </NavLink>
            );
          })}
        </nav>

        <div className="border-t border-slate-100 p-4">
          <p className="truncate text-xs font-semibold text-slate-800">{user?.full_name}</p>
          <p className="truncate text-[11px] text-slate-400">{user?.email}</p>
          <Button
            variant="outline"
            size="sm"
            className="mt-3 w-full"
            onClick={handleLogout}
          >
            <LogOut className="h-3.5 w-3.5" />
            Sign Out
          </Button>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-16 items-center justify-between border-b border-slate-200 bg-white px-5 lg:px-8">
          <div className="flex items-center gap-3">
            <Button
              variant="ghost"
              size="sm"
              className="lg:hidden"
              aria-label="Toggle navigation menu"
              aria-expanded={mobileMenuOpen}
              onClick={() => setMobileMenuOpen((prev) => !prev)}
            >
              {mobileMenuOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </Button>
            <span className="text-sm font-semibold text-slate-900">
              {activeWorkspace?.workspace_name ?? "Workspace"}
            </span>
          </div>
          <p className="hidden text-xs text-slate-500 sm:block">
            AI-assisted legal review platform — not legal advice.
          </p>
        </header>

        {mobileMenuOpen && (
          <div className="border-b border-slate-200 bg-white p-4 shadow-sm lg:hidden">
            <div className="mb-3">
              <label
                htmlFor="mobile-workspace-select"
                className="mb-1 block text-[10px] font-bold uppercase tracking-wider text-slate-400"
              >
                Active Workspace
              </label>
              <select
                id="mobile-workspace-select"
                value={activeWorkspace?.workspace_id ?? ""}
                onChange={(e) => {
                  selectWorkspace(e.target.value);
                  setMobileMenuOpen(false);
                }}
                className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs font-medium text-slate-800 outline-none focus:border-slate-400"
              >
                {workspaces.map((ws) => (
                  <option key={ws.workspace_id} value={ws.workspace_id}>
                    {ws.workspace_name}
                  </option>
                ))}
              </select>
            </div>
            <nav className="space-y-1">
              {visibleNavItems.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.end}
                    onClick={() => setMobileMenuOpen(false)}
                    className={({ isActive }) =>
                      cn(
                        "flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                        isActive
                          ? "bg-slate-900 text-white"
                          : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                      )
                    }
                  >
                    <Icon className="h-4 w-4" />
                    {item.label}
                  </NavLink>
                );
              })}
            </nav>
            <div className="mt-3 border-t border-slate-100 pt-3">
              <p className="truncate text-xs font-semibold text-slate-800">{user?.full_name}</p>
              <p className="truncate text-[11px] text-slate-400">{user?.email}</p>
              <Button variant="outline" size="sm" className="mt-2 w-full" onClick={handleLogout}>
                <LogOut className="h-3.5 w-3.5" />
                Sign Out
              </Button>
            </div>
          </div>
        )}

        <main className="flex-1 p-5 lg:p-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
