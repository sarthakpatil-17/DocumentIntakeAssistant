import React, { createContext, useCallback, useContext, useEffect, useState } from "react";

import { authApi, setAccessToken, setAuthExpiredHandler } from "@/lib/api";
import type { UserProfile, WorkspaceSummary } from "@/lib/types";

const SELECTED_WS_KEY = "documind_selected_workspace_id";

interface AuthContextValue {
  user: UserProfile | null;
  workspaces: WorkspaceSummary[];
  activeWorkspace: WorkspaceSummary | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (payload: {
    email: string;
    password: string;
    full_name: string;
    workspace_name?: string;
  }) => Promise<void>;
  logout: () => Promise<void>;
  selectWorkspace: (workspaceId: string) => void;
  refreshProfile: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [selectedWorkspaceId, setSelectedWorkspaceId] = useState<string | null>(() => {
    try {
      return localStorage.getItem(SELECTED_WS_KEY);
    } catch {
      return null;
    }
  });
  const [loading, setLoading] = useState(true);

  const applySession = useCallback(
    (nextUser: UserProfile, nextWorkspaces: WorkspaceSummary[]) => {
      setUser(nextUser);
      setWorkspaces(nextWorkspaces);
      setSelectedWorkspaceId((prev) => {
        const stillMember = prev && nextWorkspaces.some((w) => w.workspace_id === prev);
        const chosen = stillMember ? prev : (nextWorkspaces[0]?.workspace_id ?? null);
        try {
          if (chosen) localStorage.setItem(SELECTED_WS_KEY, chosen);
          else localStorage.removeItem(SELECTED_WS_KEY);
        } catch {
          // Ignore storage errors in private mode
        }
        return chosen;
      });
    },
    []
  );

  const refreshProfile = useCallback(async () => {
    const me = await authApi.me();
    applySession(me.user, me.workspaces);
  }, [applySession]);

  useEffect(() => {
    setAuthExpiredHandler(() => {
      setAccessToken(null);
      setUser(null);
      setWorkspaces([]);
      setSelectedWorkspaceId(null);
      try {
        localStorage.removeItem(SELECTED_WS_KEY);
      } catch {
        // Ignore
      }
    });
    return () => {
      setAuthExpiredHandler(null);
    };
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const refreshed = await authApi.refresh();
        if (!active) return;
        setAccessToken(refreshed.access_token);
        applySession(refreshed.user, refreshed.workspaces);
      } catch {
        if (!active) return;
        setAccessToken(null);
        setUser(null);
        setWorkspaces([]);
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [applySession]);

  const login = useCallback(
    async (email: string, password: string) => {
      const res = await authApi.login({ email, password });
      setAccessToken(res.access_token);
      applySession(res.user, res.workspaces);
    },
    [applySession]
  );

  const register = useCallback(
    async (payload: {
      email: string;
      password: string;
      full_name: string;
      workspace_name?: string;
    }) => {
      const res = await authApi.register(payload);
      setAccessToken(res.access_token);
      applySession(res.user, res.workspaces);
    },
    [applySession]
  );

  const logout = useCallback(async () => {
    try {
      await authApi.logout();
    } catch {
      // Clear local session regardless of network state
    } finally {
      setAccessToken(null);
      setUser(null);
      setWorkspaces([]);
      setSelectedWorkspaceId(null);
      try {
        localStorage.removeItem(SELECTED_WS_KEY);
      } catch {
        // Ignore
      }
    }
  }, []);

  const selectWorkspace = useCallback(
    (workspaceId: string) => {
      if (!workspaces.some((w) => w.workspace_id === workspaceId)) {
        return;
      }
      setSelectedWorkspaceId(workspaceId);
      try {
        localStorage.setItem(SELECTED_WS_KEY, workspaceId);
      } catch {
        // Ignore
      }
    },
    [workspaces]
  );

  const activeWorkspace =
    workspaces.find((w) => w.workspace_id === selectedWorkspaceId) ?? workspaces[0] ?? null;

  return (
    <AuthContext.Provider
      value={{
        user,
        workspaces,
        activeWorkspace,
        loading,
        login,
        register,
        logout,
        selectWorkspace,
        refreshProfile,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
