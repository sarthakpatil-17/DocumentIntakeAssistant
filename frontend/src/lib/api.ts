import type {
  AuditLogListResponse,
  AuthTokenResponse,
  DocumentListResponse,
  MeResponse,
  WorkspaceMember,
} from "@/lib/types";

const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

let inMemoryAccessToken: string | null = null;
let refreshInFlight: Promise<string | null> | null = null;

export function setAccessToken(token: string | null): void {
  inMemoryAccessToken = token;
}

export function getAccessToken(): string | null {
  return inMemoryAccessToken;
}

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function tryRefreshAccessToken(): Promise<string | null> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const res = await fetch(`${API_BASE_URL}/api/v1/auth/refresh`, {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        if (!res.ok) {
          inMemoryAccessToken = null;
          return null;
        }
        const data = (await res.json()) as AuthTokenResponse;
        inMemoryAccessToken = data.access_token;
        return data.access_token;
      } catch {
        inMemoryAccessToken = null;
        return null;
      } finally {
        refreshInFlight = null;
      }
    })();
  }
  return refreshInFlight;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  retryOnUnauthorized = true
): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (inMemoryAccessToken && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${inMemoryAccessToken}`);
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
    credentials: "include",
  });

  if (response.status === 401 && retryOnUnauthorized && !path.startsWith("/api/v1/auth/")) {
    const newToken = await tryRefreshAccessToken();
    if (newToken) {
      headers.set("Authorization", `Bearer ${newToken}`);
      return apiFetch<T>(path, { ...options, headers }, false);
    }
  }

  if (response.status === 204) {
    return undefined as T;
  }

  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    // Non-JSON body
  }

  if (!response.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? String((data as { detail: unknown }).detail)
        : `Request failed (${response.status}).`;
    throw new ApiError(detail, response.status);
  }

  return data as T;
}

export const authApi = {
  register(payload: {
    email: string;
    password: string;
    full_name: string;
    workspace_name?: string;
  }) {
    return apiFetch<AuthTokenResponse>("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  login(payload: { email: string; password: string }) {
    return apiFetch<AuthTokenResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  refresh() {
    return apiFetch<AuthTokenResponse>(
      "/api/v1/auth/refresh",
      { method: "POST", body: JSON.stringify({}) },
      false
    );
  },
  logout() {
    return apiFetch<void>("/api/v1/auth/logout", {
      method: "POST",
      body: JSON.stringify({}),
    });
  },
  me() {
    return apiFetch<MeResponse>("/api/v1/auth/me");
  },
};

export const workspaceApi = {
  listDocuments(workspaceId: string) {
    return apiFetch<DocumentListResponse>(`/api/v1/workspaces/${workspaceId}/documents`);
  },
  listMembers(workspaceId: string) {
    return apiFetch<WorkspaceMember[]>(`/api/v1/workspaces/${workspaceId}/members`);
  },
  listAuditLogs(workspaceId: string) {
    return apiFetch<AuditLogListResponse>(`/api/v1/workspaces/${workspaceId}/audit-logs`);
  },
};
