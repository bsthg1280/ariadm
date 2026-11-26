// AriaDM Mini Popup (FR-09, FR-25, MV3 ES Module, zero innerHTML)
import { createApiClient } from "./lib/api.js";
import { clearNode, el } from "./lib/dom.js";
import { buildCliCommand } from "./lib/format.js";
import { loadPrefs } from "./lib/prefs.js";
import { isPlayableStream } from "./lib/streams.js";

function openManager(route = "") {
  chrome.runtime.sendMessage({ action: "open_manager", route }, () => {
    window.close();
  });
}

function getCookies(url) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ action: "get_cookies", url }, (resp) => {
      if (chrome.runtime.lastError) resolve("");
      else resolve(resp?.cookies || "");
    });
  });
}

function getTabMedia(tabId) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ action: "get_media", tabId }, (resp) => {
      if (chrome.runtime.lastError) resolve([]);
      else resolve(Array.isArray(resp?.media) ? resp.media : []);
    });
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  const container = document.getElementById("media-list");
  const countBadge = document.getElementById("count-badge");
  const daemonDot = document.getElementById("daemon-dot");
  const offlineBar = document.getElementById("offline-bar");

  document.getElementById("btn-open-manager").addEventListener("click", () => openManager(""));
  document.getElementById("btn-add-url").addEventListener("click", () => openManager("#/tasks?add=1"));
  document.getElementById("btn-open-streams").addEventListener("click", () => openManager("#/streams"));

  const prefs = await loadPrefs();
  const api = createApiClient({ getConfig: () => prefs, timeoutMs: 1500 });

  let online = false;
  let hasPlayer = false;
  let defaultDir = "";
  try {
    const [health, cfg] = await Promise.all([
      api.health(),
      api.settings().catch(() => null),
    ]);
    online = true;
    hasPlayer = Array.isArray(health?.players) && health.players.length > 0;
    defaultDir = cfg?.download_dir || "";
    const eng = health?.engines || {};
    const degraded = !eng.aria2c || !eng.ytdlp || !eng.ffmpeg;
    daemonDot.className = degraded ? "status-dot degraded" : "status-dot online";
    daemonDot.title = degraded ? `Daemon thiếu engine (v${health.version})` : `Daemon OK (v${health.version})`;
    offlineBar.hidden = true;
  } catch {
    online = false;
    daemonDot.className = "status-dot offline";
    daemonDot.title = "Daemon offline";
    offlineBar.hidden = false;
  }

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const list = tab && Number.isInteger(tab.id) ? await getTabMedia(tab.id) : [];
  countBadge.textContent = String(list.length);

  clearNode(container);
  if (list.length === 0) {
    container.appendChild(el("div", { className: "empty-state" },
      el("div", { text: "Không tìm thấy media trên trang này." }),
      el("button", {
        className: "btn-primary",
        type: "button",
        onClick: () => openManager("#/tasks?add=1"),
      }, "Dán URL để tải")
    ));
    return;
  }

  for (const item of list.slice(-10).reverse()) {
    const title = item.title || "Tập tin";
    const playable = isPlayableStream(item);
    const cli = buildCliCommand({ url: item.url, referer: item.pageUrl || tab?.url || "", filename: title }, defaultDir);

    const btnPlay = el("button", {
      className: "btn-play",
      type: "button",
      disabled: !online || !hasPlayer || !playable,
      title: !online ? "Daemon offline" : !hasPlayer ? "Chưa cài mpv / Celluloid / VLC" : !playable ? "Không phát được loại file này" : "Phát ngay",
    }, "▶");

    btnPlay.addEventListener("click", async () => {
      btnPlay.disabled = true;
      btnPlay.textContent = "⏳";
      try {
        const cookies = await getCookies(item.url);
        await api.play({
          url: item.url,
          referer: item.pageUrl || tab?.url || "",
          title,
          cookies,
          ua: navigator.userAgent,
        });
        btnPlay.textContent = "✓";
      } catch {
        btnPlay.textContent = "!";
      } finally {
        setTimeout(() => {
          btnPlay.textContent = "▶";
          btnPlay.disabled = !online || !hasPlayer || !playable;
        }, 2000);
      }
    });

    const btnDownload = el("button", {
      className: "btn-primary btn-grow",
      type: "button",
      disabled: !online,
      title: online ? "Tải qua daemon" : "Daemon offline",
    }, "Tải");

    btnDownload.addEventListener("click", async () => {
      btnDownload.disabled = true;
      btnDownload.textContent = "Đang gửi...";
      try {
        const cookies = await getCookies(item.url);
        await api.download({
          url: item.url,
          referer: item.pageUrl || tab?.url || "",
          filename: title,
          cookies,
          ua: navigator.userAgent,
        });
        btnDownload.textContent = "Đã gửi";
      } catch {
        btnDownload.textContent = "Lỗi daemon";
      } finally {
        setTimeout(() => {
          btnDownload.textContent = "Tải";
          btnDownload.disabled = !online;
        }, 2500);
      }
    });

    const btnCli = el("button", { type: "button", title: "Copy lệnh CLI" }, "CLI");
    btnCli.addEventListener("click", async () => {
      await navigator.clipboard.writeText(cli).catch(() => {});
      btnCli.textContent = "✓";
      setTimeout(() => { btnCli.textContent = "CLI"; }, 1500);
    });

    container.appendChild(el("div", { className: "media-card" },
      el("div", { className: "media-title", text: title }),
      el("div", { className: "tags-row" },
        el("span", { className: "tag", text: item.type || "File" }),
        item.resolution && item.resolution !== "--" ? el("span", { className: "tag", text: item.resolution }) : null,
        el("span", { className: "tag", text: item.size || "--" })
      ),
      el("div", { className: "btn-row" }, btnPlay, btnDownload, btnCli)
    ));
  }
});
