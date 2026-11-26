// UI preferences persistence in chrome.storage.local (FR-09)

export const DEFAULT_PREFS = {
  baseUrl: "http://127.0.0.1:8899",
  token: "",
  theme: "dark",
  pollIntervalMs: 1000,
  lastRoute: "#/tasks",
  keepLastRoute: true,
  filters: { status: "all", category: "all" },
  sort: { key: "created_at", dir: "desc" },
  toasts: true,
  welcomeShown: false,
};

const STORAGE_KEY = "ariadm_prefs";

export function normalizePrefs(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const poll = Number(src.pollIntervalMs);
  return {
    baseUrl: typeof src.baseUrl === "string" && src.baseUrl.trim() ? src.baseUrl.trim().replace(/\/+$/, "") : DEFAULT_PREFS.baseUrl,
    token: typeof src.token === "string" ? src.token : "",
    theme: "dark",
    pollIntervalMs: Number.isFinite(poll) ? Math.max(500, Math.min(5000, Math.round(poll))) : DEFAULT_PREFS.pollIntervalMs,
    lastRoute: typeof src.lastRoute === "string" && src.lastRoute.startsWith("#/") ? src.lastRoute : DEFAULT_PREFS.lastRoute,
    keepLastRoute: typeof src.keepLastRoute === "boolean" ? src.keepLastRoute : DEFAULT_PREFS.keepLastRoute,
    filters: {
      status: src.filters?.status || "all",
      category: src.filters?.category || "all",
    },
    sort: {
      key: src.sort?.key || "created_at",
      dir: src.sort?.dir === "asc" ? "asc" : "desc",
    },
    toasts: typeof src.toasts === "boolean" ? src.toasts : true,
    welcomeShown: Boolean(src.welcomeShown),
  };
}

export async function loadPrefs() {
  if (typeof chrome !== "undefined" && chrome?.storage?.local) {
    try {
      const res = await chrome.storage.local.get(STORAGE_KEY);
      return normalizePrefs(res?.[STORAGE_KEY]);
    } catch {
      return normalizePrefs(null);
    }
  }
  return normalizePrefs(null);
}

export async function savePrefs(partial) {
  const current = await loadPrefs();
  const next = normalizePrefs({
    ...current,
    ...partial,
    filters: { ...current.filters, ...(partial?.filters || {}) },
    sort: { ...current.sort, ...(partial?.sort || {}) },
  });
  if (typeof chrome !== "undefined" && chrome?.storage?.local) {
    await chrome.storage.local.set({ [STORAGE_KEY]: next });
  }
  return next;
}
