// Daemon HTTP API client (loopback-only, token header, timeout & error mapping)

export const DEFAULT_BASE_URL = "http://127.0.0.1:8899";
const DEFAULT_TIMEOUT_MS = 2500;
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);

export class ApiError extends Error {
  constructor(status, code, message, data = null) {
    super(message || code || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.code = code || "HTTP_ERROR";
    this.data = data;
  }
}

export function validateLoopbackBaseUrl(rawUrl) {
  const raw = String(rawUrl || "").trim().replace(/\/+$/, "");
  if (!raw) return { ok: false, error: "Địa chỉ daemon không được để trống" };
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    return { ok: false, error: "Địa chỉ daemon không hợp lệ" };
  }
  if (!["http:", "https:"].includes(parsed.protocol)) {
    return { ok: false, error: "Chỉ hỗ trợ http:// hoặc https://" };
  }
  if (!LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase())) {
    return { ok: false, error: "Chỉ cho phép địa chỉ loopback (127.0.0.1, localhost, ::1)" };
  }
  if (parsed.pathname && parsed.pathname !== "/") {
    return { ok: false, error: "Không nhập path phụ trong địa chỉ daemon" };
  }
  return { ok: true, url: parsed.origin };
}

export function buildEndpointUrl(baseUrl, path) {
  const cleanBase = String(baseUrl || DEFAULT_BASE_URL).trim().replace(/\/+$/, "");
  const cleanPath = String(path || "").startsWith("/") ? path : `/${path}`;
  return `${cleanBase}${cleanPath}`;
}

export function isDefaultDaemonUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || DEFAULT_BASE_URL).trim());
    return LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase()) && parsed.port === "8899";
  } catch {
    return false;
  }
}

export function buildRequestHeaders(token = "", hasBody = false) {
  const headers = {};
  if (hasBody) headers["Content-Type"] = "application/json";
  if (token && String(token).trim()) {
    headers["X-AriaDM-Token"] = String(token).trim();
  }
  return headers;
}

export function createApiClient({ getConfig, fetchImpl = null, timeoutMs = DEFAULT_TIMEOUT_MS } = {}) {
  const doFetch = fetchImpl || globalThis.fetch.bind(globalThis);

  async function request(method, path, body = null, { timeout = timeoutMs } = {}) {
    const cfg = (typeof getConfig === "function" ? getConfig() : getConfig) || {};
    const baseUrl = cfg.baseUrl || DEFAULT_BASE_URL;
    const token = cfg.token || "";
    const url = buildEndpointUrl(baseUrl, path);
    const hasBody = body !== null && body !== undefined;

    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), timeout) : null;

    let res;
    try {
      res = await doFetch(url, {
        method,
        headers: buildRequestHeaders(token, hasBody),
        body: hasBody ? JSON.stringify(body) : undefined,
        signal: controller ? controller.signal : undefined,
      });
    } catch (err) {
      if (timer) clearTimeout(timer);
      const isTimeout = err?.name === "AbortError";
      throw new ApiError(0, "OFFLINE", isTimeout ? "Quá thời gian kết nối daemon" : "Không thể kết nối daemon");
    }
    if (timer) clearTimeout(timer);

    let data = null;
    const text = await res.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { raw: text };
      }
    }

    if (!res.ok) {
      const code = data?.code || (res.status === 401 ? "UNAUTHORIZED" : res.status === 403 ? "FORBIDDEN" : "HTTP_ERROR");
      const msg = data?.error || data?.message || `Lỗi HTTP ${res.status}`;
      throw new ApiError(res.status, code, msg, data);
    }

    return data;
  }

  return {
    health: () => request("GET", "/api/health"),
    system: () => request("GET", "/api/system"),
    tasks: () => request("GET", "/api/tasks"),
    streams: () => request("GET", "/api/streams"),
    settings: () => request("GET", "/api/settings"),
    saveSettings: (partial) => request("POST", "/api/settings", partial),
    openPath: (path, reveal = false) => request("POST", "/api/open_path", { path, reveal }),
    download: (payload) => request("POST", "/download", payload, { timeout: 5000 }),
    batchDownload: (payload) => request("POST", "/api/batch_download", payload, { timeout: 5000 }),
    cancelTask: (task_id) => request("POST", "/api/cancel_task", { task_id }),
    deleteTask: (task_id, delete_file = false) => request("POST", "/api/delete_task", { task_id, delete_file }),
    clearTasks: (all = false) => request("POST", "/api/clear_tasks", { all }),
    clearStreams: () => request("POST", "/api/clear_streams", {}),
    players: (refresh = false) => request("GET", refresh ? "/api/players?refresh=1" : "/api/players", null, { timeout: refresh ? 5000 : timeoutMs }),
    play: (payload) => request("POST", "/api/play", payload, { timeout: 18000 }),
    playStop: (payload) => request("POST", "/api/play/stop", payload, { timeout: 5000 }),
    playSessions: () => request("GET", "/api/play/sessions"),
    downloadSubtitle: (payload) => request("POST", "/api/download_subtitle", payload, { timeout: 15000 }),
  };
}
