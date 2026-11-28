// Stream classification, segment filtering, master priority, and deduplication (FR-11, FR-06)
import { formatBytes } from "./format.js";

export const MAX_STREAMS_PER_TAB = 50;

const SEGMENT_EXT_RE = /\.(ts|m4s|m4v|aac)$/i;
const SEGMENT_PATH_RE = /\/(seg|chunk|frag|range)(?:[\/_-]|\d|$)/i;
const ASSET_EXT_RE = /\.(js|mjs|css|json|html?|xml|svg|png|jpe?g|gif|webp|ico|woff2?|ttf|eot|map)$/i;
const SUBTITLE_EXT_RE = /\.(vtt|srt|ass|ssa|ttml|dfxp)$/i;
const MANIFEST_EXT_RE = /\.(m3u8|mpd|vl)$/i;
const DIRECT_FILE_EXT_RE =
  /\.(mp4|mkv|webm|mov|avi|flv|mp3|flac|wav|ogg|m4a|opus|wma|zip|rar|7z|tar|gz|bz2|xz|tgz|zst|iso|img|dmg|bin|cue|deb|rpm|pkg|apk|msi|exe|appimage|pdf|docx?|xlsx?|pptx?|epub|torrent)$/i;

const NON_PLAYABLE_EXT_RE =
  /\.(zip|rar|7z|tar|gz|bz2|xz|tgz|zst|iso|img|dmg|bin|cue|deb|rpm|pkg|apk|msi|exe|appimage|pdf|docx?|xlsx?|pptx?|epub|torrent)$/i;

const HLS_VARIANT_TOKEN_RE = /(chunklist|variant|prog_index|(?:^|[\/_-])(?:240p|360p|480p|720p|1080p|1440p|2160p|4k|\d{3,4}x\d{3,4}|video_\d+|audio_\d+|media_\d+))/i;
const HLS_MASTER_NAME_RE = /(?:^|\/)(?:master|playlist|index|manifest)\.(?:m3u8|vl)$/i;
const IDENTITY_QUERY_KEYS = ["v", "id", "file", "name", "quality", "q", "res"];

export function isSegmentRequest(url) {
  try {
    const parsed = new URL(url);
    const path = parsed.pathname.toLowerCase();
    if (SEGMENT_EXT_RE.test(path)) return true;
    if (SEGMENT_PATH_RE.test(path)) return true;
    if (parsed.searchParams.has("range") || parsed.searchParams.has("bytestart")) return true;
    return false;
  } catch {
    return true;
  }
}

export function classifyResponse(url, responseHeaders = []) {
  if (!url || !/^https?:\/\//i.test(url)) return null;

  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  const path = parsed.pathname.toLowerCase();
  const query = parsed.search.toLowerCase();

  let contentType = "";
  let contentLength = 0;
  let isAttachment = false;

  for (const h of responseHeaders || []) {
    const name = String(h?.name || "").toLowerCase();
    const val = String(h?.value || "");
    if (name === "content-type") contentType = val.toLowerCase();
    else if (name === "content-length") contentLength = parseInt(val, 10) || 0;
    else if (name === "content-disposition" && val.toLowerCase().includes("attachment")) {
      isAttachment = true;
    }
  }

  let category = null; // manifest | subtitle | attachment | direct
  let mediaType = "File";
  let lang = parsed.searchParams.get("lang") || parsed.searchParams.get("hl") || "";

  const looksLikeSubtitle =
    SUBTITLE_EXT_RE.test(path) ||
    path.includes("/api/timedtext") ||
    path.includes("timedtext") ||
    contentType.includes("text/vtt") ||
    contentType.includes("subrip") ||
    contentType.includes("text/srt") ||
    contentType.includes("ttml+xml") ||
    contentType.includes("text/x-ssa");

  if (looksLikeSubtitle) {
    category = "subtitle";
    const extMatch = path.match(SUBTITLE_EXT_RE);
    const fmt = extMatch
      ? extMatch[1].toUpperCase()
      : contentType.includes("vtt")
        ? "VTT"
        : (contentType.includes("srt") || contentType.includes("subrip"))
          ? "SRT"
          : path.includes("timedtext")
            ? "TT"
            : "SUB";
    mediaType = `Subtitle (${fmt})`;
    return {
      category,
      type: mediaType,
      lang: lang.slice(0, 32),
      resolution: lang ? lang.toUpperCase() : "--",
      size: contentLength > 0 ? formatBytes(contentLength) : "--",
    };
  }

  const isNonStreamAsset =
    ASSET_EXT_RE.test(path) ||
    contentType.includes("json") ||
    contentType.includes("javascript") ||
    contentType.includes("text/html") ||
    contentType.includes("text/css") ||
    contentType.startsWith("image/");

  const looksLikeManifestPath =
    MANIFEST_EXT_RE.test(path) ||
    path.includes(".m3u8") ||
    query.includes(".m3u8") ||
    (!isNonStreamAsset && path.includes("/manifest"));

  if (
    contentType.includes("application/vnd.apple.mpegurl") ||
    contentType.includes("application/x-mpegurl") ||
    contentType.includes("audio/mpegurl") ||
    contentType.includes("application/dash+xml") ||
    looksLikeManifestPath
  ) {
    category = "manifest";
    if (path.endsWith(".mpd") || query.includes(".mpd") || contentType.includes("dash+xml")) {
      mediaType = "DASH Stream";
    } else if (path.endsWith(".m3u8") || path.includes(".m3u8") || query.includes(".m3u8") || contentType.includes("mpegurl")) {
      mediaType = "HLS Stream";
    } else {
      mediaType = "HLS Stream (.vl)";
    }
  } else {
    if (isSegmentRequest(url)) return null;

    if (isAttachment) {
      category = "attachment";
      mediaType = inferLabelFromExtOrType(path, contentType, "Attachment");
    } else if (DIRECT_FILE_EXT_RE.test(path)) {
      category = "direct";
      mediaType = inferLabelFromExtOrType(path, contentType, "File");
    } else if (
      (contentType.startsWith("video/") && !contentType.includes("mp2t")) ||
      contentType.startsWith("audio/") ||
      contentType.includes("application/zip") ||
      contentType.includes("application/x-rar") ||
      contentType.includes("application/x-7z") ||
      contentType.includes("application/pdf")
    ) {
      category = "direct";
      mediaType = inferLabelFromExtOrType(path, contentType, "File");
    }
  }

  if (!category) return null;

  return {
    category,
    type: mediaType,
    resolution: "--",
    size: contentLength > 0 ? formatBytes(contentLength) : "--",
  };
}

function inferLabelFromExtOrType(path, contentType, fallback) {
  if (path.endsWith(".mp4") || contentType.includes("video/mp4")) return "MP4 Video";
  if (path.endsWith(".webm") || contentType.includes("video/webm")) return "WebM Video";
  if (path.endsWith(".mkv")) return "MKV Video";
  if (contentType.startsWith("video/") || /\.(mov|avi|flv)$/.test(path)) return "Video";
  if (contentType.startsWith("audio/") || /\.(mp3|flac|wav|ogg|m4a|opus|wma)$/.test(path)) return "Audio";
  if (/\.(zip|rar|7z|tar|gz|bz2|xz|tgz|zst)$/.test(path) || /zip|rar|7z/.test(contentType)) return "Archive";
  if (/\.(iso|img|dmg|bin|cue)$/.test(path)) return "Disk Image";
  if (/\.(deb|rpm|pkg|apk|msi|exe|appimage)$/.test(path)) return "Package / App";
  if (/\.(pdf|docx?|xlsx?|pptx?|epub)$/.test(path) || contentType.includes("pdf")) return "Document";
  if (path.endsWith(".torrent")) return "Torrent";
  return fallback;
}

export function isYouTubePageUrl(url) {
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase();
    if (host.endsWith("youtube.com")) {
      if (parsed.pathname === "/watch" && parsed.searchParams.get("v")) return true;
      if (parsed.pathname.startsWith("/shorts/") || parsed.pathname.startsWith("/live/")) return true;
    }
    if (host === "youtu.be" && parsed.pathname.length > 1) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

export function streamDedupeKey(url) {
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase();
    if (host.endsWith("youtube.com") && parsed.pathname === "/watch" && parsed.searchParams.get("v")) {
      return `${parsed.origin}${parsed.pathname}?v=${parsed.searchParams.get("v")}`;
    }
    const base = `${parsed.origin}${parsed.pathname}`;
    const idParts = [];
    for (const k of IDENTITY_QUERY_KEYS) {
      const val = parsed.searchParams.get(k);
      if (val) idParts.push(`${k}=${val}`);
    }
    return idParts.length > 0 ? `${base}?${idParts.join("&")}` : base;
  } catch {
    return String(url || "").split("?")[0];
  }
}

export function hlsGroupKey(url) {
  try {
    const parsed = new URL(url);
    const dir = parsed.pathname.slice(0, parsed.pathname.lastIndexOf("/") + 1);
    return `${parsed.origin}${dir}`;
  } catch {
    return String(url || "");
  }
}

export function classifyHlsRole(entry) {
  const type = String(entry?.type || "").toLowerCase();
  const url = String(entry?.url || "");
  let path = "";
  try {
    path = new URL(url).pathname.toLowerCase();
  } catch {
    path = url.split("?")[0].toLowerCase();
  }
  const isHls = type.includes("hls") || path.endsWith(".m3u8") || path.endsWith(".vl");
  if (!isHls) return "none";
  if (HLS_MASTER_NAME_RE.test(path)) return "master";
  if (HLS_VARIANT_TOKEN_RE.test(path)) return "variant";
  return "master";
}

export function upsertStreamList(existingList, newEntry, maxItems = MAX_STREAMS_PER_TAB) {
  const list = Array.isArray(existingList) ? [...existingList] : [];
  const entry = {
    ...newEntry,
    title: String(newEntry?.title || "Download Item").slice(0, 200),
    url: String(newEntry?.url || "").slice(0, 2048),
    resolution: newEntry?.resolution || "--",
    size: newEntry?.size || "--",
    time: Number(newEntry?.time || Date.now()),
  };

  const role = classifyHlsRole(entry);
  const group = role !== "none" ? hlsGroupKey(entry.url) : "";

  if (role === "variant") {
    const hasMasterInGroup = list.some(
      (item) => classifyHlsRole(item) === "master" && hlsGroupKey(item.url) === group
    );
    if (hasMasterInGroup) return { list, changed: false };
  }

  let filtered = list;
  if (role === "master") {
    filtered = list.filter(
      (item) => !(classifyHlsRole(item) === "variant" && hlsGroupKey(item.url) === group)
    );
  }

  const key = streamDedupeKey(entry.url);
  const idx = filtered.findIndex((item) => streamDedupeKey(item.url) === key);
  if (idx >= 0) {
    const prev = filtered[idx];
    const merged = {
      ...prev,
      ...entry,
      resolution: entry.resolution !== "--" ? entry.resolution : prev.resolution || "--",
      size: entry.size !== "--" ? entry.size : prev.size || "--",
    };
    filtered.splice(idx, 1);
    filtered.push(merged);
  } else {
    filtered.push(entry);
  }

  if (filtered.length > maxItems) {
    filtered = filtered.slice(filtered.length - maxItems);
  }
  return { list: filtered, changed: true };
}

export function mergeStreamLists(daemonStreams = [], swStreams = []) {
  const byUrl = new Map();
  const all = [...(Array.isArray(daemonStreams) ? daemonStreams : []), ...(Array.isArray(swStreams) ? swStreams : [])];
  for (const raw of all) {
    const url = String(raw?.url || "").trim();
    if (!url) continue;
    const normalized = {
      url,
      type: raw.type || raw.kind || "File",
      category: raw.category || raw.kind || "",
      lang: raw.lang || "",
      label: raw.label || "",
      title: raw.title || raw.fn || "Stream",
      pageUrl: raw.pageUrl || raw.ref || "",
      resolution: raw.resolution || "--",
      size: raw.size || "--",
      time: Number(raw.time || (raw.t ? raw.t * 1000 : Date.now())),
    };
    const prev = byUrl.get(url);
    if (!prev) {
      byUrl.set(url, normalized);
    } else {
      byUrl.set(url, {
        ...prev,
        ...normalized,
        lang: normalized.lang || prev.lang || "",
        label: normalized.label || prev.label || "",
        category: normalized.category || prev.category || "",
        resolution: normalized.resolution !== "--" ? normalized.resolution : prev.resolution,
        size: normalized.size !== "--" ? normalized.size : prev.size,
        time: Math.max(prev.time, normalized.time),
      });
    }
  }
  return Array.from(byUrl.values()).sort((a, b) => b.time - a.time);
}

export function isSubtitleStream(entry) {
  const cat = String(entry?.category || entry?.kind || "").toLowerCase();
  if (cat === "subtitle") return true;
  const t = String(entry?.type || "").toLowerCase();
  if (t.startsWith("subtitle")) return true;
  const url = String(entry?.url || "").trim();
  try {
    const path = new URL(url).pathname.toLowerCase();
    return SUBTITLE_EXT_RE.test(path) || path.includes("/api/timedtext");
  } catch {
    return false;
  }
}

export function isPlayableStream(entry) {
  if (isSubtitleStream(entry)) return false;
  const url = String(entry?.url || "").trim();
  if (!url || !/^https?:\/\//i.test(url)) return false;
  let path = "";
  try {
    path = new URL(url).pathname.toLowerCase();
  } catch {
    path = url.split("?")[0].toLowerCase();
  }
  if (NON_PLAYABLE_EXT_RE.test(path)) return false;
  const t = String(entry?.type || entry?.kind || "").toLowerCase();
  if (["archive", "document", "package", "disc", "torrent", "subtitle"].includes(t)) return false;
  return true;
}
