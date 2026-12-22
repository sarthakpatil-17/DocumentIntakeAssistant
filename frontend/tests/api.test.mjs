import assert from "node:assert/strict";
import { after, before, beforeEach, test } from "node:test";
import { createServer } from "vite";

let viteServer;
let api;
let legacyApi;
let recordedFetches = [];
let recordedXhrs = [];
const originalFetch = globalThis.fetch;
const originalXhr = globalThis.XMLHttpRequest;
const originalDocument = globalThis.document;
const originalCreateObjectURL = URL.createObjectURL;
const originalRevokeObjectURL = URL.revokeObjectURL;

function makeJsonResponse(body = {}, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

class MockXMLHttpRequest {
  constructor() {
    this.method = null;
    this.url = null;
    this.withCredentials = false;
    this.headers = new Map();
    this.upload = { onprogress: null };
    this.status = 200;
    this.responseText = JSON.stringify({ document_id: "doc-1" });
    this.onload = null;
    this.onerror = null;
    this.onabort = null;
    recordedXhrs.push(this);
  }

  open(method, url) {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(name, value) {
    this.headers.set(name.toLowerCase(), value);
  }

  send(body) {
    this.body = body;
    queueMicrotask(() => {
      this.onload?.();
    });
  }
}

before(async () => {
  viteServer = await createServer({
    root: process.cwd(),
    logLevel: "error",
    server: { middlewareMode: true },
  });
  api = await viteServer.ssrLoadModule("/src/lib/api.ts");
  legacyApi = await viteServer.ssrLoadModule("/src/services/api.js");
});

after(async () => {
  globalThis.fetch = originalFetch;
  globalThis.XMLHttpRequest = originalXhr;
  globalThis.document = originalDocument;
  URL.createObjectURL = originalCreateObjectURL;
  URL.revokeObjectURL = originalRevokeObjectURL;
  await viteServer?.close();
});

beforeEach(() => {
  recordedFetches = [];
  recordedXhrs = [];
  api.setAccessToken(null);
  globalThis.XMLHttpRequest = MockXMLHttpRequest;
  globalThis.fetch = async (url, init = {}) => {
    recordedFetches.push({
      url: String(url),
      method: init.method || "GET",
      credentials: init.credentials,
      headers: new Headers(init.headers),
    });
    if (String(url).endsWith("/api/v1/auth/refresh")) {
      return makeJsonResponse({ access_token: "refreshed-token" });
    }
    if (String(url).endsWith("/file")) {
      return new Response("hello", { status: 200 });
    }
    return makeJsonResponse({ items: [] });
  };
  globalThis.document = {
    body: { appendChild() {} },
    createElement() {
      return { href: "", download: "", click() {}, remove() {} };
    },
  };
  URL.createObjectURL = () => "blob:mock";
  URL.revokeObjectURL = () => {};
});

test("auth endpoints send ngrok header, preserve Content-Type and credentials, and keep refresh without Authorization", async () => {
  await api.authApi.login({ email: "a@example.com", password: "secret" });
  await api.authApi.register({
    email: "a@example.com",
    password: "secret",
    full_name: "Ada",
  });
  await api.authApi.refresh();
  api.setAccessToken("access-123");
  await api.authApi.me();
  await api.authApi.logout();

  assert.equal(recordedFetches.length, 5);
  const [login, register, refresh, me, logout] = recordedFetches;

  for (const req of recordedFetches) {
    assert.equal(req.headers.get("ngrok-skip-browser-warning"), "true");
    assert.equal(req.credentials, "include");
  }
  assert.equal(login.headers.get("content-type"), "application/json");
  assert.equal(register.headers.get("content-type"), "application/json");
  assert.equal(refresh.headers.get("content-type"), "application/json");
  assert.equal(refresh.headers.get("authorization"), null);
  assert.equal(me.headers.get("authorization"), "Bearer access-123");
  assert.equal(logout.headers.get("authorization"), "Bearer access-123");
  assert.equal(logout.headers.get("content-type"), "application/json");
});

test("workspace, document list, search, Q&A, contract analysis, and download requests include ngrok and auth headers", async () => {
  api.setAccessToken("jwt-token");
  const ws = "ws-1";

  await api.workspaceApi.listMembers(ws);
  await api.documentsApi.list(ws);
  await api.searchApi.search(ws, { query: "indemnity" });
  await api.qaApi.ask(ws, { question: "What is the term?" });
  await api.documentsApi.analyzeContract(ws, "doc-1", "ver-1");
  await api.documentsApi.downloadFile(ws, "doc-1", "ver-1", "sample.pdf");

  assert.equal(recordedFetches.length, 6);
  for (const req of recordedFetches) {
    assert.equal(req.headers.get("ngrok-skip-browser-warning"), "true");
    assert.equal(req.headers.get("authorization"), "Bearer jwt-token");
    assert.equal(req.credentials, "include");
  }
  assert.equal(recordedFetches[2].headers.get("content-type"), "application/json");
  assert.equal(recordedFetches[3].headers.get("content-type"), "application/json");
});

test("XHR document upload sends ngrok header, Authorization, and withCredentials", async () => {
  api.setAccessToken("upload-token");
  const file = new File(["pdf bytes"], "contract.pdf", { type: "application/pdf" });

  await api.documentsApi.uploadWithProgress("ws-1", { file });

  assert.equal(recordedXhrs.length, 1);
  const xhr = recordedXhrs[0];
  assert.equal(xhr.withCredentials, true);
  assert.equal(xhr.headers.get("ngrok-skip-browser-warning"), "true");
  assert.equal(xhr.headers.get("authorization"), "Bearer upload-token");
});

test("legacy chat API client sends ngrok header and Content-Type", async () => {
  await legacyApi.sendMessage("hello", "sess-1");

  assert.equal(recordedFetches.length, 1);
  const req = recordedFetches[0];
  assert.ok(req.url.endsWith("/api/legacy/chat"));
  assert.equal(req.headers.get("ngrok-skip-browser-warning"), "true");
  assert.equal(req.headers.get("content-type"), "application/json");
});

test("401 retry refreshes token and keeps ngrok header with updated Authorization", async () => {
  api.setAccessToken("expired-token");
  let docCalls = 0;
  globalThis.fetch = async (url, init = {}) => {
    const req = {
      url: String(url),
      method: init.method || "GET",
      credentials: init.credentials,
      headers: new Headers(init.headers),
    };
    recordedFetches.push(req);
    if (req.url.endsWith("/api/v1/auth/refresh")) {
      return makeJsonResponse({ access_token: "fresh-token" });
    }
    docCalls += 1;
    if (docCalls === 1) {
      return makeJsonResponse({ detail: "Expired" }, 401);
    }
    return makeJsonResponse({ items: [] }, 200);
  };

  await api.documentsApi.list("ws-1");

  assert.equal(recordedFetches.length, 3);
  assert.equal(recordedFetches[0].headers.get("authorization"), "Bearer expired-token");
  assert.equal(recordedFetches[0].headers.get("ngrok-skip-browser-warning"), "true");
  assert.equal(recordedFetches[1].url.endsWith("/api/v1/auth/refresh"), true);
  assert.equal(recordedFetches[1].headers.get("ngrok-skip-browser-warning"), "true");
  assert.equal(recordedFetches[1].headers.get("authorization"), null);
  assert.equal(recordedFetches[2].headers.get("authorization"), "Bearer fresh-token");
  assert.equal(recordedFetches[2].headers.get("ngrok-skip-browser-warning"), "true");
});

test("network errors in apiFetch surface a clear ApiError instead of raw Failed to fetch", async () => {
  api.setAccessToken("jwt-token");
  globalThis.fetch = async () => {
    throw new TypeError("Failed to fetch");
  };

  await assert.rejects(
    () => api.documentsApi.list("ws-1"),
    (err) => {
      assert.equal(err.name, "ApiError");
      assert.equal(err.status, 0);
      assert.equal(err.code, "NETWORK_ERROR");
      assert.match(err.message, /Unable to reach the backend server/i);
      return true;
    }
  );
});
