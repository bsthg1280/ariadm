// PlayButton, PlaySessions view, and PlayerSettings / Diagnostics (FR-25, FR-26)
import { el, svgIcon } from "../lib/dom.js";
import { formatDateTime } from "../lib/format.js";

let splitDropdownListenerBound = false;

function closeOpenSplitDropdowns(exceptWrap = null) {
  if (typeof document === "undefined") return;
  for (const menu of document.querySelectorAll(".split-dropdown:not([hidden])")) {
    const wrap = menu.closest(".split-play");
    if (exceptWrap && wrap === exceptWrap) continue;
    menu.hidden = true;
    const arrow = wrap?.querySelector(".split-play-arrow");
    if (arrow) arrow.setAttribute("aria-expanded", "false");
  }
}

function ensureSplitDropdownListener() {
  if (splitDropdownListenerBound || typeof document === "undefined") return;
  splitDropdownListenerBound = true;
  document.addEventListener("click", (e) => {
    const target = e?.target;
    for (const menu of document.querySelectorAll(".split-dropdown:not([hidden])")) {
      const wrap = menu.closest(".split-play");
      if (wrap && target && typeof wrap.contains === "function" && wrap.contains(target)) {
        continue;
      }
      menu.hidden = true;
      const arrow = wrap?.querySelector(".split-play-arrow");
      if (arrow) arrow.setAttribute("aria-expanded", "false");
    }
  }, { passive: true });
}

export function findMatchingSession(sessions, { url = "", filePath = "" } = {}) {
  if (!Array.isArray(sessions)) return null;
  return sessions.find((s) => {
    if (filePath && s.file_path && s.file_path === filePath) return true;
    if (url && s.url && s.url === url) return true;
    return false;
  }) || null;
}

export function describePlayError(err) {
  const code = err?.code || "";
  if (code === "NO_PLAYER") return "Chưa cài mpv, Celluloid hoặc VLC. Hãy cài đặt trong hệ thống hoặc mở Cài đặt.";
  if (code === "NO_DISPLAY") return "Daemon không thấy DISPLAY/WAYLAND_DISPLAY. Hãy khởi động daemon trong phiên desktop.";
  if (code === "NO_COMBINED_FORMAT") return "VLC không resolve được trang này. Hãy dùng mpv hoặc tải về.";
  if (code === "TOO_MANY_SESSIONS" || err?.status === 409) return "Đã đạt giới hạn trình phát đồng thời.";
  if (code === "PATH_FORBIDDEN") return "File nằm ngoài thư mục cho phép.";
  if (code === "FILE_NOT_FOUND") return "File không còn tồn tại trên đĩa.";
  if (code === "OFFLINE") return "Daemon đang offline.";
  return err?.message || "Không thể phát media";
}

export function createPlayControl({
  target,
  isLocal = false,
  title = "",
  referer = "",
  kind = undefined,
  playable = true,
  label = "Phát",
  getSubtitleUrl = null,
  state,
  onPlay,
  onStop,
  onOpenSettings,
}) {
  const active = findMatchingSession(state.playSessions, {
    url: isLocal ? "" : target,
    filePath: isLocal ? target : "",
  });

  if (active) {
    return el("div", { className: "split-play" },
      el("button", {
        className: "btn btn-success btn-sm",
        type: "button",
        disabled: true,
        title: `Đang phát bằng ${active.player} (PID ${active.pid})`,
      }, svgIcon("play", 13), `Đang phát (${active.player})`),
      el("button", {
        className: "btn btn-danger btn-sm",
        type: "button",
        onClick: (e) => {
          e.stopPropagation();
          onStop(active.id);
        },
      }, svgIcon("stop", 13), "Dừng")
    );
  }

  const players = state.players || [];
  const mpvInfo = players.find((p) => p.id === "mpv");
  const celluloidInfo = players.find((p) => p.id === "celluloid");
  const vlcInfo = players.find((p) => p.id === "vlc");
  const online = state.connection === "online" || state.connection === "degraded";
  const defaultPlayer = state.daemonSettings?.player || "auto";

  if (!playable) {
    return el("button", {
      className: "btn btn-sm",
      type: "button",
      disabled: true,
      title: "Không hỗ trợ phát trực tiếp loại nội dung này",
    }, svgIcon("play", 13), label);
  }

  if (!online) {
    return el("button", {
      className: "btn btn-sm",
      type: "button",
      disabled: true,
      title: "Daemon offline",
    }, svgIcon("play", 13), label);
  }

  if (players.length === 0) {
    return el("div", { className: "split-play" },
      el("button", {
        className: "btn btn-sm",
        type: "button",
        disabled: true,
        title: "Chưa cài mpv / Celluloid / VLC",
      }, svgIcon("play", 13), label),
      el("button", {
        className: "btn btn-sm",
        type: "button",
        title: "Xem hướng dẫn cài mpv / Celluloid / VLC",
        onClick: (e) => {
          e.stopPropagation();
          onOpenSettings();
        },
      }, "Cài player")
    );
  }

  const wrap = el("div", { className: "split-play" });
  const mainBtn = el("button", {
    className: "btn btn-primary btn-sm split-play-main",
    type: "button",
    title: `Phát bằng cài đặt mặc định (${defaultPlayer})`,
  }, svgIcon("play", 13), label);

  const arrowBtn = el("button", {
    className: "btn btn-primary btn-sm split-play-arrow",
    type: "button",
    "aria-label": "Chọn trình phát",
    "aria-expanded": "false",
  }, svgIcon("chevronDown", 13));

  const menu = el("div", { className: "split-dropdown", hidden: true });

  const triggerPlay = async (chosenPlayer) => {
    menu.hidden = true;
    arrowBtn.setAttribute("aria-expanded", "false");
    mainBtn.disabled = true;
    arrowBtn.disabled = true;
    const origText = mainBtn.lastChild.textContent;
    mainBtn.lastChild.textContent = "Đang mở...";
    try {
      const subUrl = typeof getSubtitleUrl === "function" ? (getSubtitleUrl() || "") : (getSubtitleUrl || "");
      await onPlay({
        ...(isLocal ? { file_path: target } : { url: target }),
        referer: isLocal ? "" : referer,
        title,
        kind,
        player: chosenPlayer,
        ...(subUrl && !isLocal ? { subtitle_url: subUrl } : {}),
      });
    } finally {
      mainBtn.disabled = false;
      arrowBtn.disabled = false;
      mainBtn.lastChild.textContent = origText;
    }
  };

  mainBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    triggerPlay(defaultPlayer);
  });

  const autoLabel = mpvInfo ? "mpv" : (celluloidInfo ? "celluloid" : "vlc");
  const opts = [
    {
      label: `Phát (mặc định: ${defaultPlayer})`,
      sub: defaultPlayer === "auto" ? autoLabel : defaultPlayer,
      player: defaultPlayer,
      disabled: false,
      title: "Dùng trình phát mặc định trong Cài đặt",
    },
    {
      label: "Phát bằng mpv",
      sub: mpvInfo ? mpvInfo.version : "chưa cài",
      player: "mpv",
      disabled: !mpvInfo,
      title: mpvInfo ? `mpv ${mpvInfo.version} (${mpvInfo.path})` : "Chưa cài mpv",
    },
    {
      label: "Phát bằng Celluloid",
      sub: celluloidInfo ? celluloidInfo.version : "chưa cài",
      player: "celluloid",
      disabled: !celluloidInfo,
      title: celluloidInfo ? `Celluloid ${celluloidInfo.version} (${celluloidInfo.path})` : "Chưa cài Celluloid",
    },
    {
      label: "Phát bằng VLC",
      sub: vlcInfo ? vlcInfo.version : "chưa cài",
      player: "vlc",
      disabled: !vlcInfo,
      title: vlcInfo ? `VLC ${vlcInfo.version} (${vlcInfo.path})` : "Chưa cài VLC",
    },
  ];

  for (const opt of opts) {
    menu.appendChild(el("button", {
      className: "dropdown-item",
      type: "button",
      disabled: opt.disabled,
      title: opt.title,
      onClick: (e) => {
        e.stopPropagation();
        triggerPlay(opt.player);
      },
    }, el("span", { text: opt.label }), el("span", { className: "muted", text: opt.sub })));
  }

  ensureSplitDropdownListener();

  arrowBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const nextHidden = !menu.hidden;
    if (!nextHidden) {
      closeOpenSplitDropdowns(wrap);
    }
    menu.hidden = nextHidden;
    arrowBtn.setAttribute("aria-expanded", String(!nextHidden));
  });

  wrap.append(mainBtn, arrowBtn, menu);
  return wrap;
}

export function renderPlaySessionsView({ state, onStop, onStopAll, onRefresh }) {
  const sessions = state.playSessions || [];
  const root = el("div", { className: "panel" });

  root.appendChild(el("div", { className: "toolbar" },
    el("div", { className: "toolbar-left" },
      el("h2", { text: `Phiên phát đang chạy (${sessions.length})` })
    ),
    el("div", { className: "toolbar-right" },
      el("button", { className: "btn", type: "button", onClick: onRefresh }, svgIcon("refresh", 14), "Làm mới"),
      sessions.length > 0
        ? el("button", { className: "btn btn-danger", type: "button", onClick: onStopAll }, svgIcon("stop", 14), "Dừng tất cả")
        : null
    )
  ));

  if (sessions.length === 0) {
    root.appendChild(el("div", { className: "empty-box" },
      el("div", { text: "Chưa có phiên mpv/Celluloid/VLC nào đang phát." }),
      el("div", { className: "field-hint", text: "Mở Grabber hoặc Chi tiết task để bấm Phát." })
    ));
    return root;
  }

  const grid = el("div", { className: "card-grid" });
  for (const s of sessions) {
    const target = s.file_path || s.url || "";
    const card = el("div", { className: "card" },
      el("div", { className: "card-title", text: s.title || "AriaDM Media" }),
      el("div", { className: "tag-row" },
        el("span", { className: "tag", text: s.player.toUpperCase() }),
        el("span", { className: "tag mono", text: `PID ${s.pid}` }),
        el("span", { className: "tag", text: s.state || "playing" }),
        el("span", { className: "tag", text: formatDateTime(s.started_at) }),
        ...(s.warnings || []).map((w) => el("span", { className: "tag", text: w }))
      ),
      el("div", { className: "url-box", text: target }),
      s.subtitle_file ? el("div", { className: "field-hint mono", text: `Phụ đề (.srt): ${s.subtitle_file}` }) : null,
      el("div", { className: "toolbar-right" },
        el("button", {
          className: "btn btn-danger btn-sm",
          type: "button",
          onClick: () => onStop(s.id),
        }, svgIcon("stop", 13), "Dừng")
      )
    );
    grid.appendChild(card);
  }
  root.appendChild(grid);
  return root;
}

export function renderPlayerStatusPanel({ state, onRefreshPlayers }) {
  const players = state.players || [];
  const box = el("div", { className: "panel" });
  box.appendChild(el("div", { className: "toolbar" },
    el("h2", { text: "Trình phát media (mpv / Celluloid / VLC)" }),
    el("button", {
      className: "btn btn-sm",
      type: "button",
      onClick: onRefreshPlayers,
    }, svgIcon("refresh", 13), "Dò lại")
  ));

  if (players.length === 0) {
    box.appendChild(el("div", { className: "banner banner-warning" },
      el("span", { text: "Chưa tìm thấy mpv, Celluloid hoặc VLC trên hệ thống." })
    ));
  } else {
    const list = el("div", { className: "form-grid" });
    for (const p of players) {
      list.appendChild(el("div", { className: "card" },
        el("div", { className: "card-title", text: `${p.id.toUpperCase()} — v${p.version || "--"}` }),
        el("div", { className: "url-box", text: p.path }),
        el("div", { className: "tag-row" },
          ...(p.capabilities || []).map((cap) => el("span", { className: "tag", text: cap }))
        )
      ));
    }
    box.appendChild(list);
  }

  box.appendChild(el("div", { className: "field-hint" },
    el("div", { text: "Gợi ý cài đặt nếu thiếu player:" }),
    el("div", { className: "mono", text: "• Arch / Manjaro: sudo pacman -S mpv celluloid vlc" }),
    el("div", { className: "mono", text: "• Debian / Ubuntu: sudo apt install mpv celluloid vlc" }),
    el("div", { className: "mono", text: "• Fedora: sudo dnf install mpv celluloid vlc" })
  ));
  return box;
}
