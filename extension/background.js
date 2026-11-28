// AriaDM WebExtension Background Service Worker (Manifest V3, ES Module)
// Tự động bắt mọi file tải về & video stream đa luồng qua AriaDM Daemon (mặc định 127.0.0.1:8899)

import { buildEndpointUrl, buildRequestHeaders, isDefaultDaemonUrl } from "./lib/api.js";
import { loadPrefs } from "./lib/prefs.js";
import {
  MAX_STREAMS_PER_TAB,
  classifyResponse,
  isYouTubePageUrl,
  upsertStreamList,
} from "./lib/streams.js";

const CAPTURED_STREAMS = {}; // RAM fallback: tabId -> StreamEntry[]
const TAB_URLS = {}; // tabId -> last normalized pageUrl (without hash)
const TAB_QUEUES = new Map(); // tabId -> Promise chain for serialized write-through

const CATCH_EXTENSIONS = new Set([
  "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "zst",
  "iso", "img", "dmg", "bin", "cue", "deb", "rpm", "pkg", "apk", "msi", "exe", "appimage",
  "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "epub",
  "mp3", "flac", "wav", "aac", "ogg", "m4a", "opus", "wma",
  "mp4", "mkv", "webm", "mov", "avi", "flv", "m4v", "m3u8", "mpd", "vl",
  "torrent",
]);

function tabKey(tabId) {
  return `tab:${tabId}`;
}

function enqueueTabOp(tabId, fn) {
  const prev = TAB_QUEUES.get(tabId) || Promise.resolve();
  const next = prev.then(fn, fn).finally(() => {
    if (TAB_QUEUES.get(tabId) === next) {
      TAB_QUEUES.delete(tabId);
    }
  });
  TAB_QUEUES.set(tabId, next);
  return next;
}

async function readTabStreams(tabId) {
  const key = tabKey(tabId);
  try {
    if (chrome?.storage?.session) {
      const res = await chrome.storage.session.get(key);
      if (Array.isArray(res?.[key])) {
        CAPTURED_STREAMS[tabId] = res[key];
        return res[key];
      }
    }
  } catch {
    // Fallback to RAM below
  }
  return Array.isArray(CAPTURED_STREAMS[tabId]) ? CAPTURED_STREAMS[tabId] : [];
}

async function writeTabStreams(tabId, list) {
  const capped = list.slice(-MAX_STREAMS_PER_TAB);
  CAPTURED_STREAMS[tabId] = capped;
  updateTabBadge(tabId, capped);
  if (!chrome?.storage?.session) return;

  const key = tabKey(tabId);
  try {
    await chrome.storage.session.set({ [key]: capped });
  } catch {
    // Quota fallback: drop oldest half and retry once; keep RAM if still failing
    const halved = capped.slice(Math.floor(capped.length / 2));
    CAPTURED_STREAMS[tabId] = halved;
    updateTabBadge(tabId, halved);
    try {
      await chrome.storage.session.set({ [key]: halved });
    } catch {
      // Keep RAM cache intact
    }
  }
}

function updateTabBadge(tabId, list) {
  if (!Number.isInteger(tabId) || tabId < 0) return;
  const count = Array.isArray(list) ? list.length : 0;
  chrome.action.setBadgeText({ tabId, text: count > 0 ? String(count) : "" }).catch(() => {});
  if (count > 0) {
    const hasYouTube = list.some((s) => String(s.type || "").includes("YouTube"));
    chrome.action.setBadgeBackgroundColor({
      tabId,
      color: hasYouTube ? "#CC0000" : "#1976D2",
    }).catch(() => {});
  }
}

async function getDaemonConfig() {
  const prefs = await loadPrefs();
  return { baseUrl: prefs.baseUrl, token: prefs.token };
}

const NATIVE_HOST_NAME = "com.ariadm.daemon";
let ensureDaemonInFlight = null;

async function ensureDaemonRunning() {
  const { baseUrl } = await getDaemonConfig();
  if (!isDefaultDaemonUrl(baseUrl)) {
    return { ok: false, skipped: true };
  }
  if (ensureDaemonInFlight) return ensureDaemonInFlight;
  ensureDaemonInFlight = new Promise((resolve) => {
    if (!chrome?.runtime?.sendNativeMessage) {
      resolve({ ok: false, error: "nativeMessaging unavailable" });
      return;
    }
    try {
      chrome.runtime.sendNativeMessage(NATIVE_HOST_NAME, { action: "ensure_daemon" }, (resp) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message || "native host error" });
        } else {
          resolve(resp && typeof resp === "object" ? resp : { ok: false });
        }
      });
    } catch (err) {
      resolve({ ok: false, error: String(err) });
    }
  }).finally(() => {
    ensureDaemonInFlight = null;
  });
  return ensureDaemonInFlight;
}

async function postDaemon(path, payload) {
  const { baseUrl, token } = await getDaemonConfig();
  const send = async () => {
    const res = await fetch(buildEndpointUrl(baseUrl, path), {
      method: "POST",
      headers: buildRequestHeaders(token, true),
      body: JSON.stringify(payload),
    });
    return await res.json().catch(() => null);
  };
  try {
    return await send();
  } catch {
    if ((path === "/download" || path === "/api/batch_download") && isDefaultDaemonUrl(baseUrl)) {
      const started = await ensureDaemonRunning();
      if (started?.ok) {
        try {
          return await send();
        } catch {
          return null;
        }
      }
    }
    return null;
  }
}

async function getCookiesForUrl(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    if (!cookies || cookies.length === 0) return "";
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch {
    return "";
  }
}

async function openManagerTab(route = "") {
  ensureDaemonRunning().catch(() => {});
  const appBase = chrome.runtime.getURL("app.html");
  const targetUrl = route ? `${appBase}${route.startsWith("#") ? route : `#${route}`}` : appBase;
  try {
    const tabs = await chrome.tabs.query({ url: `${appBase}*` });
    if (tabs && tabs.length > 0) {
      const existing = tabs[0];
      const updateOpts = { active: true };
      if (route) updateOpts.url = targetUrl;
      await chrome.tabs.update(existing.id, updateOpts);
      if (existing.windowId !== undefined) {
        await chrome.windows.update(existing.windowId, { focused: true }).catch(() => {});
      }
      return existing;
    }
  } catch {
    // Fallback to create
  }
  return chrome.tabs.create({ url: targetUrl });
}

// =====================================================================
// 1. CONTEXT MENUS & LIFECYCLE
// =====================================================================

function setupContextMenus() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "ariadm_download_link",
      title: "⚡ Tải bằng AriaDM (16 luồng)",
      contexts: ["link", "image", "video", "audio"],
    });
    chrome.contextMenus.create({
      id: "ariadm_download_all",
      title: "⚡ Tải tất cả bằng AriaDM",
      contexts: ["page"],
    });
    chrome.contextMenus.create({
      id: "ariadm_download_selected",
      title: "⚡ Tải các liên kết đã chọn bằng AriaDM",
      contexts: ["selection"],
    });
    chrome.contextMenus.create({
      id: "ariadm_open_manager",
      title: "🖥 Mở trình quản lý AriaDM",
      contexts: ["page", "action"],
    });
  });
}

chrome.runtime.onInstalled.addListener(async (details) => {
  setupContextMenus();
  if (details?.reason === "install") {
    const prefs = await loadPrefs();
    if (!prefs.welcomeShown) {
      openManagerTab("#/welcome").catch(() => {});
    }
  }
});

chrome.runtime.onStartup.addListener(setupContextMenus);
setupContextMenus();

chrome.commands?.onCommand?.addListener((command) => {
  if (command === "open-manager") {
    openManagerTab().catch(() => {});
  }
});

function extractPageLinks() {
  const links = [];
  const seen = new Set();
  document.querySelectorAll("a[href]").forEach((el) => {
    try {
      const href = el.href;
      if (href && !seen.has(href)) {
        seen.add(href);
        links.push({ url: href, text: (el.innerText || el.title || "").trim() });
      }
    } catch {}
  });
  document.querySelectorAll("img[src], video[src], source[src], audio[src]").forEach((el) => {
    try {
      const src = el.src;
      if (src && !seen.has(src)) {
        seen.add(src);
        links.push({ url: src, text: (el.alt || el.title || "Media").trim() });
      }
    } catch {}
  });
  return links;
}

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const ua = typeof navigator !== "undefined" ? navigator.userAgent : "";
  if (info.menuItemId === "ariadm_open_manager") {
    await openManagerTab();
    return;
  }
  if (info.menuItemId === "ariadm_download_link") {
    const targetUrl = info.linkUrl || info.srcUrl;
    if (!targetUrl || targetUrl.startsWith("javascript:")) return;
    const cookies = await getCookiesForUrl(targetUrl);
    await postDaemon("/download", {
      url: targetUrl,
      referer: tab ? tab.url : "",
      filename: "",
      cookies,
      ua,
    });
  } else if (info.menuItemId === "ariadm_download_all") {
    if (!tab || !tab.id) return;
    chrome.scripting.executeScript(
      { target: { tabId: tab.id, allFrames: true }, func: extractPageLinks },
      async (results) => {
        let allItems = [];
        if (results) {
          for (const r of results) {
            if (r?.result && Array.isArray(r.result)) allItems = allItems.concat(r.result);
          }
        }
        const validUrls = Array.from(
          new Set(
            allItems
              .map((i) => i.url)
              .filter((u) => u && (u.startsWith("http://") || u.startsWith("https://") || u.startsWith("magnet:")))
          )
        );
        if (validUrls.length > 0) {
          await postDaemon("/api/batch_download", {
            urls: validUrls,
            referer: tab.url || "",
            ua,
          });
        }
      }
    );
  } else if (info.menuItemId === "ariadm_download_selected") {
    if (!tab || !tab.id) return;
    const text = info.selectionText || "";
    const urlMatches = text.match(/https?:\/\/[^\s"'<>]+/gi) || [];
    const validUrls = Array.from(new Set(urlMatches));
    if (validUrls.length > 0) {
      await postDaemon("/api/batch_download", {
        urls: validUrls,
        referer: tab.url || "",
        ua,
      });
    }
  }
});

// =====================================================================
// 2. DOWNLOADS INTERCEPTION
// =====================================================================

chrome.downloads.onDeterminingFilename.addListener((downloadItem, suggest) => {
  const url = downloadItem.finalUrl || downloadItem.url || "";
  const filename = downloadItem.filename || "";

  if (!url || url.startsWith("data:") || url.startsWith("blob:")) {
    suggest();
    return;
  }

  const ext = (filename.split(".").pop() || url.split("?")[0].split(".").pop() || "").toLowerCase();
  const shouldCatch = CATCH_EXTENSIONS.has(ext) || downloadItem.fileSize > 5 * 1024 * 1024;

  if (shouldCatch) {
    chrome.downloads.cancel(downloadItem.id, () => {
      chrome.downloads.erase({ id: downloadItem.id }, () => {});
    });

    const ua = typeof navigator !== "undefined" ? navigator.userAgent : "";
    getCookiesForUrl(url).then((cookies) => {
      postDaemon("/download", {
        url,
        referer: downloadItem.referrer || "",
        filename,
        cookies,
        ua,
      });
    });
    return;
  }

  suggest();
});

// =====================================================================
// 3. NETWORK SNIFFER + PERSISTENT STREAM STORAGE (FR-10, FR-11)
// =====================================================================

function recordTabStream(tabId, entry, { syncDaemon = true } = {}) {
  return enqueueTabOp(tabId, async () => {
    const current = await readTabStreams(tabId);
    const { list, changed } = upsertStreamList(current, entry, MAX_STREAMS_PER_TAB);
    if (!changed) return;
    await writeTabStreams(tabId, list);
    if (syncDaemon) {
      postDaemon("/api/register_stream", {
        url: entry.url,
        referer: entry.pageUrl || "",
        filename: entry.title || "",
        kind: entry.category === "subtitle" ? "subtitle" : undefined,
        category: entry.category || "",
        lang: entry.lang || "",
        label: entry.label || "",
        resolution: entry.resolution || "--",
        size: entry.size || "--",
      }).catch(() => {});
    }
  });
}

function pageIdentityKey(url) {
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase();
    if (host.endsWith("youtube.com") && parsed.pathname === "/watch") {
      return `${parsed.origin}/watch?v=${parsed.searchParams.get("v") || ""}`;
    }
    return `${parsed.origin}${parsed.pathname}`;
  } catch {
    return String(url || "").split(/[?#]/)[0];
  }
}

async function resolveTabForRequest(details) {
  if (Number.isInteger(details.tabId) && details.tabId >= 0) {
    return chrome.tabs.get(details.tabId).catch(() => null);
  }
  const initiator = details.initiator || details.documentUrl || "";
  if (initiator.startsWith("http")) {
    const tabs = await chrome.tabs.query({}).catch(() => []);
    const matched = tabs.find((t) => t.url && t.url.startsWith(initiator));
    if (matched) return matched;
  }
  return null;
}

chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    try {
      const classified = classifyResponse(details.url, details.responseHeaders || []);
      if (!classified) return;

      resolveTabForRequest(details).then((tab) => {
        if (!tab || !Number.isInteger(tab.id) || tab.id < 0) return;
        const entry = {
          url: details.url,
          type: classified.type,
          category: classified.category,
          lang: classified.lang || "",
          title: tab.title || "Download Item",
          pageUrl: tab.url || "",
          resolution: classified.resolution,
          size: classified.size,
          time: Date.now(),
        };
        recordTabStream(tab.id, entry);
      }).catch(() => {});
    } catch {}
  },
  { urls: ["<all_urls>"] },
  ["responseHeaders"]
);

function checkPageUrl(tabId, url, title) {
  if (!url || !url.startsWith("http")) return;
  if (isYouTubePageUrl(url)) {
    recordTabStream(tabId, {
      url,
      type: "YouTube Video",
      title: title || "YouTube Video",
      pageUrl: url,
      resolution: "--",
      size: "--",
      time: Date.now(),
    });
  }
}

async function clearTabStreams(tabId) {
  await enqueueTabOp(tabId, async () => {
    delete CAPTURED_STREAMS[tabId];
    updateTabBadge(tabId, []);
    if (chrome?.storage?.session) {
      await chrome.storage.session.remove(tabKey(tabId)).catch(() => {});
    }
  });
}

async function clearAllStreams() {
  const ids = new Set(Object.keys(CAPTURED_STREAMS).map((k) => Number(k)));
  if (chrome?.storage?.session) {
    try {
      const all = await chrome.storage.session.get(null);
      for (const k of Object.keys(all || {})) {
        if (k.startsWith("tab:")) ids.add(Number(k.slice(4)));
      }
    } catch {}
  }
  await Promise.all(Array.from(ids).filter((id) => Number.isInteger(id) && id >= 0).map((id) => clearTabStreams(id)));
}

async function readAllTabStreams() {
  const merged = [];
  const seenTabIds = new Set();
  if (chrome?.storage?.session) {
    try {
      const all = await chrome.storage.session.get(null);
      for (const [k, val] of Object.entries(all || {})) {
        if (k.startsWith("tab:") && Array.isArray(val)) {
          seenTabIds.add(Number(k.slice(4)));
          merged.push(...val);
        }
      }
    } catch {}
  }
  for (const [tid, list] of Object.entries(CAPTURED_STREAMS)) {
    if (!seenTabIds.has(Number(tid)) && Array.isArray(list)) {
      merged.push(...list);
    }
  }
  return merged;
}

function extractDomSubtitleTracks() {
  const tracks = [];
  const seen = new Set();
  const base = window.location.href;
  const pushItem = (rawUrl, lang = "", label = "") => {
    try {
      const full = new URL(rawUrl, base).href;
      if (!full.startsWith("http://") && !full.startsWith("https://")) return;
      if (seen.has(full)) return;
      seen.add(full);
      tracks.push({ url: full, lang: String(lang || "").trim(), label: String(label || "").trim() });
    } catch {}
  };
  document.querySelectorAll("track[src]").forEach((t) => {
    const kind = String(t.kind || "").toLowerCase();
    if (!kind || kind === "subtitles" || kind === "captions") {
      pushItem(t.getAttribute("src") || t.src, t.srclang || "", t.label || "");
    }
  });
  document.querySelectorAll("[data-subtitle]").forEach((node) => {
    const raw = (node.getAttribute("data-subtitle") || "").trim();
    if (raw) {
      pushItem(raw, node.getAttribute("data-lang") || "", (node.textContent || "").trim().slice(0, 60));
    }
  });
  return tracks;
}

async function scanTabSubtitles(tabId, pageUrl, pageTitle) {
  if (!Number.isInteger(tabId) || tabId < 0 || !pageUrl || !pageUrl.startsWith("http")) return;
  if (!chrome?.scripting?.executeScript) return;
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: extractDomSubtitleTracks,
    });
    for (const frameRes of results || []) {
      for (const tr of frameRes?.result || []) {
        const classified = classifyResponse(tr.url, []) || {
          category: "subtitle",
          type: "Subtitle",
          lang: tr.lang || "",
          resolution: tr.lang ? tr.lang.toUpperCase() : "--",
          size: "--",
        };
        await recordTabStream(tabId, {
          url: tr.url,
          type: classified.type,
          category: "subtitle",
          lang: tr.lang || classified.lang || "",
          label: tr.label || "",
          title: tr.label
            ? `${pageTitle || "Phụ đề"} — ${tr.label}`
            : (pageTitle || "Phụ đề"),
          pageUrl,
          resolution: (tr.lang || classified.lang || "").toUpperCase() || "--",
          size: classified.size || "--",
          time: Date.now(),
        });
      }
    }
  } catch {
    // Ignore restricted chrome:// or cross-origin blocked frames
  }
}

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.url && changeInfo.status === "loading") {
    const nextKey = pageIdentityKey(changeInfo.url);
    const prevKey = TAB_URLS[tabId];
    TAB_URLS[tabId] = nextKey;
    if (prevKey && prevKey !== nextKey) {
      clearTabStreams(tabId).then(() => {
        if (tab?.url) checkPageUrl(tabId, tab.url, tab.title);
      });
      return;
    }
  }
  if (tab?.url) {
    if (!TAB_URLS[tabId]) TAB_URLS[tabId] = pageIdentityKey(tab.url);
    checkPageUrl(tabId, tab.url, tab.title);
    if (changeInfo.status === "complete") {
      scanTabSubtitles(tabId, tab.url, tab.title).catch(() => {});
    }
  }
});

chrome.tabs.onRemoved.addListener((tabId) => {
  delete TAB_URLS[tabId];
  clearTabStreams(tabId).catch(() => {});
});

// =====================================================================
// 4. MESSAGING WITH POPUP / CLIENT UI
// =====================================================================

chrome.runtime.onMessage.addListener((req, sender, sendResponse) => {
  if (req?.action === "get_media") {
    const tabId = req.tabId;
    if (!Number.isInteger(tabId) || tabId < 0) {
      sendResponse({ media: [] });
      return false;
    }
    chrome.tabs.get(tabId)
      .then((tab) => (tab?.url ? scanTabSubtitles(tabId, tab.url, tab.title) : null))
      .catch(() => {})
      .finally(() => {
        readTabStreams(tabId).then((media) => sendResponse({ media })).catch(() => sendResponse({ media: [] }));
      });
    return true;
  }

  if (req?.action === "get_all_media") {
    readAllTabStreams().then((media) => sendResponse({ media })).catch(() => sendResponse({ media: [] }));
    return true;
  }

  if (req?.action === "get_cookies") {
    getCookiesForUrl(req.url || "").then((cookies) => sendResponse({ cookies })).catch(() => sendResponse({ cookies: "" }));
    return true;
  }

  if (req?.action === "open_manager") {
    openManagerTab(req.route || "").then(() => sendResponse({ ok: true })).catch(() => sendResponse({ ok: false }));
    return true;
  }

  if (req?.action === "ensure_daemon") {
    ensureDaemonRunning().then((res) => sendResponse(res)).catch(() => sendResponse({ ok: false }));
    return true;
  }

  if (req?.action === "clear_streams") {
    const promise = Number.isInteger(req.tabId) ? clearTabStreams(req.tabId) : clearAllStreams();
    promise.then(() => sendResponse({ ok: true })).catch(() => sendResponse({ ok: false }));
    return true;
  }

  return false;
});
