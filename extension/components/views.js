// Views for Grabber (#/streams), Settings (#/settings), About (#/about), Welcome (#/welcome)
import { validateLoopbackBaseUrl } from "../lib/api.js";
import { el, svgIcon } from "../lib/dom.js";
import { buildCliCommand, formatTimeShort } from "../lib/format.js";
import { isPlayableStream, isSubtitleStream, mergeStreamLists } from "../lib/streams.js";
import { createPlayControl, renderPlayerStatusPanel } from "./play.js";

const CATEGORY_LABELS = [
  ["video", "Video"],
  ["audio", "Audio"],
  ["archive", "Nén (Archive)"],
  ["document", "Tài liệu"],
  ["package", "Phần mềm / Gói"],
  ["disc", "Ảnh đĩa (ISO/IMG)"],
  ["other", "Khác"],
];

export function renderStreamsView({
  state,
  onDownloadStream,
  onDownloadSubtitle,
  onSelectSubtitle,
  onCopy,
  onClearStreams,
  onToggleScope,
  onPlay,
  onStopPlay,
  onOpenSettings,
  onRefresh,
}) {
  const scope = state.streamScope || "all";
  const merged = scope === "tab"
    ? mergeStreamLists([], state.swStreams)
    : mergeStreamLists(state.daemonStreams, state.swStreams);
  const subItems = merged.filter((item) => isSubtitleStream(item));
  const mediaItems = merged.filter((item) => !isSubtitleStream(item));
  const online = state.connection === "online" || state.connection === "degraded";
  const defaultDir = state.daemonSettings?.download_dir || "";
  const selectedSubs = state.selectedSubtitles || {};

  const root = el("div", { className: "panel" });
  root.appendChild(el("div", { className: "toolbar" },
    el("div", { className: "toolbar-left" },
      el("h2", { text: `Grabber — Media bắt được (${mediaItems.length})` }),
      el("button", {
        className: scope === "all" ? "btn btn-primary btn-sm" : "btn btn-sm",
        type: "button",
        onClick: () => onToggleScope("all"),
      }, "Tất cả"),
      el("button", {
        className: scope === "tab" ? "btn btn-primary btn-sm" : "btn btn-sm",
        type: "button",
        onClick: () => onToggleScope("tab"),
      }, "Tab hiện tại")
    ),
    el("div", { className: "toolbar-right" },
      el("button", { className: "btn btn-sm", type: "button", onClick: onRefresh }, svgIcon("refresh", 13), "Làm mới"),
      el("button", {
        className: "btn btn-danger btn-sm",
        type: "button",
        disabled: merged.length === 0,
        onClick: onClearStreams,
      }, svgIcon("trash", 13), "Clear streams")
    )
  ));

  if (merged.length === 0) {
    root.appendChild(el("div", { className: "empty-box" },
      el("div", { text: "Chưa bắt được media nào." }),
      el("div", { className: "field-hint", text: "Mở trang video hoặc file tải về; extension sẽ tự động phát hiện và hiển thị tại đây." })
    ));
    return root;
  }

  const grid = el("div", { className: "card-grid" });
  for (const s of mediaItems) {
    const playable = isPlayableStream(s);
    const cli = buildCliCommand({ url: s.url, referer: s.pageUrl, filename: s.title }, defaultDir);
    const matchingSubs = s.pageUrl
      ? subItems.filter((sub) => !sub.pageUrl || sub.pageUrl === s.pageUrl)
      : subItems;
    const hasCustomChoice = Object.prototype.hasOwnProperty.call(selectedSubs, s.url);
    const defaultSubUrl = matchingSubs.length > 0 ? matchingSubs[0].url : "";
    let chosenSubUrl = hasCustomChoice ? selectedSubs[s.url] : defaultSubUrl;
    if (chosenSubUrl && !matchingSubs.some((sub) => sub.url === chosenSubUrl)) {
      chosenSubUrl = defaultSubUrl;
    }

    let subSelect = null;
    if (playable && matchingSubs.length > 0) {
      subSelect = el("select", {
        className: "btn btn-sm",
        style: "max-width: 240px;",
        title: "Chọn phụ đề tải sẵn (.srt) khi phát",
        onChange: () => {
          if (onSelectSubtitle) onSelectSubtitle(s.url, subSelect.value);
        },
      },
      el("option", { value: "", selected: chosenSubUrl === "", text: "Không kèm phụ đề" }),
      ...matchingSubs.map((sub, idx) => {
        const tag = [sub.lang?.toUpperCase(), sub.label || sub.type].filter(Boolean).join(" · ") || `Sub #${idx + 1}`;
        return el("option", { value: sub.url, selected: chosenSubUrl === sub.url, text: `Sub: ${tag}` });
      }));
    }

    const card = el("div", { className: "card" },
      el("div", { className: "card-title", text: s.title || "Stream" }),
      el("div", { className: "tag-row" },
        el("span", { className: "tag", text: s.type || "File" }),
        s.resolution && s.resolution !== "--" ? el("span", { className: "tag", text: s.resolution }) : null,
        el("span", { className: "tag", text: s.size || "--" }),
        el("span", { className: "tag", text: formatTimeShort(s.time) })
      ),
      s.pageUrl ? el("div", { className: "field-hint mono", text: `Nguồn: ${s.pageUrl}` }) : null,
      el("div", { className: "url-box", text: s.url }),
      subSelect ? el("div", { className: "toolbar-left", style: "margin-bottom:6px;" }, subSelect) : null,
      el("div", { className: "toolbar-left" },
        createPlayControl({
          target: s.url,
          isLocal: false,
          title: s.title,
          referer: s.pageUrl || "",
          playable,
          label: "Phát",
          getSubtitleUrl: () => (subSelect ? subSelect.value : ""),
          state,
          onPlay,
          onStop: onStopPlay,
          onOpenSettings,
        }),
        el("button", {
          className: "btn btn-primary btn-sm",
          type: "button",
          disabled: !online,
          title: online ? "Tải bằng daemon" : "Daemon offline",
          onClick: () => onDownloadStream(s),
        }, svgIcon("download", 13), "Tải"),
        el("button", {
          className: "btn btn-sm",
          type: "button",
          onClick: () => onCopy(cli, "Đã sao chép lệnh CLI"),
        }, svgIcon("copy", 13), "Copy CLI"),
        s.pageUrl
          ? el("a", {
              className: "btn btn-sm",
              href: s.pageUrl,
              target: "_blank",
              rel: "noopener noreferrer",
              style: "text-decoration:none",
            }, "Mở trang nguồn")
          : null
      )
    );
    grid.appendChild(card);
  }
  root.appendChild(grid);

  if (subItems.length > 0) {
    root.appendChild(el("h3", { style: "margin-top:16px;", text: `Phụ đề bắt được (${subItems.length})` }));
    const subGrid = el("div", { className: "card-grid" });
    for (const sub of subItems) {
      subGrid.appendChild(el("div", { className: "card" },
        el("div", { className: "card-title", text: sub.label || sub.title || "Phụ đề" }),
        el("div", { className: "tag-row" },
          el("span", { className: "tag", text: sub.type || "Subtitle" }),
          sub.lang ? el("span", { className: "tag", text: sub.lang.toUpperCase() }) : null,
          el("span", { className: "tag", text: sub.size || "--" }),
          el("span", { className: "tag", text: formatTimeShort(sub.time) })
        ),
        sub.pageUrl ? el("div", { className: "field-hint mono", text: `Nguồn: ${sub.pageUrl}` }) : null,
        el("div", { className: "url-box", text: sub.url }),
        el("div", { className: "toolbar-left" },
          el("button", {
            className: "btn btn-primary btn-sm",
            type: "button",
            disabled: !online,
            title: online ? "Tải & chuyển đổi sẵn sang file .srt về máy" : "Daemon offline",
            onClick: () => onDownloadSubtitle && onDownloadSubtitle(sub),
          }, svgIcon("download", 13), "Tải .SRT"),
          el("button", {
            className: "btn btn-sm",
            type: "button",
            onClick: () => onCopy(sub.url, "Đã sao chép URL phụ đề"),
          }, svgIcon("copy", 13), "Copy URL")
        )
      ));
    }
    root.appendChild(subGrid);
  }

  return root;
}

export function renderSettingsView({
  state,
  onSaveConnection,
  onTestHealth,
  onSaveDaemonSettings,
  onSaveUiPrefs,
  onRefreshPlayers,
}) {
  const wrap = el("div", { style: "display:flex;flex-direction:column;gap:14px;" });
  const prefs = state.prefs;
  const daemonCfg = state.daemonSettings;
  const online = state.connection === "online" || state.connection === "degraded";
  const caps = new Set(daemonCfg?.capabilities || state.health?.capabilities || []);
  const canEditDaemon = online && caps.has("settings");

  // 1. Connection group
  const baseUrlInput = el("input", { type: "url", value: prefs.baseUrl, placeholder: "http://127.0.0.1:8899" });
  const baseUrlErr = el("div", { className: "field-error", hidden: true });
  const tokenInput = el("input", { type: "password", value: prefs.token || "", placeholder: "Để trống nếu không bật ARIADM_TOKEN" });
  const toggleTokenBtn = el("button", { className: "btn btn-sm", type: "button", text: "Hiện" });
  toggleTokenBtn.addEventListener("click", () => {
    const isPw = tokenInput.type === "password";
    tokenInput.type = isPw ? "text" : "password";
    toggleTokenBtn.textContent = isPw ? "Ẩn" : "Hiện";
  });

  const testResult = el("div", { className: "field-hint" });
  const connPanel = el("div", { className: "panel" },
    el("h2", { text: "Kết nối Daemon" }),
    el("div", { className: "form-grid" },
      el("div", { className: "field" },
        el("label", { text: "Địa chỉ daemon (chỉ loopback)" }),
        baseUrlInput,
        baseUrlErr
      ),
      el("div", { className: "field" },
        el("label", { text: "Token xác thực (ARIADM_TOKEN)" }),
        el("div", { className: "input-row" }, tokenInput, toggleTokenBtn)
      )
    ),
    testResult,
    el("div", { className: "toolbar-left" },
      el("button", {
        className: "btn btn-primary",
        type: "button",
        onClick: async () => {
          const check = validateLoopbackBaseUrl(baseUrlInput.value);
          if (!check.ok) {
            baseUrlErr.textContent = check.error;
            baseUrlErr.hidden = false;
            return;
          }
          baseUrlErr.hidden = true;
          await onSaveConnection({ baseUrl: check.url, token: tokenInput.value.trim() });
        },
      }, "Lưu kết nối"),
      el("button", {
        className: "btn",
        type: "button",
        onClick: async () => {
          const check = validateLoopbackBaseUrl(baseUrlInput.value);
          if (!check.ok) {
            baseUrlErr.textContent = check.error;
            baseUrlErr.hidden = false;
            return;
          }
          baseUrlErr.hidden = true;
          testResult.textContent = "Đang kiểm tra...";
          const info = await onTestHealth(check.url, tokenInput.value.trim());
          if (info.ok) {
            const eng = info.data.engines || {};
            testResult.textContent = `OK v${info.data.version} · yt-dlp: ${eng.ytdlp || "thiếu"} · aria2c: ${eng.aria2c ? "OK" : "thiếu"} · ffmpeg: ${eng.ffmpeg ? "OK" : "thiếu"}`;
          } else {
            testResult.textContent = `Lỗi kiểm tra: ${info.error}`;
          }
        },
      }, "Kiểm tra")
    )
  );
  wrap.appendChild(connPanel);

  // 2. Downloads group (daemon)
  const dlDirInput = el("input", {
    type: "text",
    value: daemonCfg?.download_dir || "~/Downloads",
    readOnly: !canEditDaemon,
  });
  const dlDirErr = el("div", { className: "field-error", hidden: true });
  const connNumInput = el("input", {
    type: "number",
    min: "1",
    max: "32",
    value: String(daemonCfg?.connections ?? 16),
    disabled: !canEditDaemon,
  });
  const maxConcInput = el("input", {
    type: "number",
    min: "1",
    max: "8",
    value: String(daemonCfg?.max_concurrent ?? 2),
    disabled: !canEditDaemon,
  });
  const notifyCb = el("input", {
    type: "checkbox",
    checked: daemonCfg?.notify ?? true,
    disabled: !canEditDaemon,
  });

  const catInputs = {};
  const catGrid = el("div", { className: "form-grid" });
  if (caps.has("category_dirs")) {
    const existingCats = daemonCfg?.category_dirs || {};
    for (const [k, label] of CATEGORY_LABELS) {
      const inp = el("input", {
        type: "text",
        value: existingCats[k] || "",
        placeholder: `Mặc định (${daemonCfg?.download_dir || "~/Downloads"})`,
        readOnly: !canEditDaemon,
      });
      catInputs[k] = inp;
      catGrid.appendChild(el("div", { className: "field" }, el("label", { text: `Thư mục ${label}` }), inp));
    }
  }

  const dlPanel = el("div", { className: "panel" },
    el("h2", { text: "Tải xuống (Daemon)" }),
    !canEditDaemon
      ? el("div", { className: "field-hint", text: online ? "Daemon không hỗ trợ sửa cài đặt." : "Đang ở chế độ chỉ đọc vì daemon offline." })
      : null,
    el("div", { className: "form-grid" },
      el("div", { className: "field" },
        el("label", { text: "Thư mục lưu mặc định (trong $HOME, /media/$USER, /mnt, /run/media/$USER)" }),
        dlDirInput,
        dlDirErr
      ),
      el("div", { className: "field" },
        el("label", { text: "Số kết nối mặc định (1–32)" }),
        connNumInput
      ),
      el("div", { className: "field" },
        el("label", { text: "Giới hạn tải đồng thời (1–8)" }),
        maxConcInput
      )
    ),
    el("label", { className: "radio-option" }, notifyCb, el("span", { text: "Bật thông báo desktop (notify-send) khi hoàn tất" })),
    caps.has("category_dirs") ? el("details", null,
      el("summary", { style: "cursor:pointer;font-weight:600;color:var(--text-secondary);", text: "Thư mục theo danh mục (tuỳ chọn)" }),
      el("div", { style: "margin-top:10px;" }, catGrid)
    ) : null,
    el("div", { className: "toolbar-left" },
      el("button", {
        className: "btn btn-primary",
        type: "button",
        disabled: !canEditDaemon,
        onClick: async () => {
          dlDirErr.hidden = true;
          const dirVal = dlDirInput.value.trim();
          if (!dirVal || dirVal.includes("..")) {
            dlDirErr.textContent = "Đường dẫn không được trống hoặc chứa '..'";
            dlDirErr.hidden = false;
            return;
          }
          const connVal = parseInt(connNumInput.value, 10);
          const concVal = parseInt(maxConcInput.value, 10);
          if (!Number.isInteger(connVal) || connVal < 1 || connVal > 32) {
            dlDirErr.textContent = "Số kết nối phải từ 1–32";
            dlDirErr.hidden = false;
            return;
          }
          if (!Number.isInteger(concVal) || concVal < 1 || concVal > 8) {
            dlDirErr.textContent = "Giới hạn tải đồng thời phải từ 1–8";
            dlDirErr.hidden = false;
            return;
          }

          let categoryDirsPayload = null;
          if (caps.has("category_dirs")) {
            const catObj = {};
            let hasAny = false;
            for (const [k, inp] of Object.entries(catInputs)) {
              const v = inp.value.trim();
              if (v) {
                catObj[k] = v;
                hasAny = true;
              }
            }
            categoryDirsPayload = hasAny ? catObj : null;
          }

          try {
            await onSaveDaemonSettings({
              download_dir: dirVal,
              connections: connVal,
              max_concurrent: concVal,
              notify: notifyCb.checked,
              ...(caps.has("category_dirs") ? { category_dirs: categoryDirsPayload } : {}),
            });
          } catch (err) {
            dlDirErr.textContent = err?.message || "Lỗi lưu cài đặt";
            dlDirErr.hidden = false;
          }
        },
      }, "Lưu cài đặt tải xuống")
    )
  );
  wrap.appendChild(dlPanel);

  // 3. Playback settings (FR-25.5, FR-26)
  let selectedPlayer = daemonCfg?.player || "auto";
  const maxPlayersInput = el("input", {
    type: "number",
    min: "1",
    max: "5",
    value: String(daemonCfg?.max_players ?? 3),
    disabled: !canEditDaemon,
  });
  const playErr = el("div", { className: "field-error", hidden: true });
  const radioRow = el("div", { className: "radio-group" });
  for (const [val, lbl] of [["auto", "Auto (mpv → Celluloid → VLC)"], ["mpv", "mpv"], ["celluloid", "Celluloid"], ["vlc", "VLC"]]) {
    const r = el("input", {
      type: "radio",
      name: "default-player",
      value: val,
      checked: selectedPlayer === val,
      disabled: !canEditDaemon,
    });
    r.addEventListener("change", () => { if (r.checked) selectedPlayer = val; });
    radioRow.appendChild(el("label", { className: "radio-option" }, r, el("span", { text: lbl })));
  }

  wrap.appendChild(el("div", { className: "panel" },
    el("h2", { text: "Cài đặt Phát media" }),
    el("div", { className: "field" }, el("label", { text: "Trình phát mặc định" }), radioRow),
    el("div", { className: "form-grid" },
      el("div", { className: "field" },
        el("label", { text: "Giới hạn phiên phát đồng thời (1–5)" }),
        maxPlayersInput
      )
    ),
    playErr,
    el("div", { className: "toolbar-left" },
      el("button", {
        className: "btn btn-primary",
        type: "button",
        disabled: !canEditDaemon,
        onClick: async () => {
          playErr.hidden = true;
          const mp = parseInt(maxPlayersInput.value, 10);
          if (!Number.isInteger(mp) || mp < 1 || mp > 5) {
            playErr.textContent = "Giới hạn phiên phát phải từ 1–5";
            playErr.hidden = false;
            return;
          }
          try {
            await onSaveDaemonSettings({ player: selectedPlayer, max_players: mp });
          } catch (err) {
            playErr.textContent = err?.message || "Lỗi lưu cài đặt phát";
            playErr.hidden = false;
          }
        },
      }, "Lưu cài đặt phát")
    )
  ));

  wrap.appendChild(renderPlayerStatusPanel({ state, onRefreshPlayers }));

  // 4. Interface group
  const pollInput = el("input", { type: "number", min: "500", max: "5000", step: "100", value: String(prefs.pollIntervalMs) });
  const toastsCb = el("input", { type: "checkbox", checked: prefs.toasts });
  const keepRouteCb = el("input", { type: "checkbox", checked: prefs.keepLastRoute });
  const uiErr = el("div", { className: "field-error", hidden: true });

  wrap.appendChild(el("div", { className: "panel" },
    el("h2", { text: "Giao diện (Extension)" }),
    el("div", { className: "form-grid" },
      el("div", { className: "field" },
        el("label", { text: "Chu kỳ poll (500–5000 ms)" }),
        pollInput
      ),
      el("div", { className: "field" },
        el("label", { text: "Giao diện màu" }),
        el("input", { type: "text", value: "Dark (mặc định v2.1)", readOnly: true })
      )
    ),
    el("label", { className: "radio-option" }, toastsCb, el("span", { text: "Hiện toast thông báo khi tải xong / lỗi" })),
    el("label", { className: "radio-option" }, keepRouteCb, el("span", { text: "Giữ lại màn hình mở lần cuối" })),
    uiErr,
    el("div", { className: "toolbar-left" },
      el("button", {
        className: "btn btn-primary",
        type: "button",
        onClick: async () => {
          const poll = parseInt(pollInput.value, 10);
          if (!Number.isInteger(poll) || poll < 500 || poll > 5000) {
            uiErr.textContent = "Chu kỳ poll phải từ 500–5000 ms";
            uiErr.hidden = false;
            return;
          }
          uiErr.hidden = true;
          await onSaveUiPrefs({
            pollIntervalMs: poll,
            toasts: toastsCb.checked,
            keepLastRoute: keepRouteCb.checked,
          });
        },
      }, "Lưu giao diện")
    )
  ));

  return wrap;
}

export function renderAboutView({ state, onCopy }) {
  let extVer = "2.1.0";
  try {
    extVer = chrome?.runtime?.getManifest?.()?.version || extVer;
  } catch {}
  const health = state.health || {};
  const sys = state.system || {};
  const engines = health.engines || {};
  const players = state.players || [];
  const mpv = players.find((p) => p.id === "mpv");
  const celluloid = players.find((p) => p.id === "celluloid");
  const vlc = players.find((p) => p.id === "vlc");
  const lastLog = state.lastPlayLog || sys.last_play_log || "--";

  return el("div", { className: "panel" },
    el("h2", { text: "Giới thiệu & Chẩn đoán hệ thống" }),
    el("div", { className: "form-grid" },
      el("div", { className: "card" },
        el("div", { className: "card-title", text: "Phiên bản" }),
        el("div", { className: "field-hint", text: `Extension: v${extVer}` }),
        el("div", { className: "field-hint", text: `Daemon: ${health.version ? `v${health.version} (PID ${health.pid})` : "Offline"}` }),
        el("div", { className: "field-hint", text: `yt-dlp: ${engines.ytdlp || "--"}` }),
        el("div", { className: "field-hint", text: `aria2c: ${engines.aria2c || "--"}` }),
        el("div", { className: "field-hint", text: `ffmpeg: ${engines.ffmpeg || "--"}` }),
        el("div", { className: "field-hint", text: `mpv: ${mpv ? `${mpv.version} (${mpv.path})` : "chưa cài"}` }),
        el("div", { className: "field-hint", text: `Celluloid: ${celluloid ? `${celluloid.version} (${celluloid.path})` : "chưa cài"}` }),
        el("div", { className: "field-hint", text: `VLC: ${vlc ? `${vlc.version} (${vlc.path})` : "chưa cài"}` })
      ),
      el("div", { className: "card" },
        el("div", { className: "card-title", text: "Đường dẫn cấu hình & log" }),
        el("div", { className: "field-hint mono", text: `tasks.json: ${sys.tasks_path || "~/.cache/ariadm/tasks.json"}` }),
        el("div", { className: "field-hint mono", text: `settings.json: ${sys.settings_path || "~/.config/ariadm/settings.json"}` }),
        el("div", { className: "field-hint mono", text: `Log phát gần nhất: ${lastLog || "--"}` })
      )
    ),
    el("div", { className: "toolbar-left" },
      el("button", {
        className: "btn",
        type: "button",
        onClick: () => onCopy("python3 daemon/server.py", "Đã sao chép lệnh khởi động daemon"),
      }, svgIcon("copy", 13), "Copy lệnh khởi động daemon")
    )
  );
}

export function renderWelcomeView({ state, onFinishWelcome, onCopy }) {
  return el("div", { className: "panel" },
    el("h2", { text: "Chào mừng đến với AriaDM v2.1" }),
    el("p", { text: "Từ phiên bản 2.1, toàn bộ giao diện quản lý desktop (ariadm-gui cũ) đã được chuyển trực tiếp vào tiện ích trình duyệt để đồng bộ tức thì với Grabber và hỗ trợ phát ngay bằng mpv/Celluloid/VLC." }),
    el("div", { className: "card" },
      el("div", { className: "card-title", text: "1. Khởi động Daemon cục bộ (cổng 8899)" }),
      el("div", { className: "field-hint", text: "Extension không tự chạy tiến trình nền. Hãy chạy lệnh sau trong terminal (từ thư mục repo):" }),
      el("div", { className: "url-box", text: "python3 daemon/server.py" }),
      el("div", { className: "toolbar-left" },
        el("button", {
          className: "btn btn-sm",
          type: "button",
          onClick: () => onCopy("python3 daemon/server.py", "Đã sao chép lệnh khởi động daemon"),
        }, svgIcon("copy", 13), "Copy lệnh")
      )
    ),
    el("div", { className: "card" },
      el("div", { className: "card-title", text: "2. Thư mục tải mặc định & Quyền" }),
      el("div", { className: "field-hint", text: `Mặc định lưu vào: ${state.daemonSettings?.download_dir || "~/Downloads"}. Bạn có thể đổi trong Cài đặt (nằm trong $HOME, /media, /mnt hoặc /run/media).` })
    ),
    el("div", { className: "toolbar-left" },
      el("button", {
        className: "btn btn-primary",
        type: "button",
        onClick: onFinishWelcome,
      }, "Bắt đầu sử dụng AriaDM")
    )
  );
}
