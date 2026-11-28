// AriaDM v2.1 Client UI Main Application (MV3 ES Module, zero innerHTML)
import { createApiClient, isDefaultDaemonUrl } from "./lib/api.js";
import { clearNode, el, svgIcon } from "./lib/dom.js";
import {
  countTaskBuckets,
  filterTasks,
  isActiveStatus,
  isTerminalStatus,
  sortTasks,
} from "./lib/filter.js";
import { buildCliCommand, formatBytes, formatEta, validateDownloadUrl } from "./lib/format.js";
import { DEFAULT_PREFS, loadPrefs, savePrefs } from "./lib/prefs.js";
import { isPlayableStream } from "./lib/streams.js";
import {
  createModalManager,
  createSegmentedProgress,
  openAddDialog,
  openConfirmDialog,
  openDetailDialog,
} from "./components/dialogs.js";
import { describePlayError, renderPlaySessionsView } from "./components/play.js";
import {
  renderAboutView,
  renderSettingsView,
  renderStreamsView,
  renderWelcomeView,
} from "./components/views.js";

const BACKOFF_STEPS = [2000, 5000, 10000, 30000];
const INITIAL_ROW_LIMIT = 300;

const state = {
  prefs: { ...DEFAULT_PREFS },
  route: "#/tasks",
  routeQuery: new URLSearchParams(),
  connection: "connecting", // connecting | online | degraded | offline | unauthorized
  initialLoading: true,
  apiError: "",
  health: null,
  system: null,
  daemonSettings: null,
  players: [],
  playSessions: [],
  lastPlayLog: "",
  tasks: [],
  daemonStreams: [],
  swStreams: [],
  selectedSubtitles: {},
  streamScope: "all",
  selectedTaskId: null,
  searchQuery: "",
  taskDisplayLimit: INITIAL_ROW_LIMIT,
  backoffIndex: 0,
  prevTaskStatuses: new Map(),
};

const api = createApiClient({ getConfig: () => state.prefs });

// DOM References
const dom = {
  brandIcon: document.getElementById("brand-icon"),
  searchIcon: document.getElementById("search-icon"),
  addIcon: document.getElementById("add-icon"),
  btnSidebarToggle: document.getElementById("btn-sidebar-toggle"),
  btnAddUrl: document.getElementById("btn-add-url"),
  btnSettings: document.getElementById("btn-settings"),
  searchInput: document.getElementById("search-input"),
  healthPill: document.getElementById("health-pill"),
  healthPillText: document.getElementById("health-pill-text"),
  bannerHost: document.getElementById("banner-host"),
  sidebar: document.getElementById("app-sidebar"),
  main: document.getElementById("app-main"),
  statusbar: document.getElementById("app-statusbar"),
  modalHost: document.getElementById("modal-host"),
  contextHost: document.getElementById("context-menu-host"),
  toastStack: document.getElementById("toast-stack"),
};

const modal = createModalManager(dom.modalHost);

// =====================================================================
// TOASTS & CLIPBOARD
// =====================================================================
function showToast(message, kind = "info", durationMs = 3500) {
  if (!state.prefs.toasts && kind === "info") return;
  const toast = el("div", { className: `toast toast-${kind}`, text: message });
  dom.toastStack.appendChild(toast);
  setTimeout(() => {
    toast.remove();
  }, durationMs);
}

async function copyText(text, successMsg = "Đã sao chép") {
  try {
    await navigator.clipboard.writeText(String(text || ""));
    showToast(successMsg, "success");
  } catch {
    showToast("Không thể truy cập clipboard", "error");
  }
}

// =====================================================================
// ROUTER
// =====================================================================
function parseHash(rawHash) {
  const clean = rawHash && rawHash.startsWith("#/") ? rawHash : "#/tasks";
  const qIdx = clean.indexOf("?");
  const route = qIdx >= 0 ? clean.slice(0, qIdx) : clean;
  const query = new URLSearchParams(qIdx >= 0 ? clean.slice(qIdx + 1) : "");
  const validRoutes = new Set(["#/tasks", "#/streams", "#/playing", "#/settings", "#/about", "#/welcome"]);
  return { route: validRoutes.has(route) ? route : "#/tasks", query };
}

function navigate(hash) {
  if (window.location.hash !== hash) {
    window.location.hash = hash;
  } else {
    handleRouteChange();
  }
}

async function handleRouteChange() {
  const { route, query } = parseHash(window.location.hash);
  state.route = route;
  state.routeQuery = query;
  dom.sidebar.classList.remove("open");

  const filterParam = query.get("filter");
  if (filterParam && ["all", "downloading", "completed", "error"].includes(filterParam)) {
    state.prefs = await savePrefs({ filters: { ...state.prefs.filters, status: filterParam } });
  }

  if (state.prefs.keepLastRoute && route !== "#/welcome") {
    state.prefs = await savePrefs({ lastRoute: route });
  }

  renderAll();

  if (query.get("add") === "1") {
    history.replaceState(null, "", "#/tasks");
    openAddModal();
  }
}

// =====================================================================
// SW HELPERS
// =====================================================================
async function fetchSwStreamsForRecentTab() {
  if (typeof chrome === "undefined" || !chrome?.tabs?.query || !chrome?.runtime?.sendMessage) {
    return [];
  }
  try {
    if (state.streamScope === "all") {
      const res = await new Promise((resolve) => {
        chrome.runtime.sendMessage({ action: "get_all_media" }, (resp) => {
          if (chrome.runtime.lastError) resolve({ media: [] });
          else resolve(resp || { media: [] });
        });
      });
      return Array.isArray(res?.media) ? res.media : [];
    }
    const tabs = await chrome.tabs.query({ currentWindow: true });
    const webTabs = tabs.filter((t) => t.url && /^https?:\/\//i.test(t.url));
    if (webTabs.length === 0) return [];
    const chosen = webTabs.find((t) => t.active)
      || webTabs.sort((a, b) => (b.lastAccessed || 0) - (a.lastAccessed || 0))[0];
    const res = await new Promise((resolve) => {
      chrome.runtime.sendMessage({ action: "get_media", tabId: chosen.id }, (resp) => {
        if (chrome.runtime.lastError) resolve({ media: [] });
        else resolve(resp || { media: [] });
      });
    });
    return Array.isArray(res?.media) ? res.media : [];
  } catch {
    return [];
  }
}

async function getCookiesViaSw(url) {
  if (typeof chrome === "undefined" || !chrome?.runtime?.sendMessage) return "";
  try {
    const res = await new Promise((resolve) => {
      chrome.runtime.sendMessage({ action: "get_cookies", url }, (resp) => {
        if (chrome.runtime.lastError) resolve({ cookies: "" });
        else resolve(resp || { cookies: "" });
      });
    });
    return res?.cookies || "";
  } catch {
    return "";
  }
}

// =====================================================================
// DATA FETCHING & POLLING
// =====================================================================
let pollTimer = null;
let pollingInFlight = false;
let systemTickCounter = 0;
let autoStartAttempted = false;

async function ensureDaemonViaSw() {
  if (typeof chrome === "undefined" || !chrome?.runtime?.sendMessage) {
    return { ok: false };
  }
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ action: "ensure_daemon" }, (resp) => {
      if (chrome.runtime.lastError) resolve({ ok: false });
      else resolve(resp && typeof resp === "object" ? resp : { ok: false });
    });
  });
}

function scheduleNextPoll() {
  if (pollTimer) clearTimeout(pollTimer);
  let delay = state.prefs.pollIntervalMs || 1000;
  if (state.connection === "offline") {
    delay = BACKOFF_STEPS[Math.min(state.backoffIndex, BACKOFF_STEPS.length - 1)];
  } else if (state.connection === "unauthorized") {
    delay = 15000;
  } else if (document.hidden) {
    delay = 5000;
  }
  pollTimer = setTimeout(() => {
    pollDaemon().catch(() => {});
  }, delay);
}

async function syncDaemonData() {
  const health = await api.health();
  state.health = health;
  state.apiError = "";
  state.backoffIndex = 0;
  autoStartAttempted = false;

  const engines = health.engines || {};
  const missingEngine = !engines.aria2c || !engines.ytdlp || !engines.ffmpeg;
  const wasOffline = state.connection !== "online" && state.connection !== "degraded";
  state.connection = missingEngine ? "degraded" : "online";

  const [tasksRes, sessRes] = await Promise.all([
    api.tasks(),
    api.playSessions().catch(() => ({ sessions: [] })),
  ]);

  const nextTasks = Array.isArray(tasksRes?.tasks) ? tasksRes.tasks : [];
  for (const t of nextTasks) {
    const prev = state.prevTaskStatuses.get(t.id);
    if (prev && isActiveStatus(prev) && !isActiveStatus(t.status)) {
      if (t.status === "completed") showToast(`Đã tải xong: ${t.title}`, "success");
      else if (t.status === "error") showToast(`Lỗi tải xuống: ${t.title}`, "error");
    }
    state.prevTaskStatuses.set(t.id, t.status);
  }
  state.tasks = nextTasks;
  state.playSessions = Array.isArray(sessRes?.sessions) ? sessRes.sessions : [];
  if (sessRes?.last_log_path) state.lastPlayLog = sessRes.last_log_path;

  // Fetch secondary info on initial connect, every 5 polls, or when on relevant routes
  systemTickCounter++;
  if (wasOffline || systemTickCounter % 5 === 1 || state.route === "#/settings" || state.route === "#/about") {
    const [sysRes, cfgRes, playersRes, streamsRes] = await Promise.all([
      api.system().catch(() => state.system),
      api.settings().catch(() => state.daemonSettings),
      api.players(false).catch(() => ({ players: state.players })),
      api.streams().catch(() => ({ streams: state.daemonStreams })),
    ]);
    state.system = sysRes;
    state.daemonSettings = cfgRes;
    state.players = Array.isArray(playersRes?.players) ? playersRes.players : [];
    state.daemonStreams = Array.isArray(streamsRes?.streams) ? streamsRes.streams : [];
  } else if (state.route === "#/streams") {
    const streamsRes = await api.streams().catch(() => ({ streams: state.daemonStreams }));
    state.daemonStreams = Array.isArray(streamsRes?.streams) ? streamsRes.streams : [];
  }

  if (state.route === "#/streams") {
    state.swStreams = await fetchSwStreamsForRecentTab();
  }
}

async function pollDaemon({ manual = false } = {}) {
  if (pollingInFlight) return;
  pollingInFlight = true;
  try {
    try {
      await syncDaemonData();
    } catch (firstErr) {
      const canAutoStart = isDefaultDaemonUrl(state.prefs.baseUrl)
        && (firstErr?.code === "OFFLINE" || firstErr?.status === 0)
        && (!autoStartAttempted || manual);
      if (!canAutoStart) throw firstErr;
      autoStartAttempted = true;
      const boot = await ensureDaemonViaSw();
      if (!boot?.ok) throw firstErr;
      await syncDaemonData();
    }
  } catch (err) {
    if (err?.status === 401 || err?.code === "UNAUTHORIZED") {
      state.connection = "unauthorized";
      state.apiError = "";
    } else if (err?.status === 404 && !state.health) {
      state.connection = "offline";
      state.apiError = "Daemon trên cổng 8899 là phiên bản cũ (thiếu /api/health). Hãy khởi động lại: python3 daemon/server.py";
      if (!manual) {
        state.backoffIndex = Math.min(state.backoffIndex + 1, BACKOFF_STEPS.length - 1);
      }
    } else if (err?.code === "OFFLINE" || err?.status === 0) {
      state.connection = "offline";
      state.apiError = "";
      if (!manual) {
        state.backoffIndex = Math.min(state.backoffIndex + 1, BACKOFF_STEPS.length - 1);
      }
      if (state.route === "#/streams") {
        state.swStreams = await fetchSwStreamsForRecentTab();
      }
    } else {
      state.apiError = err?.message || "Lỗi kết nối API";
    }
  } finally {
    state.initialLoading = false;
    pollingInFlight = false;
    renderHeaderAndBanners();
    renderSidebar();
    renderStatusBar();
    if (state.route === "#/tasks") {
      renderTasksRoute({ diffOnly: true });
    } else if (state.route === "#/playing" || state.route === "#/streams") {
      renderCurrentRoute();
    }
    scheduleNextPoll();
  }
}

// =====================================================================
// ACTIONS (TASKS, STREAMS, PLAY, SETTINGS)
// =====================================================================
async function openAddModal(initialUrl = "") {
  await openAddDialog(modal, {
    state,
    initialUrl,
    onOpenSettings: () => navigate("#/settings"),
    onSubmitSingle: async ({ url, filename, referer, connections }) => {
      const cookies = await getCookiesViaSw(url);
      await api.download({
        url,
        filename,
        referer,
        connections,
        cookies,
        ua: navigator.userAgent,
      });
      showToast("Đã thêm tải xuống mới", "success");
      await pollDaemon({ manual: true });
    },
    onSubmitBatch: async ({ urls, referer, connections }) => {
      const res = await api.batchDownload({
        urls,
        referer,
        connections,
        ua: navigator.userAgent,
      });
      showToast(`Đã tạo ${res.created ?? res.task_ids?.length ?? 0} tác vụ, bỏ qua ${res.skipped ?? 0}`, "success");
      await pollDaemon({ manual: true });
    },
  });
}

async function handleCancelTask(task) {
  if (!task || !isActiveStatus(task.status)) return;
  const prevStatus = task.status;
  const prevSpeed = task.speed;
  task.status = "cancelled";
  task.speed = "Đã huỷ";
  renderTasksRoute({ diffOnly: true });
  try {
    await api.cancelTask(task.id);
    showToast(`Đã huỷ: ${task.title}`, "info");
    await pollDaemon({ manual: true });
  } catch (err) {
    task.status = prevStatus;
    task.speed = prevSpeed;
    renderTasksRoute({ diffOnly: true });
    showToast(err?.message || "Không thể huỷ tác vụ", "error");
  }
}

async function handleRetryTask(task) {
  if (!task || isActiveStatus(task.status)) return;
  try {
    const cookies = await getCookiesViaSw(task.url);
    await api.download({
      url: task.url,
      referer: task.referer || "",
      filename: task.filename || "",
      cookies,
      ua: navigator.userAgent,
    });
    showToast(`Đã tạo tác vụ tải lại: ${task.title}`, "success");
    await pollDaemon({ manual: true });
  } catch (err) {
    showToast(err?.message || "Không thể tải lại", "error");
  }
}

function handleDeleteTask(task) {
  if (!task) return;
  const hasFile = Boolean(task.file_path);
  openConfirmDialog(modal, {
    title: "Xoá tác vụ",
    message: `Bạn có chắc muốn xoá "${task.title}" khỏi danh sách?`,
    confirmLabel: "Xoá",
    danger: true,
    checkboxLabel: hasFile ? "Xoá luôn file đã tải trên đĩa (nếu nằm trong thư mục cho phép)" : "",
    onConfirm: async (deleteFile) => {
      const prevTasks = [...state.tasks];
      state.tasks = state.tasks.filter((t) => t.id !== task.id);
      if (state.selectedTaskId === task.id) state.selectedTaskId = null;
      renderTasksRoute({ diffOnly: false });
      try {
        await api.deleteTask(task.id, deleteFile);
        showToast("Đã xoá tác vụ", "success");
        await pollDaemon({ manual: true });
      } catch (err) {
        state.tasks = prevTasks;
        renderTasksRoute({ diffOnly: false });
        showToast(err?.status === 409 ? "File nằm ngoài thư mục cho phép (409)" : (err?.message || "Lỗi xoá tác vụ"), "error");
      }
    },
  });
}

function handleStopAll() {
  const active = state.tasks.filter((t) => isActiveStatus(t.status));
  if (active.length === 0) return;
  const runStop = async () => {
    try {
      await Promise.all(active.map((t) => api.cancelTask(t.id)));
      showToast(`Đã gửi lệnh dừng ${active.length} tác vụ`, "info");
      await pollDaemon({ manual: true });
    } catch (err) {
      showToast(err?.message || "Lỗi khi dừng tất cả", "error");
    }
  };
  if (active.length > 1) {
    openConfirmDialog(modal, {
      title: "Dừng tất cả tác vụ",
      message: `Dừng ${active.length} tác vụ đang chạy?`,
      confirmLabel: "Dừng tất cả",
      danger: true,
      onConfirm: runStop,
    });
  } else {
    runStop();
  }
}

function handleClearHistory() {
  const terminalCount = state.tasks.filter((t) => isTerminalStatus(t.status)).length;
  if (terminalCount === 0) return;
  openConfirmDialog(modal, {
    title: "Xoá lịch sử tải",
    message: `Xoá ${terminalCount} tác vụ đã hoàn tất / lỗi / huỷ? Tác vụ đang tải sẽ được giữ nguyên.`,
    confirmLabel: "Xoá lịch sử",
    danger: true,
    onConfirm: async () => {
      try {
        await api.clearTasks(false);
        showToast("Đã xoá lịch sử tải", "success");
        await pollDaemon({ manual: true });
      } catch (err) {
        showToast(err?.message || "Không thể xoá lịch sử", "error");
      }
    },
  });
}

async function handleOpenPath(path, reveal = false) {
  try {
    await api.openPath(path, reveal);
  } catch (err) {
    showToast(err?.message || "Không thể mở đường dẫn", "error");
  }
}

async function handleDownloadSubtitle(sub) {
  if (!sub?.url) return;
  try {
    const cookies = await getCookiesViaSw(sub.url);
    const res = await api.downloadSubtitle({
      url: sub.url,
      title: sub.title || sub.label || "subtitle",
      lang: sub.lang || "",
      referer: sub.pageUrl || "",
      cookies,
      ua: navigator.userAgent,
    });
    showToast(`Đã lưu phụ đề .srt: ${res?.file_path || ""}`, "success", 4500);
  } catch (err) {
    showToast(err?.message || "Không thể tải phụ đề .srt", "error", 5000);
  }
}

async function handlePlay(payload) {
  try {
    const cookies = payload.url ? await getCookiesViaSw(payload.url) : "";
    const res = await api.play({
      ...payload,
      cookies,
      ua: navigator.userAgent,
    });
    if (res.warnings?.includes("SUBTITLE_FETCH_FAILED")) {
      showToast(`Đang phát bằng ${res.player} (không tải được phụ đề đi kèm)`, "warning", 4500);
    } else if (res.warnings?.includes("COOKIE_UNSUPPORTED")) {
      showToast("Đang phát bằng VLC (lưu ý: VLC không hỗ trợ truyền cookie)", "warning", 5000);
    } else if (res.warnings?.includes("DASH_BEST_EFFORT")) {
      showToast("Đang phát DASH bằng VLC (best-effort)", "warning");
    } else if (res.warnings?.includes("PLAYER_FALLBACK")) {
      showToast(`Đã tự chuyển sang ${res.player} do trình phát chọn không khả dụng`, "warning");
    } else if (res.subtitle_file) {
      showToast(`Đang phát bằng ${res.player} (đã kèm phụ đề .srt)`, "success");
    } else {
      showToast(`Đang phát bằng ${res.player}`, "success");
    }
    await pollDaemon({ manual: true });
  } catch (err) {
    showToast(describePlayError(err), "error", 5000);
  }
}

async function handleStopPlay(sessionId) {
  try {
    await api.playStop({ session_id: sessionId });
    showToast("Đã dừng phiên phát", "info");
    await pollDaemon({ manual: true });
  } catch (err) {
    showToast(err?.message || "Không thể dừng phiên phát", "error");
  }
}

async function handleStopAllPlay() {
  try {
    await api.playStop({ all: true });
    showToast("Đã dừng tất cả phiên phát", "info");
    await pollDaemon({ manual: true });
  } catch (err) {
    showToast(err?.message || "Không thể dừng phiên phát", "error");
  }
}

// =====================================================================
// TASK ROW CONTEXT MENU
// =====================================================================
function closeContextMenu() {
  dom.contextHost.hidden = true;
  clearNode(dom.contextHost);
}

function openTaskContextMenu(task, x, y) {
  closeContextMenu();
  const active = isActiveStatus(task.status);
  const completed = String(task.status || "").toLowerCase() === "completed";
  const hasFile = Boolean(task.file_path);
  const cli = buildCliCommand({ url: task.url, referer: task.referer, filename: task.filename }, state.daemonSettings?.download_dir || "");

  const items = [
    { label: "Chi tiết", onClick: () => openTaskDetail(task) },
    {
      label: completed && hasFile ? "Phát file" : "Phát URL",
      disabled: !(completed && hasFile ? true : isPlayableStream({ url: task.url, kind: task.kind })) || state.players.length === 0,
      onClick: () => handlePlay({
        ...(completed && hasFile ? { file_path: task.file_path } : { url: task.url }),
        title: task.title,
        referer: task.referer || "",
      }),
    },
    { label: "Mở file", disabled: !hasFile, onClick: () => handleOpenPath(task.file_path, false) },
    { label: "Mở thư mục", disabled: !hasFile && !state.daemonSettings?.download_dir, onClick: () => handleOpenPath(hasFile ? task.file_path : state.daemonSettings.download_dir, hasFile) },
    { label: "Copy URL", onClick: () => copyText(task.url || "", "Đã sao chép URL") },
    { label: "Copy CLI", onClick: () => copyText(cli, "Đã sao chép lệnh CLI") },
    { label: "Tải lại", disabled: active, onClick: () => handleRetryTask(task) },
    ...(active ? [{ label: "Huỷ", onClick: () => handleCancelTask(task) }] : []),
    { label: "Xoá", onClick: () => handleDeleteTask(task) },
  ];

  for (const item of items) {
    dom.contextHost.appendChild(el("button", {
      className: "dropdown-item",
      type: "button",
      disabled: item.disabled,
      onClick: (e) => {
        e.stopPropagation();
        closeContextMenu();
        item.onClick();
      },
    }, el("span", { text: item.label })));
  }

  dom.contextHost.hidden = false;
  const maxX = Math.max(8, window.innerWidth - 210);
  const maxY = Math.max(8, window.innerHeight - 280);
  dom.contextHost.style.left = `${Math.min(x, maxX)}px`;
  dom.contextHost.style.top = `${Math.min(y, maxY)}px`;
}

document.addEventListener("click", closeContextMenu);

function openTaskDetail(task) {
  openDetailDialog(modal, {
    task,
    state,
    onOpenPath: handleOpenPath,
    onRetry: handleRetryTask,
    onCancel: handleCancelTask,
    onDelete: handleDeleteTask,
    onPlay: handlePlay,
    onStopPlay: handleStopPlay,
    onCopy: copyText,
    onOpenSettings: () => navigate("#/settings"),
  });
}

// =====================================================================
// RENDERING: HEADER, BANNERS, SIDEBAR, STATUSBAR
// =====================================================================
function renderHeaderAndBanners() {
  const pillMap = {
    connecting: ["state-connecting", "Đang kết nối..."],
    online: ["state-online", state.health ? `Online v${state.health.version}` : "Online"],
    degraded: ["state-degraded", "Thiếu engine"],
    offline: ["state-offline", "Offline"],
    unauthorized: ["state-unauthorized", "Sai token (401)"],
  };
  const [cls, text] = pillMap[state.connection] || pillMap.offline;
  dom.healthPill.className = `health-pill ${cls}`;
  dom.healthPillText.textContent = text;

  clearNode(dom.bannerHost);

  if (state.connection === "offline") {
    dom.bannerHost.appendChild(el("div", { className: "banner banner-error" },
      el("span", { text: "Không kết nối được daemon 8899. Dữ liệu hiển thị ở chế độ chỉ đọc." }),
      el("div", { className: "banner-actions" },
        el("button", { className: "btn btn-sm", type: "button", onClick: () => pollDaemon({ manual: true }) }, "Thử lại"),
        el("button", { className: "btn btn-sm", type: "button", onClick: () => navigate("#/settings") }, "Mở Cài đặt"),
        el("button", {
          className: "btn btn-sm",
          type: "button",
          onClick: () => copyText("python3 daemon/server.py", "Đã sao chép lệnh khởi động daemon"),
        }, "Copy lệnh khởi động")
      )
    ));
  } else if (state.connection === "unauthorized") {
    dom.bannerHost.appendChild(el("div", { className: "banner banner-error" },
      el("span", { text: "Daemon yêu cầu token xác thực hợp lệ (HTTP 401)." }),
      el("div", { className: "banner-actions" },
        el("button", { className: "btn btn-sm", type: "button", onClick: () => navigate("#/settings") }, "Mở Cài đặt")
      )
    ));
  } else if (state.connection === "degraded") {
    const eng = state.health?.engines || {};
    const missing = ["aria2c", "ytdlp", "ffmpeg"].filter((k) => !eng[k]);
    dom.bannerHost.appendChild(el("div", { className: "banner banner-warning" },
      el("span", { text: `Thiếu công cụ tải: ${missing.join(", ")}. Một số định dạng có thể không hoạt động.` }),
      el("div", { className: "banner-actions" },
        el("button", { className: "btn btn-sm", type: "button", onClick: () => navigate("#/about") }, "Chi tiết")
      )
    ));
  }

  if (state.apiError) {
    dom.bannerHost.appendChild(el("div", { className: "banner banner-error" },
      el("span", { text: `Lỗi API: ${state.apiError}` }),
      el("button", { className: "btn btn-sm", type: "button", onClick: () => pollDaemon({ manual: true }) }, "Thử lại")
    ));
  }
}

function renderSidebar() {
  clearNode(dom.sidebar);
  const counts = countTaskBuckets(state.tasks);
  const curStatus = state.prefs.filters?.status || "all";
  const curCat = state.prefs.filters?.category || "all";

  const makeFilterBtn = (label, badge, active, onClick) => el("button", {
    className: active ? "nav-item active" : "nav-item",
    type: "button",
    onClick,
  }, el("span", { text: label }), badge !== null ? el("span", { className: "nav-badge", text: String(badge) }) : null);

  const statusGroup = el("div", null, el("div", { className: "nav-group-title", text: "Trạng thái" }));
  for (const [k, label] of [["all", "Tất cả"], ["downloading", "Đang tải"], ["completed", "Hoàn thành"], ["error", "Lỗi / Đã huỷ"]]) {
    statusGroup.appendChild(makeFilterBtn(
      label,
      counts[k],
      state.route === "#/tasks" && curStatus === k,
      async () => {
        state.prefs = await savePrefs({ filters: { ...state.prefs.filters, status: k } });
        navigate("#/tasks");
      }
    ));
  }

  const catGroup = el("div", null, el("div", { className: "nav-group-title", text: "Danh mục" }));
  for (const [k, label] of [
    ["all", "Mọi loại"],
    ["video", "Video"],
    ["audio", "Audio"],
    ["archive", "Nén"],
    ["document", "Tài liệu"],
    ["package", "Phần mềm"],
    ["disc", "Đĩa"],
    ["torrent", "Torrent"],
    ["other", "Khác"],
  ]) {
    catGroup.appendChild(makeFilterBtn(
      label,
      k === "all" ? null : counts[k],
      state.route === "#/tasks" && curCat === k,
      async () => {
        state.prefs = await savePrefs({ filters: { ...state.prefs.filters, category: k } });
        navigate("#/tasks");
      }
    ));
  }

  const navGroup = el("div", null, el("div", { className: "nav-group-title", text: "Chức năng" }));
  navGroup.appendChild(makeFilterBtn("Grabber (Streams)", state.daemonStreams.length || null, state.route === "#/streams", () => navigate("#/streams")));
  navGroup.appendChild(makeFilterBtn("Phát media", state.playSessions.length || null, state.route === "#/playing", () => navigate("#/playing")));
  navGroup.appendChild(makeFilterBtn("Cài đặt", null, state.route === "#/settings", () => navigate("#/settings")));
  navGroup.appendChild(makeFilterBtn("Giới thiệu", null, state.route === "#/about", () => navigate("#/about")));

  dom.sidebar.append(statusGroup, catGroup, navGroup);
}

function renderStatusBar() {
  clearNode(dom.statusbar);
  const activeCount = state.tasks.filter((t) => isActiveStatus(t.status)).length;
  const freeDisk = state.system?.disk?.free ? formatBytes(state.system.disk.free) : "--";
  const dir = state.daemonSettings?.download_dir || state.system?.download_dir || "~/Downloads";

  dom.statusbar.append(
    el("span", { text: `${activeCount} đang tải · ${state.tasks.length} tác vụ · ${state.playSessions.length} đang phát` }),
    el("span", { className: "mono", text: `Trống: ${freeDisk} (${dir}) · ${state.connection === "online" ? "daemon OK" : state.connection}` })
  );
}

// =====================================================================
// TASK TABLE (DIFF-BASED RENDERING, NO FLICKER)
// =====================================================================
let taskViewRefs = null; // { tbody, rowMap: Map<id, tr>, footerWrap, ... }

function kindIconName(kind) {
  if (kind === "video") return "video";
  if (kind === "audio") return "audio";
  if (kind === "archive") return "archive";
  return "file";
}

function createTaskRow(task) {
  const tr = el("tr", { className: "task-row", dataset: { id: task.id } });
  const radio = el("input", { type: "radio", name: "selected-task", "aria-label": `Chọn ${task.title}` });
  const iconWrap = el("span", { style: "display:inline-flex;color:var(--text-secondary)" });
  const titleSpan = el("span", { className: "task-title-text" });
  const sizeTd = el("td", { className: "mono" });
  const progTd = el("td");
  const speedTd = el("td", { className: "mono" });
  const etaTd = el("td", { className: "mono" });
  const statusBadge = el("span", { className: "status-badge" });
  const statusTd = el("td", null, statusBadge);
  const moreBtn = el("button", { className: "icon-btn", type: "button", "aria-label": "Hành động" }, svgIcon("more", 14));

  tr.append(
    el("td", null, radio),
    el("td", null, el("div", { className: "task-name-cell" }, iconWrap, titleSpan)),
    sizeTd,
    progTd,
    speedTd,
    etaTd,
    statusTd,
    el("td", null, moreBtn)
  );

  tr._refs = { radio, iconWrap, titleSpan, sizeTd, progTd, speedTd, etaTd, statusBadge, moreBtn, lastSig: "" };

  tr.addEventListener("click", () => {
    state.selectedTaskId = task.id;
    syncSelectedRows();
    updateToolbarButtons();
  });
  tr.addEventListener("dblclick", () => {
    const latest = state.tasks.find((t) => t.id === task.id) || task;
    openTaskDetail(latest);
  });
  tr.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    state.selectedTaskId = task.id;
    syncSelectedRows();
    const latest = state.tasks.find((t) => t.id === task.id) || task;
    openTaskContextMenu(latest, e.clientX, e.clientY);
  });
  moreBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    state.selectedTaskId = task.id;
    syncSelectedRows();
    const rect = moreBtn.getBoundingClientRect();
    const latest = state.tasks.find((t) => t.id === task.id) || task;
    openTaskContextMenu(latest, rect.left - 140, rect.bottom + 4);
  });

  updateTaskRow(tr, task);
  return tr;
}

function updateTaskRow(tr, task) {
  const r = tr._refs;
  const sig = `${task.title}|${task.size}|${task.progress}|${task.speed}|${task.eta}|${task.status}|${task.kind}|${task.url}`;
  const isSel = state.selectedTaskId === task.id;
  tr.classList.toggle("selected", isSel);
  r.radio.checked = isSel;

  if (r.lastSig === sig) return;
  r.lastSig = sig;

  clearNode(r.iconWrap);
  r.iconWrap.appendChild(svgIcon(kindIconName(task.kind), 15));
  r.titleSpan.textContent = task.title || "Download";
  r.titleSpan.title = `${task.title || ""}\n${task.url || ""}`;
  r.sizeTd.textContent = task.size || "--";
  clearNode(r.progTd);
  r.progTd.appendChild(createSegmentedProgress(task.progress, task.status));
  r.speedTd.textContent = task.speed || "--";
  r.etaTd.textContent = formatEta(task.eta);
  r.statusBadge.className = `status-badge status-${String(task.status || "pending").toLowerCase()}`;
  r.statusBadge.textContent = task.status || "pending";
}

function syncSelectedRows() {
  if (!taskViewRefs) return;
  for (const [id, tr] of taskViewRefs.rowMap.entries()) {
    const sel = state.selectedTaskId === id;
    tr.classList.toggle("selected", sel);
    tr._refs.radio.checked = sel;
  }
}

function updateToolbarButtons() {
  if (!taskViewRefs) return;
  const selTask = state.tasks.find((t) => t.id === state.selectedTaskId);
  const online = state.connection === "online" || state.connection === "degraded";
  taskViewRefs.btnCancel.disabled = !online || !selTask || !isActiveStatus(selTask.status);
  taskViewRefs.btnRetry.disabled = !online || !selTask || isActiveStatus(selTask.status);
  taskViewRefs.btnRetry.title = selTask && isActiveStatus(selTask.status) ? "Không thể tải lại khi tác vụ đang chạy" : "Tải lại";
  taskViewRefs.btnDelete.disabled = !online || !selTask;
  taskViewRefs.btnStopAll.disabled = !online || !state.tasks.some((t) => isActiveStatus(t.status));
  taskViewRefs.btnClearHistory.disabled = !online || !state.tasks.some((t) => isTerminalStatus(t.status));
}

function renderTasksRoute({ diffOnly = false } = {}) {
  const filtered = sortTasks(
    filterTasks(state.tasks, {
      status: state.prefs.filters?.status || "all",
      category: state.prefs.filters?.category || "all",
      query: state.searchQuery,
    }),
    state.prefs.sort
  );

  if (!diffOnly || !taskViewRefs || !dom.main.contains(taskViewRefs.root)) {
    clearNode(dom.main);
    const btnCancel = el("button", { className: "btn btn-sm", type: "button", onClick: () => handleCancelTask(state.tasks.find((t) => t.id === state.selectedTaskId)) }, "Huỷ");
    const btnRetry = el("button", { className: "btn btn-sm", type: "button", onClick: () => handleRetryTask(state.tasks.find((t) => t.id === state.selectedTaskId)) }, "Tải lại");
    const btnDelete = el("button", { className: "btn btn-danger btn-sm", type: "button", onClick: () => handleDeleteTask(state.tasks.find((t) => t.id === state.selectedTaskId)) }, svgIcon("trash", 13), "Xoá");
    const btnStopAll = el("button", { className: "btn btn-sm", type: "button", onClick: handleStopAll }, svgIcon("stop", 13), "Dừng tất cả");
    const btnClearHistory = el("button", { className: "btn btn-sm", type: "button", onClick: handleClearHistory }, "Clear history");
    const btnRefresh = el("button", { className: "btn btn-sm", type: "button", onClick: () => pollDaemon({ manual: true }) }, svgIcon("refresh", 13), "Làm mới");

    const toolbar = el("div", { className: "toolbar" },
      el("div", { className: "toolbar-left" }, btnCancel, btnRetry, btnDelete, btnStopAll, btnClearHistory),
      el("div", { className: "toolbar-right" }, btnRefresh)
    );

    const tbody = el("tbody");
    const theadRow = el("tr", null, el("th", { style: "width:34px" }));
    const cols = [
      ["title", "Tên"],
      ["size", "Dung lượng"],
      ["progress", "Tiến trình"],
      ["speed", "Tốc độ"],
      ["eta", "ETA", false],
      ["status", "Trạng thái"],
      ["created_at", "Hành động", false],
    ];
    for (const [key, label, sortable = true] of cols) {
      if (!sortable) {
        theadRow.appendChild(el("th", { text: label }));
      } else {
        const isCurrent = state.prefs.sort?.key === key;
        const arrow = isCurrent ? (state.prefs.sort.dir === "asc" ? " ▲" : " ▼") : "";
        theadRow.appendChild(el("th", null,
          el("button", {
            className: "th-sort",
            type: "button",
            onClick: async () => {
              const cur = state.prefs.sort || { key: "created_at", dir: "desc" };
              const nextDir = cur.key === key && cur.dir === "desc" ? "asc" : "desc";
              state.prefs = await savePrefs({ sort: { key, dir: nextDir } });
              renderTasksRoute({ diffOnly: false });
            },
          }, `${label}${arrow}`)
        ));
      }
    }

    const tableWrap = el("div", { className: "table-wrap" },
      el("table", { className: "task-table" }, el("thead", null, theadRow), tbody)
    );
    const bodyHost = el("div");
    const footerWrap = el("div", { className: "toolbar-left" });
    const root = el("div", { style: "display:flex;flex-direction:column;gap:12px;" }, toolbar, bodyHost, footerWrap);

    dom.main.appendChild(root);
    taskViewRefs = {
      root,
      bodyHost,
      tableWrap,
      tbody,
      footerWrap,
      rowMap: new Map(),
      btnCancel,
      btnRetry,
      btnDelete,
      btnStopAll,
      btnClearHistory,
    };
  }

  updateToolbarButtons();
  const refs = taskViewRefs;
  clearNode(refs.footerWrap);

  if (state.initialLoading) {
    clearNode(refs.bodyHost);
    refs.rowMap.clear();
    clearNode(refs.tbody);
    refs.bodyHost.appendChild(el("div", { className: "panel" },
      el("div", { className: "skeleton-row" }),
      el("div", { className: "skeleton-row" }),
      el("div", { className: "skeleton-row" })
    ));
    return;
  }

  if (filtered.length === 0) {
    clearNode(refs.bodyHost);
    refs.rowMap.clear();
    clearNode(refs.tbody);
    const online = state.connection === "online" || state.connection === "degraded";
    refs.bodyHost.appendChild(el("div", { className: "empty-box" },
      el("div", { text: state.tasks.length === 0 ? "Chưa có lượt tải nào." : "Không có tác vụ nào khớp bộ lọc hiện tại." }),
      online ? el("button", { className: "btn btn-primary", type: "button", onClick: () => openAddModal() }, "Thêm URL") : null
    ));
    return;
  }

  if (!refs.bodyHost.contains(refs.tableWrap)) {
    clearNode(refs.bodyHost);
    refs.bodyHost.appendChild(refs.tableWrap);
  }

  const visible = filtered.slice(0, state.taskDisplayLimit);
  const visibleIds = new Set(visible.map((t) => t.id));

  for (const [id, tr] of refs.rowMap.entries()) {
    if (!visibleIds.has(id)) {
      tr.remove();
      refs.rowMap.delete(id);
    }
  }

  let cursor = refs.tbody.firstChild;
  for (const task of visible) {
    let tr = refs.rowMap.get(task.id);
    if (!tr) {
      tr = createTaskRow(task);
      refs.rowMap.set(task.id, tr);
    } else {
      updateTaskRow(tr, task);
    }
    if (tr !== cursor) {
      refs.tbody.insertBefore(tr, cursor);
    } else {
      cursor = cursor.nextSibling;
    }
  }

  if (filtered.length > state.taskDisplayLimit) {
    refs.footerWrap.appendChild(el("button", {
      className: "btn btn-sm",
      type: "button",
      onClick: () => {
        state.taskDisplayLimit += INITIAL_ROW_LIMIT;
        renderTasksRoute({ diffOnly: true });
      },
    }, `Hiện thêm (${filtered.length - state.taskDisplayLimit} tác vụ còn lại)`));
  }
}

// =====================================================================
// ROUTE RENDER DISPATCH
// =====================================================================
function renderCurrentRoute() {
  if (state.route === "#/tasks") {
    renderTasksRoute({ diffOnly: false });
    return;
  }

  taskViewRefs = null;
  clearNode(dom.main);

  if (state.route === "#/streams") {
    dom.main.appendChild(renderStreamsView({
      state,
      onToggleScope: (scope) => {
        state.streamScope = scope;
        renderCurrentRoute();
      },
      onRefresh: async () => {
        state.swStreams = await fetchSwStreamsForRecentTab();
        await pollDaemon({ manual: true });
        renderCurrentRoute();
      },
      onDownloadStream: async (stream) => {
        try {
          const cookies = await getCookiesViaSw(stream.url);
          await api.download({
            url: stream.url,
            referer: stream.pageUrl || "",
            filename: stream.title || "",
            cookies,
            ua: navigator.userAgent,
          });
          showToast(`Đã gửi tải: ${stream.title}`, "success");
          await pollDaemon({ manual: true });
        } catch (err) {
          showToast(err?.message || "Không thể tải stream", "error");
        }
      },
      onDownloadSubtitle: handleDownloadSubtitle,
      onSelectSubtitle: (streamUrl, subUrl) => {
        state.selectedSubtitles[streamUrl] = subUrl;
      },
      onCopy: copyText,
      onClearStreams: () => {
        openConfirmDialog(modal, {
          title: "Xoá danh sách stream",
          message: "Xoá toàn bộ media đã bắt trên daemon và extension?",
          confirmLabel: "Xoá",
          danger: true,
          onConfirm: async () => {
            await api.clearStreams().catch(() => {});
            if (typeof chrome !== "undefined" && chrome?.runtime?.sendMessage) {
              await new Promise((resolve) => {
                chrome.runtime.sendMessage({ action: "clear_streams" }, () => resolve());
              });
            }
            state.daemonStreams = [];
            state.swStreams = [];
            showToast("Đã xoá danh sách stream", "info");
            renderCurrentRoute();
          },
        });
      },
      onPlay: handlePlay,
      onStopPlay: handleStopPlay,
      onOpenSettings: () => navigate("#/settings"),
    }));
    return;
  }

  if (state.route === "#/playing") {
    dom.main.appendChild(renderPlaySessionsView({
      state,
      onStop: handleStopPlay,
      onStopAll: handleStopAllPlay,
      onRefresh: () => pollDaemon({ manual: true }),
    }));
    return;
  }

  if (state.route === "#/settings") {
    dom.main.appendChild(renderSettingsView({
      state,
      onSaveConnection: async ({ baseUrl, token }) => {
        state.prefs = await savePrefs({ baseUrl, token });
        showToast("Đã lưu cấu hình kết nối", "success");
        await pollDaemon({ manual: true });
      },
      onTestHealth: async (testUrl, testToken) => {
        const probe = createApiClient({ getConfig: () => ({ baseUrl: testUrl, token: testToken }) });
        try {
          const data = await probe.health();
          return { ok: true, data };
        } catch (err) {
          return { ok: false, error: err?.message || "Không kết nối được" };
        }
      },
      onSaveDaemonSettings: async (partial) => {
        const updated = await api.saveSettings(partial);
        state.daemonSettings = updated;
        showToast("Đã lưu cài đặt daemon", "success");
        await pollDaemon({ manual: true });
        renderCurrentRoute();
      },
      onSaveUiPrefs: async (partial) => {
        state.prefs = await savePrefs(partial);
        showToast("Đã lưu cài đặt giao diện", "success");
        scheduleNextPoll();
      },
      onRefreshPlayers: async () => {
        try {
          const res = await api.players(true);
          state.players = res?.players || [];
          showToast(`Đã dò xong (${state.players.length} trình phát)`, "info");
          renderCurrentRoute();
        } catch (err) {
          showToast(err?.message || "Không thể dò trình phát", "error");
        }
      },
    }));
    return;
  }

  if (state.route === "#/about") {
    dom.main.appendChild(renderAboutView({ state, onCopy: copyText }));
    return;
  }

  if (state.route === "#/welcome") {
    dom.main.appendChild(renderWelcomeView({
      state,
      onCopy: copyText,
      onFinishWelcome: async () => {
        state.prefs = await savePrefs({ welcomeShown: true });
        navigate("#/tasks");
      },
    }));
  }
}

function renderAll() {
  renderHeaderAndBanners();
  renderSidebar();
  renderCurrentRoute();
  renderStatusBar();
}

// =====================================================================
// INIT, EVENTS, SHORTCUTS, DRAG & DROP
// =====================================================================
async function init() {
  dom.brandIcon.appendChild(svgIcon("bolt", 16));
  dom.searchIcon.appendChild(svgIcon("search", 15));
  dom.addIcon.appendChild(svgIcon("plus", 14));
  dom.btnSidebarToggle.appendChild(svgIcon("menu", 16));
  dom.btnSettings.appendChild(svgIcon("settings", 16));

  dom.btnSidebarToggle.addEventListener("click", () => dom.sidebar.classList.toggle("open"));
  dom.btnAddUrl.addEventListener("click", () => openAddModal());
  dom.btnSettings.addEventListener("click", () => navigate("#/settings"));

  let searchTimer = null;
  dom.searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.searchQuery = dom.searchInput.value;
      if (state.route === "#/tasks") {
        renderTasksRoute({ diffOnly: false });
      }
    }, 200);
  });

  document.addEventListener("keydown", (e) => {
    const inInput = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "n") {
      e.preventDefault();
      openAddModal();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
      e.preventDefault();
      dom.searchInput.focus();
      dom.searchInput.select();
    } else if (e.key === "F5") {
      e.preventDefault();
      pollDaemon({ manual: true });
    } else if (e.key === "Delete" && !inInput && !modal.isOpen() && state.route === "#/tasks" && state.selectedTaskId) {
      const t = state.tasks.find((x) => x.id === state.selectedTaskId);
      if (t) handleDeleteTask(t);
    }
  });

  // Drag & drop URL / .torrent (FR-03)
  dom.main.addEventListener("dragover", (e) => {
    e.preventDefault();
  });
  dom.main.addEventListener("drop", (e) => {
    e.preventDefault();
    const files = Array.from(e.dataTransfer?.files || []);
    if (files.some((f) => f.name.toLowerCase().endsWith(".torrent"))) {
      showToast("Chưa hỗ trợ kéo thả file .torrent trong v1; hãy dùng link magnet hoặc CLI.", "warning", 5000);
      return;
    }
    const text = (e.dataTransfer?.getData("text/uri-list") || e.dataTransfer?.getData("text/plain") || "").trim();
    if (text && validateDownloadUrl(text).ok) {
      openAddModal(text);
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pollDaemon({ manual: true });
    else scheduleNextPoll();
  });

  window.addEventListener("hashchange", handleRouteChange);

  state.prefs = await loadPrefs();
  if (!window.location.hash) {
    const initial = state.prefs.keepLastRoute ? state.prefs.lastRoute : "#/tasks";
    window.location.hash = initial;
  }

  await handleRouteChange();
  await pollDaemon({ manual: true });
}

init();
