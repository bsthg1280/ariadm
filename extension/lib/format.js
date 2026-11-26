// Pure formatting, validation, and CLI command helpers (ES module, no DOM/remote deps)

export function formatBytes(bytes) {
  if (typeof bytes === "string") {
    const trimmed = bytes.trim();
    if (!trimmed || trimmed === "--") return "--";
    const num = Number(trimmed);
    if (!Number.isFinite(num)) return trimmed;
    bytes = num;
  }
  if (!bytes || !Number.isFinite(bytes) || bytes <= 0) return "--";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let val = Number(bytes);
  let i = 0;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(1)} ${units[i]}`;
}

export function parseHumanSize(str) {
  if (typeof str === "number") return Number.isFinite(str) ? str : -1;
  const s = String(str || "").trim();
  if (!s || s === "--") return -1;
  const match = s.match(/^([\d.]+)\s*([KMGTPE]?i?B)(?:\/s)?$/i);
  if (!match) return -1;
  const num = parseFloat(match[1]);
  if (!Number.isFinite(num)) return -1;
  const unit = match[2].toUpperCase();
  const base = unit.includes("IB") ? 1024 : 1000;
  const expMap = { B: 0, KB: 1, KIB: 1, MB: 2, MIB: 2, GB: 3, GIB: 3, TB: 4, TIB: 4, PB: 5, PIB: 5 };
  const exp = expMap[unit] ?? 0;
  return num * Math.pow(base, exp);
}

export function formatEta(eta) {
  if (eta === null || eta === undefined || eta === "" || eta === "--") return "--";
  return String(eta);
}

export function formatDateTime(epochSec) {
  const n = Number(epochSec);
  if (!Number.isFinite(n) || n <= 0) return "--";
  const ms = n > 1e12 ? n : n * 1000;
  try {
    return new Date(ms).toLocaleString("vi-VN", {
      hour12: false,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return new Date(ms).toISOString();
  }
}

export function formatTimeShort(epochMsOrSec) {
  const n = Number(epochMsOrSec);
  if (!Number.isFinite(n) || n <= 0) return "--";
  const ms = n > 1e12 ? n : n * 1000;
  try {
    return new Date(ms).toLocaleTimeString("vi-VN", { hour12: false });
  } catch {
    return "--";
  }
}

function shellQuoteArg(val) {
  const clean = String(val || "").replace(/[\r\n\0]/g, "").replace(/"/g, '\\"');
  return `"${clean}"`;
}

export function buildCliCommand(item, defaultDir = "") {
  const url = String(item?.url || "").trim();
  if (!url) return "";
  const parts = ["ariadm", "get", shellQuoteArg(url)];
  const referer = item?.referer || item?.pageUrl || "";
  if (referer && !url.toLowerCase().startsWith("magnet:")) {
    parts.push("--referer", shellQuoteArg(referer));
  }
  const dir = item?.dir || defaultDir || "";
  if (dir) {
    parts.push("-d", shellQuoteArg(dir));
  }
  const filename = item?.filename || "";
  if (filename) {
    parts.push("-o", shellQuoteArg(filename));
  }
  return parts.join(" ");
}

export function validateDownloadUrl(raw) {
  const url = String(raw || "").trim();
  if (!url) return { ok: false, error: "URL không được để trống" };
  if (/\s/.test(url)) return { ok: false, error: "URL không được chứa khoảng trắng" };
  if (url.startsWith("-")) return { ok: false, error: "URL không hợp lệ (bắt đầu bằng '-')" };
  const low = url.toLowerCase();
  if (low.startsWith("magnet:")) {
    if (low.length <= "magnet:?".length) {
      return { ok: false, error: "Link magnet không hợp lệ" };
    }
    return { ok: true, url, isMagnet: true };
  }
  try {
    const parsed = new URL(url);
    if (!["http:", "https:", "ftp:"].includes(parsed.protocol)) {
      return { ok: false, error: "Chỉ hỗ trợ http://, https://, ftp:// hoặc magnet:" };
    }
    if (!parsed.hostname) {
      return { ok: false, error: "URL thiếu tên miền" };
    }
    return { ok: true, url, isMagnet: false };
  } catch {
    return { ok: false, error: "Định dạng URL không hợp lệ" };
  }
}

export function extractFilenameFromPath(filePath) {
  const raw = String(filePath || "");
  if (!raw) return "";
  const idx = Math.max(raw.lastIndexOf("/"), raw.lastIndexOf("\\"));
  return idx >= 0 ? raw.slice(idx + 1) : raw;
}

export function extractDirFromPath(filePath) {
  const raw = String(filePath || "");
  if (!raw) return "";
  const idx = Math.max(raw.lastIndexOf("/"), raw.lastIndexOf("\\"));
  return idx > 0 ? raw.slice(0, idx) : "";
}
