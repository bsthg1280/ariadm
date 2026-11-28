# Nhật ký cập nhật (Changelog) & Ghi chú đa nền tảng

## [2.1.0] — Cập nhật ổn định CLI, Daemon & WebExtension

### Thay đổi chính
- **Định hướng IDM Clone (tải đa dạng mọi loại file)**: Hỗ trợ bắt và tải tăng tốc đa luồng (`aria2c`) cho các định dạng file thông thường: file nén (`.zip`, `.rar`, `.7z`, `.tar`, `.gz`...), tài liệu (`.pdf`, `.docx`, `.xlsx`, `.epub`...), bộ cài đặt (`.exe`, `.msi`, `.apk`, `.deb`, `.pkg`, `.appimage`...), ảnh đĩa (`.iso`, `.dmg`, `.img`...), audio (`.mp3`, `.flac`, `.wav`...), video/media và `.torrent` / `magnet:`. Extension tiếp nhận lượt tải từ trình duyệt (`chrome.downloads.onDeterminingFilename`) kèm cookie/referer/UA chuyển sang daemon và phân loại thư mục (`category_dirs`).
- **WebExtension Client (`extension/`)**: Tích hợp giao diện quản lý trực tiếp vào extension (`app.html`, `popup.html`, `options.html`), đồng bộ danh sách tải và tối ưu event listener UI.
- **Daemon (`daemon/server.py`, `daemon/settings.py`)**:
  - Thực thi giới hạn số tải đồng thời (`max_concurrent`) qua hàng đợi `queued` và đánh thức động khi cập nhật cài đặt.
  - Khóa kiểm tra `Origin` theo Extension ID thực tế (hỗ trợ mở rộng qua `ARIADM_ALLOWED_EXTENSIONS`).
  - Xử lý tín hiệu `SIGTERM` / `SIGINT` sạch sẽ khi thoát.
  - Chuẩn hóa đường dẫn cấu hình/cache (`cli/paths.py`), atomic task store (`cli/task_store.py`), và thống nhất routing tải (`cli/engine_router.py`).
- **CLI & Kiểm thử (`cli/`, `tests/`)**: Hỗ trợ phân giải định dạng tải (`cli/hls.py`), giữ đầy đủ header/cookie khi tải, cùng bộ kiểm thử tự động (`tests/`).

---

## Hướng dẫn Port sang Windows & macOS (Homebrew)

Hiện tại mã nguồn đang tối ưu cho Linux. Phần WebExtension (`extension/`) hoạt động đa nền tảng ngay; phần Python (`cli/`, `daemon/`) cần điều chỉnh các điểm phụ thuộc POSIX sau khi port:

### A. Port & Chạy trên Windows

#### Cách 1: Chạy trực tiếp trên Windows (Native, không cần WSL)

1. **Bỏ kiểm tra `DISPLAY` / `WAYLAND_DISPLAY`** (`daemon/play.py`): Rẽ nhánh `sys.platform == "win32"` để không trả lỗi `422 NO_DISPLAY` trước khi mở trình phát.
2. **Quản lý tiến trình thay cho `os.killpg` / `os.getpgid` / `SIGKILL` / `start_new_session`** (`daemon/server.py`, `daemon/play.py`, `cli/engine_router.py`):
   - Spawn với `creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW` (hoặc `DETACHED_PROCESS` cho player).
   - Dừng toàn bộ cây tiến trình con bằng `proc.terminate()` / `proc.kill()` kết hợp `taskkill /F /T /PID <pid>` hoặc Win32 Job Object.
   - Điều chỉnh `install_signal_handlers` cho `SIGINT` / `SIGBREAK`.
3. **Thay `/proc/<pid>/cmdline` khi dọn orphan** (`daemon/play.py`): Dùng `psutil` hoặc `Get-CimInstance Win32_Process` để đối chiếu tên tiến trình + command line trước khi đóng.
4. **Mở file/thư mục & thông báo** (`daemon/server.py`):
   - `/api/open_path`: thay `xdg-open` bằng `os.startfile(real_path)` hoặc `explorer.exe /select,<real_path>` khi `reveal=True`.
   - Thay `notify-send` bằng Windows Toast (`winotify` / PowerShell) hoặc `chrome.notifications` từ extension.
5. **Allowlist ổ đĩa & chuẩn đường dẫn** (`daemon/settings.py`, `cli/paths.py`):
   - Bổ sung các ổ đĩa Windows (ví dụ `D:\`, `E:\`) vào `allowed_roots()`.
   - Chuyển thư mục cache/config từ kiểu XDG sang `%LOCALAPPDATA%\ariadm` và `%APPDATA%\ariadm`.
   - Thêm file lock bằng `msvcrt.locking` trong `cli/task_store.py` (do Windows không có `fcntl`).
6. **Tìm binary không phụ thuộc `PATH` & UTF-8 Console**:
   - Dò thêm đường dẫn cài đặt mặc định trong `Program Files` / `%LOCALAPPDATA%` cho `brave.exe`, `chrome.exe`, `vlc.exe`, `mpv.exe`, `yt-dlp.exe`, `aria2c.exe`.
   - Ép `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` khi khởi động daemon.
   - Có thể thêm `"key"` cố định trong `extension/manifest.json` để Extension ID không đổi theo đường dẫn trên Windows.
7. **Đóng gói & chạy nền**: Thay `install.sh` bằng `install.ps1` (`winget`/`scoop` + `pip install -e .` để sinh `ariadm.exe`), chạy daemon ẩn console bằng `pythonw.exe` hoặc Task Scheduler.

#### Cách 2: Chạy nhanh trên Windows thông qua WSL2 (giữ nguyên lõi Linux)

Vì WSL2 chạy nhân Linux chuẩn, toàn bộ lõi POSIX (`os.killpg`, `SIGTERM`, `fcntl.flock`, `/proc/<pid>/cmdline`, `install.sh`, `yt-dlp`, `aria2c`, `ffmpeg`) hoạt động trực tiếp mà gần như không phải viết lại:

1. **Kết nối Extension Windows ↔ Daemon WSL2**: WSL2 tự forward `127.0.0.1:8899` ra trình duyệt Windows (Chrome/Brave).
2. **Xử lý Extension ID (`403 forbidden origin`)**: Load `extension/` từ đường dẫn Windows (`\\wsl.localhost\...` hoặc `C:\...`) sẽ sinh ID khác ID trên Linux → đặt `ARIADM_ALLOWED_EXTENSIONS=<extension_id_windows>` khi chạy daemon trong WSL hoặc cố định `"key"` trong `extension/manifest.json`.
3. **Thư mục lưu file Windows**: Các ổ đĩa Windows gắn sẵn tại `/mnt/c`, `/mnt/d` đã nằm trong `allowed_roots()`; có thể lưu vào `~/Downloads` (nhanh nhất trên ext4) hoặc `/mnt/c/Users/<Ten>/Downloads`.
4. **Mở Explorer & chạy trình phát**:
   - `/api/open_path`: trong môi trường WSL (`WSL_DISTRO_NAME`), dùng `wslpath -w` + `explorer.exe /select,<win_path>` thay cho `xdg-open`.
   - Trình phát media có thể chạy trực tiếp trong WSLg (Windows 11 có sẵn `DISPLAY`/`WAYLAND_DISPLAY`), hoặc gọi `mpv.exe`/`vlc.exe` của Windows qua `wslpath -w` để tận dụng tăng tốc phần cứng GPU.
5. **Tự khởi động daemon**: Bật từ terminal WSL hoặc tạo wrapper `.bat` phía Windows gọi `wsl.exe -e python3 ...` cho Native Messaging Host.

### B. Port sang macOS (qua Homebrew)

macOS dùng nền tảng POSIX/Unix nên `killpg`, `SIGTERM`, `start_new_session`, `fcntl.flock`, `chmod` và `install.sh` giữ nguyên được phần lớn; chỉ cần xử lý các điểm đặc thù của macOS + Homebrew:

1. **Bỏ kiểm tra `DISPLAY` / `WAYLAND_DISPLAY` trên `darwin`** (`daemon/play.py`): macOS dùng Cocoa/AppKit, không đặt biến X11/Wayland.
2. **Thay `/proc/<pid>/cmdline`** (`daemon/play.py`): macOS không có `/proc`; fallback sang `ps -p <pid> -o command=` để xác minh process khi `reap_orphan_sessions()`.
3. **Dò đường dẫn Homebrew & `.app` bundle** (`cli/engine_router.py`, `cli/browser_sniffer.py`, `daemon/play.py`):
   - Dịch vụ nền `launchd` (`brew services`) mặc định không có `/opt/homebrew/bin` (Apple Silicon) và `/usr/local/bin` (Intel) trong `PATH` — cần bổ sung vào lookup path cho `yt-dlp`, `aria2c`, `ffmpeg`, `mpv`.
   - Dò ứng dụng `.app` trong `/Applications`: `VLC.app/Contents/MacOS/VLC`, `Brave Browser.app/Contents/MacOS/Brave Browser`, `Google Chrome.app/Contents/MacOS/Google Chrome` (Celluloid chỉ có trên Linux; trên macOS ưu tiên `mpv` → `vlc`).
4. **Mở Finder & thông báo** (`daemon/server.py`):
   - `/api/open_path`: thay `xdg-open` bằng `open` (và `open -R <real_path>` khi `reveal=True`).
   - Thay `notify-send` bằng `osascript -e 'display notification ...'`.
5. **Allowlist ổ đĩa gắn ngoài** (`daemon/settings.py`): Bổ sung `/Volumes` vào `allowed_roots()` khi `sys.platform == "darwin"`.
6. **Phân phối qua Homebrew**:
   - Tạo Formula (`depends_on "python"`, `"yt-dlp"`, `"aria2"`, `"ffmpeg"`, `"mpv"`), thêm khối `service do` để người dùng chạy daemon nền bằng `brew services start` trong user Aqua GUI session.
   - Đặt `"key"` cố định trong `extension/manifest.json` để Extension ID không bị thay đổi khi thư mục `extension/` nằm trong `Cellar` / `pkgshare`.
