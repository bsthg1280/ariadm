// Modal dialogs: AddDialog, DetailDialog, ConfirmDialog with focus trap & Esc (FR-03, FR-04, FR-05)
import { isActiveStatus } from "../lib/filter.js";
import { clearNode, el, svgIcon } from "../lib/dom.js";
import {
  buildCliCommand,
  extractDirFromPath,
  extractFilenameFromPath,
  formatDateTime,
  validateDownloadUrl,
} from "../lib/format.js";
import { isPlayableStream } from "../lib/streams.js";
import { createPlayControl } from "./play.js";

export function createSegmentedProgress(progress, status) {
  const pct = Math.max(0, Math.min(100, Number(progress || 0)));
  const filledCount = Math.round((pct / 100) * 16);
  const s = String(status || "").toLowerCase();
  const barCls = s === "completed" || s === "done"
    ? "seg-bar is-done"
    : s === "error"
      ? "seg-bar is-error"
      : s === "cancelled"
        ? "seg-bar is-cancelled"
        : "seg-bar";

  const bar = el("div", { className: barCls, "aria-label": `${pct.toFixed(1)}%` });
  for (let i = 0; i < 16; i++) {
    bar.appendChild(el("span", { className: i < filledCount ? "seg-cell filled" : "seg-cell" }));
  }
  return el("div", { className: "seg-progress" },
    bar,
    el("span", { className: "seg-pct", text: `${pct.toFixed(1)}%` })
  );
}

export function createModalManager(modalHost) {
  let prevFocus = null;
  let activeCleanup = null;

  function close() {
    if (activeCleanup) {
      activeCleanup();
      activeCleanup = null;
    }
    clearNode(modalHost);
    modalHost.classList.remove("open");
    modalHost.setAttribute("aria-hidden", "true");
    if (prevFocus && typeof prevFocus.focus === "function") {
      try { prevFocus.focus(); } catch {}
    }
    prevFocus = null;
  }

  function open(dialogEl, initialFocusEl = null) {
    close();
    prevFocus = document.activeElement;
    modalHost.appendChild(dialogEl);
    modalHost.classList.add("open");
    modalHost.setAttribute("aria-hidden", "false");

    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        close();
        return;
      }
      if (e.key === "Tab") {
        const focusables = dialogEl.querySelectorAll(
          'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'
        );
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    const onBackdropClick = (e) => {
      if (e.target === modalHost) close();
    };

    document.addEventListener("keydown", onKeyDown);
    modalHost.addEventListener("click", onBackdropClick);
    activeCleanup = () => {
      document.removeEventListener("keydown", onKeyDown);
      modalHost.removeEventListener("click", onBackdropClick);
    };

    requestAnimationFrame(() => {
      const target = initialFocusEl || dialogEl.querySelector("input, textarea, button");
      if (target && typeof target.focus === "function") target.focus();
    });
  }

  return { open, close, isOpen: () => modalHost.classList.contains("open") };
}

export function openConfirmDialog(modal, {
  title,
  message,
  confirmLabel = "Xác nhận",
  danger = true,
  checkboxLabel = "",
  onConfirm,
}) {
  let checked = false;
  const cancelBtn = el("button", { className: "btn", type: "button", text: "Huỷ bỏ", onClick: () => modal.close() });
  const confirmBtn = el("button", {
    className: danger ? "btn btn-danger" : "btn btn-primary",
    type: "button",
    text: confirmLabel,
  });

  confirmBtn.addEventListener("click", async () => {
    confirmBtn.disabled = true;
    try {
      await onConfirm(checked);
      modal.close();
    } finally {
      confirmBtn.disabled = false;
    }
  });

  const body = el("div", { className: "modal-body" }, el("p", { text: message }));
  if (checkboxLabel) {
    const cb = el("input", { type: "checkbox" });
    cb.addEventListener("change", () => { checked = cb.checked; });
    body.appendChild(el("label", { className: "radio-option" }, cb, el("span", { text: checkboxLabel })));
  }

  const dialog = el("div", {
    className: "modal-dialog",
    role: "dialog",
    "aria-modal": "true",
    "aria-labelledby": "confirm-title",
  },
  el("div", { className: "modal-header" },
    el("h3", { id: "confirm-title", text: title }),
    el("button", { className: "icon-btn", type: "button", "aria-label": "Đóng", onClick: () => modal.close() }, svgIcon("close", 14))
  ),
  body,
  el("div", { className: "modal-footer" }, cancelBtn, confirmBtn));

  // Default focus on "Huỷ bỏ" (FR-04 rule 1)
  modal.open(dialog, cancelBtn);
}

export async function openAddDialog(modal, {
  state,
  initialUrl = "",
  onSubmitSingle,
  onSubmitBatch,
  onOpenSettings,
}) {
  let activeTab = "single";
  let submitting = false;

  let prefillUrl = initialUrl;
  if (!prefillUrl && navigator.clipboard?.readText) {
    try {
      const clip = (await navigator.clipboard.readText()).trim();
      if (validateDownloadUrl(clip).ok) prefillUrl = clip;
    } catch {}
  }

  const defaultDir = state.daemonSettings?.download_dir || "~/Downloads";
  const defaultConn = state.daemonSettings?.connections || 16;

  const urlInput = el("input", { type: "url", placeholder: "https://... hoặc magnet:?xt=...", value: prefillUrl });
  const filenameInput = el("input", { type: "text", placeholder: "Tự động từ URL nếu để trống" });
  const refererInput = el("input", { type: "url", placeholder: "https://..." });
  const connInput = el("input", { type: "number", min: "1", max: "32", value: String(defaultConn) });
  const urlError = el("div", { className: "field-error", hidden: true });
  const magnetWarn = el("div", {
    className: "banner banner-warning",
    hidden: true,
    text: "Lưu ý: link magnet sẽ tải toàn bộ nội dung torrent về thư mục mặc định.",
  });
  const submitError = el("div", { className: "banner banner-error", hidden: true });

  const batchInput = el("textarea", {
    rows: "7",
    placeholder: "Mỗi dòng một URL (bỏ qua dòng trống và dòng bắt đầu bằng #)...",
  });
  const batchRefererInput = el("input", { type: "url", placeholder: "Referer chung (tuỳ chọn)" });

  const syncMagnetBanner = () => {
    const val = urlInput.value.trim().toLowerCase();
    magnetWarn.hidden = !val.startsWith("magnet:");
  };
  urlInput.addEventListener("input", () => {
    urlError.hidden = true;
    submitError.hidden = true;
    syncMagnetBanner();
  });
  syncMagnetBanner();

  const singlePane = el("div", { className: "modal-body" },
    submitError,
    el("div", { className: "field" },
      el("label", { text: "URL tải xuống *" }),
      urlInput,
      urlError
    ),
    magnetWarn,
    el("div", { className: "form-grid" },
      el("div", { className: "field" },
        el("label", { text: "Tên file (tuỳ chọn)" }),
        filenameInput
      ),
      el("div", { className: "field" },
        el("label", { text: "Số kết nối (1–32)" }),
        connInput
      )
    ),
    el("div", { className: "field" },
      el("label", { text: "Referer (tuỳ chọn)" }),
      refererInput
    ),
    el("div", { className: "field" },
      el("label", { text: "Thư mục lưu mặc định" }),
      el("div", { className: "input-row" },
        el("input", { type: "text", value: defaultDir, readOnly: true }),
        el("button", {
          className: "btn btn-sm",
          type: "button",
          onClick: () => {
            modal.close();
            onOpenSettings();
          },
        }, "Đổi trong Cài đặt")
      )
    )
  );

  const batchPane = el("div", { className: "modal-body", hidden: true },
    el("div", { className: "field" },
      el("label", { text: "Danh sách URL (mỗi dòng 1 URL)" }),
      batchInput
    ),
    el("div", { className: "field" },
      el("label", { text: "Referer chung (tuỳ chọn)" }),
      batchRefererInput
    )
  );

  const tabSingleBtn = el("button", { className: "tab-btn active", type: "button", text: "Một URL" });
  const tabBatchBtn = el("button", { className: "tab-btn", type: "button", text: "Nhiều URL" });
  const submitBtn = el("button", { className: "btn btn-primary", type: "button", text: "Tải" });
  const cancelBtn = el("button", { className: "btn", type: "button", text: "Huỷ bỏ", onClick: () => modal.close() });

  const switchTab = (tab) => {
    activeTab = tab;
    tabSingleBtn.classList.toggle("active", tab === "single");
    tabBatchBtn.classList.toggle("active", tab === "batch");
    singlePane.hidden = tab !== "single";
    batchPane.hidden = tab !== "batch";
    submitBtn.textContent = tab === "single" ? "Tải" : "Tải hàng loạt";
  };
  tabSingleBtn.addEventListener("click", () => switchTab("single"));
  tabBatchBtn.addEventListener("click", () => switchTab("batch"));

  const handleSubmit = async () => {
    if (submitting) return;
    submitError.hidden = true;

    if (activeTab === "single") {
      const check = validateDownloadUrl(urlInput.value);
      if (!check.ok) {
        urlError.textContent = check.error;
        urlError.hidden = false;
        urlInput.focus();
        return;
      }
      const conn = Math.max(1, Math.min(32, parseInt(connInput.value, 10) || 16));
      submitting = true;
      submitBtn.disabled = true;
      submitBtn.textContent = "Đang gửi...";
      try {
        await onSubmitSingle({
          url: check.url,
          filename: filenameInput.value.trim(),
          referer: refererInput.value.trim(),
          connections: conn,
        });
        modal.close();
      } catch (err) {
        submitError.textContent = err?.message || "Không thể gửi yêu cầu tải";
        submitError.hidden = false;
      } finally {
        submitting = false;
        submitBtn.disabled = false;
        submitBtn.textContent = "Tải";
      }
      return;
    }

    const lines = batchInput.value
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith("#"));
    if (lines.length === 0) return;

    submitting = true;
    submitBtn.disabled = true;
    submitBtn.textContent = "Đang gửi...";
    try {
      await onSubmitBatch({
        urls: lines,
        referer: batchRefererInput.value.trim(),
        connections: defaultConn,
      });
      modal.close();
    } catch (err) {
      submitError.textContent = err?.message || "Không thể tải hàng loạt";
      submitError.hidden = false;
    } finally {
      submitting = false;
      submitBtn.disabled = false;
      submitBtn.textContent = "Tải hàng loạt";
    }
  };

  submitBtn.addEventListener("click", handleSubmit);
  urlInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      handleSubmit();
    }
  });

  const dialog = el("div", {
    className: "modal-dialog",
    role: "dialog",
    "aria-modal": "true",
    "aria-labelledby": "add-modal-title",
  },
  el("div", { className: "modal-header" },
    el("h3", { id: "add-modal-title", text: "Thêm tải xuống mới" }),
    el("button", { className: "icon-btn", type: "button", "aria-label": "Đóng", onClick: () => modal.close() }, svgIcon("close", 14))
  ),
  el("div", { className: "modal-body", style: "padding-bottom:0" },
    el("div", { className: "tabs-row" }, tabSingleBtn, tabBatchBtn)
  ),
  singlePane,
  batchPane,
  el("div", { className: "modal-footer" }, cancelBtn, submitBtn));

  modal.open(dialog, urlInput);
}

export function openDetailDialog(modal, {
  task,
  state,
  onOpenPath,
  onRetry,
  onCancel,
  onDelete,
  onPlay,
  onStopPlay,
  onCopy,
  onOpenSettings,
}) {
  const active = isActiveStatus(task.status);
  const completed = String(task.status || "").toLowerCase() === "completed";
  const filePath = task.file_path || "";
  const fileName = extractFilenameFromPath(filePath) || task.filename || "--";
  const dirPath = extractDirFromPath(filePath) || state.daemonSettings?.download_dir || "--";
  const hasFile = Boolean(filePath);
  const defaultDir = state.daemonSettings?.download_dir || "";
  const cliCmd = buildCliCommand({ url: task.url, referer: task.referer, filename: task.filename }, defaultDir);

  const playTarget = completed && hasFile ? filePath : task.url;
  const playIsLocal = completed && hasFile;
  const playLabel = playIsLocal ? "Phát file" : "Phát URL";
  const playable = playIsLocal ? true : isPlayableStream({ url: task.url, kind: task.kind });

  const fileWarning = !hasFile
    ? el("div", { className: "field-hint", text: "Chưa có đường dẫn file (hoặc file chưa hoàn tất)." })
    : null;

  const dialog = el("div", {
    className: "modal-dialog",
    role: "dialog",
    "aria-modal": "true",
    "aria-labelledby": "detail-modal-title",
  },
  el("div", { className: "modal-header" },
    el("h3", { id: "detail-modal-title", text: task.title || "Chi tiết tác vụ" }),
    el("button", { className: "icon-btn", type: "button", "aria-label": "Đóng", onClick: () => modal.close() }, svgIcon("close", 14))
  ),
  el("div", { className: "modal-body" },
    el("div", { className: "tag-row" },
      el("span", { className: "tag", text: `ID: ${task.id}` }),
      el("span", { className: "tag", text: `Loại: ${task.kind || "other"}` }),
      el("span", { className: "tag", text: `Engine: ${task.engine || "--"}` }),
      el("span", { className: "tag", text: `Trạng thái: ${task.status}` })
    ),
    el("div", { className: "url-box", text: task.url || "" }),
    createSegmentedProgress(task.progress, task.status),
    el("div", { className: "tag-row" },
      el("span", { className: "tag", text: `Dung lượng: ${task.size || "--"}` }),
      el("span", { className: "tag", text: `Tốc độ: ${task.speed || "--"}` }),
      el("span", { className: "tag", text: `ETA: ${task.eta || "--"}` })
    ),
    el("div", { className: "panel", style: "padding:10px" },
      el("div", { className: "field-hint", text: `Tên file: ${fileName}` }),
      el("div", { className: "field-hint mono", text: `Thư mục: ${dirPath}` }),
      hasFile ? el("div", { className: "url-box", text: filePath }) : null,
      fileWarning,
      el("div", { className: "toolbar-left" },
        el("button", {
          className: "btn btn-sm",
          type: "button",
          disabled: !hasFile,
          title: hasFile ? "Mở file bằng ứng dụng mặc định" : "File không tồn tại",
          onClick: () => onOpenPath(filePath, false),
        }, svgIcon("file", 13), "Mở file"),
        el("button", {
          className: "btn btn-sm",
          type: "button",
          disabled: !hasFile && !state.daemonSettings?.download_dir,
          onClick: () => onOpenPath(hasFile ? filePath : state.daemonSettings.download_dir, hasFile),
        }, svgIcon("folder", 13), "Mở thư mục"),
        el("button", {
          className: "btn btn-sm",
          type: "button",
          disabled: !hasFile,
          onClick: () => onCopy(filePath, "Đã sao chép đường dẫn"),
        }, svgIcon("copy", 13), "Copy đường dẫn"),
        createPlayControl({
          target: playTarget,
          isLocal: playIsLocal,
          title: task.title,
          referer: task.referer || "",
          playable,
          label: playLabel,
          state,
          onPlay,
          onStop: onStopPlay,
          onOpenSettings: () => {
            modal.close();
            onOpenSettings();
          },
        })
      )
    ),
    el("div", { className: "tag-row" },
      el("span", { className: "field-hint", text: `Tạo lúc: ${formatDateTime(task.created_at)}` }),
      el("span", { className: "field-hint", text: `Cập nhật: ${formatDateTime(task.updated_at)}` })
    )
  ),
  el("div", { className: "modal-footer" },
    el("button", {
      className: "btn btn-sm",
      type: "button",
      onClick: () => onCopy(task.url || "", "Đã sao chép URL"),
    }, "Copy URL"),
    el("button", {
      className: "btn btn-sm",
      type: "button",
      onClick: () => onCopy(cliCmd, "Đã sao chép lệnh CLI"),
    }, "Copy CLI"),
    active
      ? el("button", {
          className: "btn btn-danger btn-sm",
          type: "button",
          onClick: async () => { await onCancel(task); modal.close(); },
        }, "Huỷ")
      : null,
    el("button", {
      className: "btn btn-primary btn-sm",
      type: "button",
      disabled: active,
      title: active ? "Không thể tải lại khi tác vụ đang chạy" : "Tải lại thành tác vụ mới",
      onClick: async () => { await onRetry(task); modal.close(); },
    }, "Tải lại"),
    el("button", {
      className: "btn btn-danger btn-sm",
      type: "button",
      onClick: () => {
        modal.close();
        onDelete(task);
      },
    }, "Xoá")
  ));

  modal.open(dialog);
}
