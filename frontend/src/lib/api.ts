import type {
  AuditLogListResponse,
  AuthTokenResponse,
  BlockType,
  ContractAnalysisResponse,
  DocumentChunkListResponse,
  DocumentComparisonRequest,
  DocumentComparisonResponse,
  DocumentExtractionResponse,
  DocumentIndexResponse,
  DocumentListResponse,
  DocumentParsedContentResponse,
  DocumentRetryResponse,
  DocumentType,
  DocumentUploadResponse,
  DocumentVersionStatusResponse,
  MeResponse,
  ProcessingStatus,
  QARequest,
  QAResponse,
  SearchRequest,
  SearchResponse,
  WorkspaceMember,
} from "@/lib/types";
import { resolveUploadMimeType } from "@/lib/format";

const NGROK_SKIP_WARNING_HEADER = "ngrok-skip-browser-warning";

function buildApiHeaders(
  init?: HeadersInit,
  options: { contentType?: string; includeAuth?: boolean } = {}
): Headers {
  const headers = new Headers(init);
  if (!headers.has(NGROK_SKIP_WARNING_HEADER)) {
    headers.set(NGROK_SKIP_WARNING_HEADER, "true");
  }
  if (options.contentType && !headers.has("Content-Type")) {
    headers.set("Content-Type", options.contentType);
  }
  if (options.includeAuth && inMemoryAccessToken && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${inMemoryAccessToken}`);
  }
  return headers;
}

const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ||
  (import.meta.env.DEV ? "http://127.0.0.1:8000" : "")
).replace(/\/+$/, "");

let inMemoryAccessToken: string | null = null;
let refreshInFlight: Promise<AuthTokenResponse | null> | null = null;
let authExpiredHandler: (() => void) | null = null;

export function setAccessToken(token: string | null): void {
  inMemoryAccessToken = token;
}

export function getAccessToken(): string | null {
  return inMemoryAccessToken;
}

export function setAuthExpiredHandler(handler: (() => void) | null): void {
  authExpiredHandler = handler;
}

export class ApiError extends Error {
  status: number;
  code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

function parseErrorPayload(data: unknown, status: number): ApiError {
  if (data && typeof data === "object" && "detail" in data) {
    const detail = (data as { detail: unknown }).detail;
    if (typeof detail === "string") {
      return new ApiError(detail, status);
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0];
      if (first && typeof first === "object" && "msg" in first) {
        const msg = String((first as { msg: unknown }).msg);
        return new ApiError(msg, status, "VALIDATION_ERROR");
      }
    }
    if (detail && typeof detail === "object") {
      const obj = detail as { code?: unknown; message?: unknown };
      const message =
        typeof obj.message === "string"
          ? obj.message
          : `Request failed (${status}).`;
      const code = typeof obj.code === "string" ? obj.code : null;
      return new ApiError(message, status, code);
    }
  }
  return new ApiError(`Request failed (${status}).`, status);
}

async function executeSharedRefresh(): Promise<AuthTokenResponse | null> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const res = await fetch(`${API_BASE_URL}/api/v1/auth/refresh`, {
          method: "POST",
          credentials: "include",
          headers: buildApiHeaders(undefined, { contentType: "application/json" }),
          body: JSON.stringify({}),
        });
        if (!res.ok) {
          inMemoryAccessToken = null;
          return null;
        }
        const data = (await res.json()) as AuthTokenResponse;
        inMemoryAccessToken = data.access_token;
        return data;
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

async function tryRefreshAccessToken(): Promise<string | null> {
  const session = await executeSharedRefresh();
  if (!session) {
    authExpiredHandler?.();
    return null;
  }
  return session.access_token;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  retryOnUnauthorized = true
): Promise<T> {
  const headers = buildApiHeaders(options.headers, {
    contentType:
      options.body && !(options.body instanceof FormData)
        ? "application/json"
        : undefined,
    includeAuth: true,
  });

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      headers,
      credentials: "include",
    });
  } catch {
    throw new ApiError(
      "Unable to reach the backend server. Please verify the API is online and accessible.",
      0,
      "NETWORK_ERROR"
    );
  }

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
    throw parseErrorPayload(data, response.status);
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
  async refresh(): Promise<AuthTokenResponse> {
    // Deduplicate concurrent refresh calls (e.g., React StrictMode double-mount)
    // so rotation never triggers backend reuse detection accidentally.
    const data = await executeSharedRefresh();
    if (!data) {
      throw new ApiError("Session expired.", 401);
    }
    return data;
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

export interface DocumentListQuery {
  processing_status?: ProcessingStatus;
  document_type?: DocumentType;
  limit?: number;
  offset?: number;
}

export interface ParsedContentQuery {
  page?: number;
  block_type?: BlockType;
  limit?: number;
  offset?: number;
}

function sendXhrUpload(
  url: string,
  formData: FormData,
  onProgress?: (percent: number) => void
): Promise<{ status: number; body: unknown }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.withCredentials = true;
    xhr.setRequestHeader(NGROK_SKIP_WARNING_HEADER, "true");
    if (inMemoryAccessToken) {
      xhr.setRequestHeader("Authorization", `Bearer ${inMemoryAccessToken}`);
    }

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) {
        const pct = Math.min(100, Math.round((event.loaded / event.total) * 100));
        onProgress(pct);
      }
    };

    xhr.onerror = () => reject(new ApiError("Network error while uploading document.", 0));
    xhr.onabort = () => reject(new ApiError("Upload was cancelled.", 0));
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        // Non-JSON response
      }
      resolve({ status: xhr.status, body });
    };

    xhr.send(formData);
  });
}

export const documentsApi = {
  list(workspaceId: string, query: DocumentListQuery = {}) {
    const params = new URLSearchParams();
    if (query.processing_status) params.set("processing_status", query.processing_status);
    if (query.document_type) params.set("document_type", query.document_type);
    if (query.limit !== undefined) params.set("limit", String(query.limit));
    if (query.offset !== undefined) params.set("offset", String(query.offset));
    const qs = params.toString();
    return apiFetch<DocumentListResponse>(
      `/api/v1/workspaces/${workspaceId}/documents${qs ? `?${qs}` : ""}`
    );
  },

  async uploadWithProgress(
    workspaceId: string,
    payload: { file: File; title?: string; documentType?: DocumentType },
    onProgress?: (percent: number) => void
  ): Promise<DocumentUploadResponse> {
    const buildForm = () => {
      const fd = new FormData();
      // Ensure MIME type aligns with backend extension allowlist even if OS omits file.type.
      const normalizedFile =
        payload.file.type === resolveUploadMimeType(payload.file)
          ? payload.file
          : new File([payload.file], payload.file.name, {
              type: resolveUploadMimeType(payload.file),
            });
      fd.append("file", normalizedFile);
      if (payload.title?.trim()) fd.append("title", payload.title.trim());
      fd.append("document_type", payload.documentType || "unknown");
      return fd;
    };

    const url = `${API_BASE_URL}/api/v1/workspaces/${workspaceId}/documents/upload`;
    let res = await sendXhrUpload(url, buildForm(), onProgress);

    if (res.status === 401) {
      const renewed = await tryRefreshAccessToken();
      if (renewed) {
        onProgress?.(0);
        res = await sendXhrUpload(url, buildForm(), onProgress);
      }
    }

    if (res.status < 200 || res.status >= 300) {
      throw parseErrorPayload(res.body, res.status);
    }
    return res.body as DocumentUploadResponse;
  },

  getStatus(workspaceId: string, documentId: string, versionId: string) {
    return apiFetch<DocumentVersionStatusResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/versions/${versionId}/status`
    );
  },

  getParsed(
    workspaceId: string,
    documentId: string,
    versionId: string,
    query: ParsedContentQuery = {}
  ) {
    const params = new URLSearchParams();
    if (query.page !== undefined) params.set("page", String(query.page));
    if (query.block_type) params.set("block_type", query.block_type);
    if (query.limit !== undefined) params.set("limit", String(query.limit));
    if (query.offset !== undefined) params.set("offset", String(query.offset));
    const qs = params.toString();
    return apiFetch<DocumentParsedContentResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/versions/${versionId}/parsed${qs ? `?${qs}` : ""}`
    );
  },

  retry(workspaceId: string, documentId: string, versionId: string) {
    return apiFetch<DocumentRetryResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/versions/${versionId}/retry`,
      { method: "POST" }
    );
  },

  index(workspaceId: string, documentId: string, versionId: string) {
    return apiFetch<DocumentIndexResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/versions/${versionId}/index`,
      { method: "POST" }
    );
  },

  listChunks(
    workspaceId: string,
    documentId: string,
    versionId: string,
    query: { page?: number; limit?: number; offset?: number } = {}
  ) {
    const params = new URLSearchParams();
    if (query.page !== undefined) params.set("page", String(query.page));
    if (query.limit !== undefined) params.set("limit", String(query.limit));
    if (query.offset !== undefined) params.set("offset", String(query.offset));
    const qs = params.toString();
    return apiFetch<DocumentChunkListResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/versions/${versionId}/chunks${qs ? `?${qs}` : ""}`
    );
  },

  extract(workspaceId: string, documentId: string, versionId: string) {
    return apiFetch<DocumentExtractionResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/versions/${versionId}/extract`,
      { method: "POST" }
    );
  },

  analyzeContract(workspaceId: string, documentId: string, versionId: string) {
    return apiFetch<ContractAnalysisResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/versions/${versionId}/contract-analysis`,
      { method: "POST" }
    );
  },

  compare(workspaceId: string, payload: DocumentComparisonRequest) {
    return apiFetch<DocumentComparisonResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/compare`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  async downloadFile(
    workspaceId: string,
    documentId: string,
    versionId: string,
    fallbackFilename: string
  ): Promise<void> {
    const path = `/api/v1/workspaces/${workspaceId}/documents/${documentId}/versions/${versionId}/file`;
    const runFetch = async (): Promise<Response> => {
      try {
        return await fetch(`${API_BASE_URL}${path}`, {
          method: "GET",
          credentials: "include",
          headers: buildApiHeaders(undefined, { includeAuth: true }),
        });
      } catch {
        throw new ApiError(
          "Unable to reach the backend server. Please verify the API is online and accessible.",
          0,
          "NETWORK_ERROR"
        );
      }
    };

    let response = await runFetch();
    if (response.status === 401) {
      const renewed = await tryRefreshAccessToken();
      if (renewed) {
        response = await runFetch();
      }
    }
    if (!response.ok) {
      let data: unknown = null;
      try {
        data = await response.json();
      } catch {
        // ignore
      }
      throw parseErrorPayload(data, response.status);
    }

    const blob = await response.blob();
    const blobUrl = URL.createObjectURL(blob);
    try {
      const anchor = document.createElement("a");
      anchor.href = blobUrl;
      anchor.download = fallbackFilename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
    } finally {
      URL.revokeObjectURL(blobUrl);
    }
  },
};

export const searchApi = {
  search(workspaceId: string, payload: SearchRequest) {
    return apiFetch<SearchResponse>(`/api/v1/workspaces/${workspaceId}/search`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};

export const qaApi = {
  ask(workspaceId: string, payload: QARequest) {
    return apiFetch<QAResponse>(`/api/v1/workspaces/${workspaceId}/qa`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};

export const workspaceApi = {
  listDocuments(workspaceId: string) {
    return documentsApi.list(workspaceId);
  },
  listMembers(workspaceId: string) {
    return apiFetch<WorkspaceMember[]>(`/api/v1/workspaces/${workspaceId}/members`);
  },
  listAuditLogs(workspaceId: string) {
    return apiFetch<AuditLogListResponse>(`/api/v1/workspaces/${workspaceId}/audit-logs`);
  },
};
