// Task filtering and sorting helpers (pure ES module)
import { parseHumanSize } from "./format.js";

const ACTIVE_STATUSES = new Set(["starting", "downloading", "pending", "queued", "resolving"]);
const DONE_STATUSES = new Set(["completed", "done"]);
const FAIL_STATUSES = new Set(["error", "cancelled"]);

export function isActiveStatus(status) {
  return ACTIVE_STATUSES.has(String(status || "").toLowerCase());
}

export function isTerminalStatus(status) {
  return !isActiveStatus(status);
}

export function matchesStatusFilter(status, filter) {
  if (!filter || filter === "all") return true;
  const s = String(status || "").toLowerCase();
  if (filter === "downloading") return ACTIVE_STATUSES.has(s);
  if (filter === "completed") return DONE_STATUSES.has(s);
  if (filter === "error") return FAIL_STATUSES.has(s);
  return s === filter;
}

export function inferCategory(task) {
  if (task?.kind && task.kind !== "other") return String(task.kind).toLowerCase();
  const text = String(task?.filename || task?.url || "").split("?")[0].split("#")[0].toLowerCase();
  if (/\.(mp4|mkv|webm|mov|avi|flv|m4v|ts)$/.test(text) || text.includes(".m3u8") || text.includes(".mpd")) {
    return "video";
  }
  if (/\.(mp3|flac|wav|aac|ogg|m4a|opus|wma)$/.test(text)) return "audio";
  if (/\.(zip|rar|7z|tar|gz|bz2|xz|tgz|zst|7zip)$/.test(text)) return "archive";
  if (/\.(pdf|docx?|xlsx?|pptx?|txt|epub|csv)$/.test(text)) return "document";
  if (/\.(exe|msi|apk|deb|rpm|pkg|appimage)$/.test(text)) return "package";
  if (/\.(iso|img|dmg|bin|cue)$/.test(text)) return "disc";
  if (text.endsWith(".torrent") || String(task?.url || "").toLowerCase().startsWith("magnet:")) return "torrent";
  return String(task?.kind || "other").toLowerCase();
}

export function filterTasks(tasks, { status = "all", category = "all", query = "" } = {}) {
  const q = String(query || "").trim().toLowerCase();
  return (Array.isArray(tasks) ? tasks : []).filter((t) => {
    if (!matchesStatusFilter(t.status, status)) return false;
    if (category && category !== "all") {
      if (inferCategory(t) !== category) return false;
    }
    if (q) {
      const hay = `${t.title || ""}\n${t.url || ""}\n${t.filename || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

const STATUS_RANK = {
  downloading: 0,
  starting: 1,
  resolving: 2,
  queued: 3,
  pending: 4,
  completed: 5,
  done: 5,
  error: 6,
  cancelled: 7,
};

export function sortTasks(tasks, { key = "created_at", dir = "desc" } = {}) {
  const sign = dir === "asc" ? 1 : -1;
  const copy = [...(Array.isArray(tasks) ? tasks : [])];
  copy.sort((a, b) => {
    let cmp = 0;
    switch (key) {
      case "title":
        cmp = String(a.title || "").localeCompare(String(b.title || ""), "vi");
        break;
      case "size":
        cmp = parseHumanSize(a.size) - parseHumanSize(b.size);
        break;
      case "progress":
        cmp = Number(a.progress || 0) - Number(b.progress || 0);
        break;
      case "speed":
        cmp = parseHumanSize(a.speed) - parseHumanSize(b.speed);
        break;
      case "status": {
        const ra = STATUS_RANK[String(a.status || "").toLowerCase()] ?? 99;
        const rb = STATUS_RANK[String(b.status || "").toLowerCase()] ?? 99;
        cmp = ra - rb;
        break;
      }
      case "created_at":
      default:
        cmp = Number(a.created_at || 0) - Number(b.created_at || 0);
        break;
    }
    if (cmp !== 0) return cmp * sign;
    return String(a.id || "").localeCompare(String(b.id || ""));
  });
  return copy;
}

export function countTaskBuckets(tasks) {
  const counts = {
    all: 0,
    downloading: 0,
    completed: 0,
    error: 0,
    video: 0,
    audio: 0,
    archive: 0,
    document: 0,
    package: 0,
    disc: 0,
    torrent: 0,
    other: 0,
  };
  for (const t of Array.isArray(tasks) ? tasks : []) {
    counts.all++;
    const s = String(t.status || "").toLowerCase();
    if (ACTIVE_STATUSES.has(s)) counts.downloading++;
    else if (DONE_STATUSES.has(s)) counts.completed++;
    else if (FAIL_STATUSES.has(s)) counts.error++;
    const cat = inferCategory(t);
    counts[cat] = (counts[cat] || 0) + 1;
  }
  return counts;
}
