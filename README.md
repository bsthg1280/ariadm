# 🚀 AriaDM — Multi-threaded Download Manager (IDM Clone)

<p align="center">
  <b>Trình quản lý và tăng tốc tải xuống đa luồng mã nguồn mở theo phong cách IDM (IDM Clone) cho Linux &amp; Windows Desktop.</b><br>
  <i>Sử dụng sức mạnh từ <code>aria2c</code> (16–32 luồng song song + BitTorrent) kết hợp <code>yt-dlp</code> &amp; <code>ffmpeg</code>.</i>
</p>

---

## 📌 Giới thiệu dự án

**AriaDM** là trình quản lý tải xuống mã nguồn mở dạng **IDM Clone**, giúp bạn bắt link tải từ trình duyệt và tăng tốc tải xuống nhiều loại tệp tin ở tốc độ cao:

- **Tải mọi loại tệp tin:** Hỗ trợ tải file nén (`.zip`, `.rar`, `.7z`, `.tar.gz`...), tài liệu (`.pdf`, `.docx`, `.xlsx`, `.epub`...), bộ cài đặt (`.exe`, `.msi`, `.apk`, `.deb`, `.appimage`...), ảnh đĩa (`.iso`, `.dmg`, `.img`...), âm thanh (`.mp3`, `.flac`, `.wav`...) và video/media phổ biến.
- **Tăng tốc đa luồng:** Chia nhỏ kết nối thông qua `aria2c` (mặc định 16 luồng, mở rộng lên 32 luồng).
- **Tích hợp trình duyệt:** Tự động bắt yêu cầu tải xuống từ trình duyệt (Chrome, Brave, Edge...) và chuyển về trình quản lý cục bộ kèm cookie/referer hợp lệ.
- **Hỗ trợ BitTorrent & Magnet:** Tải trực tiếp tệp `.torrent` và liên kết `magnet:` thông qua `aria2c`.

---

## 🧩 Thành phần chính

### 1. AriaDM CLI (`ariadm`)
Công cụ dòng lệnh gọn nhẹ để tải nhanh từ terminal:

```bash
# Tải tệp hoặc media từ URL:
ariadm "https://example.com/file.zip"

# Tùy chỉnh số luồng, thư mục lưu và tên file:
ariadm "https://example.com/archive.tar.gz" -c 16 -d ~/Downloads -o "archive.tar.gz"

# Tải link Magnet / BitTorrent:
ariadm "magnet:?xt=urn:btih:..."
```

### 2. AriaDM WebExtension (Manifest V3)
Tiện ích mở rộng trình duyệt (Brave, Chrome, Edge...):
- Chặn và tiếp nhận các lượt tải file từ trình duyệt để đẩy sang daemon đa luồng.
- Trình quản lý tác vụ tải xuống tích hợp ngay trên trình duyệt (theo dõi tiến độ, tạm dừng/hủy, phân loại thư mục, mở thư mục lưu).

---

## 📥 Hướng dẫn cài đặt

### Yêu cầu hệ thống (Linux):
- `python3` (>= 3.10)
- `aria2` (`sudo pacman -S aria2` hoặc `sudo apt install aria2`)
- `ffmpeg`
- `yt-dlp`

### Cài đặt nhanh (Linux):
```bash
git clone https://github.com/bsthg1280/ariadm.git
cd ariadm
chmod +x install.sh
./install.sh
```

### Cài đặt trên Windows (Native — không cần WSL/Ubuntu):

#### Cách 1: Dùng bản `.exe` độc lập (không cần cài Python)
1. Tải và giải nén **`AriaDM-2.1.0-win64-sfx.exe`** (hoặc **`AriaDM-2.1.0-win64-exe.zip`**) vào một thư mục cố định (ví dụ `C:\Apps\AriaDM`). Bên trong đã kèm sẵn `ariadm.exe`, `ariadm-daemon.exe`, `ariadm-daemon-bg.exe`, `ariadm-native-host.exe`, `yt-dlp.exe`, `bin\aria2c.exe`, `bin\ffmpeg.exe` và `extension\`.
2. Mở **PowerShell** trong thư mục vừa giải nén và chạy:
   ```powershell
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
   .\install-exe.ps1 -AutoStartTask
   ```
   *(Tự động thêm vào User `PATH`, đăng ký Native Messaging Host `.exe` vào Registry cho Edge/Chrome/Brave/Chromium/Cốc Cốc, thêm Startup và bật daemon nền `127.0.0.1:8899`.)*
3. Mở trình duyệt → bật **Developer mode** → **Load unpacked** → chọn thư mục `extension\`.
4. *(Tùy chọn)* Cài thêm **VLC** / **VLC Redesign** hoặc **mpv** nếu muốn phát media trực tiếp từ extension.

#### Cách 2: Cài từ mã nguồn & tự đóng gói (PowerShell)
```powershell
git clone https://github.com/bsthg1280/ariadm.git
cd ariadm
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\install.ps1 -InstallDeps -AutoStartTask
```
- Đóng gói Python wheel (`.whl`) và gói portable `.zip` vào `dist\`:
  ```powershell
  .\package_win.ps1
  ```
- Đóng gói thành bộ `.exe` độc lập (`dist\AriaDM\`, `.zip` và `.exe` tự giải nén) bằng PyInstaller:
  ```powershell
  .\package_exe.ps1
  ```

### Khởi động & Kiểm tra:
- **Linux/macOS:**
  ```bash
  python3 daemon/server.py
  ariadm doctor
  ```
- **Windows (mở PowerShell mới sau khi cài):**
  ```powershell
  ariadm doctor       # Kiểm tra công cụ & môi trường
  ariadm-daemon       # Chạy daemon kèm log trong terminal
  ariadm-daemon-bg    # Chạy daemon nền ẩn cửa sổ
  ```

### Cài đặt WebExtension vào Trình duyệt:
1. Mở `chrome://extensions/` (hoặc `brave://extensions/`, `edge://extensions/`, `coccoc://extensions/`).
2. Bật **Developer mode** → bấm **Load unpacked** → chọn thư mục `extension/` (Extension ID cố định: `jdihmigdgmpoaehhaigegpnikhccppjn`).

---

## 🍎 Hướng dẫn Port sang macOS (Homebrew)

Hiện tại mã nguồn đã hỗ trợ Linux và Windows Native. Phần WebExtension (`extension/`) hoạt động đa nền tảng ngay trên Chrome/Brave/Edge của macOS; phần Python (`cli/`, `daemon/`) dùng nền tảng POSIX/Unix nên `killpg`, `SIGTERM`, `start_new_session`, `fcntl.flock`, `chmod` và `install.sh` giữ nguyên được phần lớn. Khi port hoàn chỉnh sang macOS + Homebrew cần xử lý thêm các điểm sau:

1. **Bỏ kiểm tra `DISPLAY` / `WAYLAND_DISPLAY` trên `darwin`** (`daemon/play.py`): macOS dùng Cocoa/AppKit nên không đặt biến X11/Wayland (tương tự nhánh `sys.platform == "win32"`).
2. **Xác minh PID khi không có `/proc`** (`cli/compat.py` / `daemon/play.py`): macOS không có `/proc/<pid>/cmdline`; đã có fallback `ps -p <pid> -o command=` trong `cli/compat.py` để kiểm tra khi `reap_orphan_sessions()`.
3. **Dò đường dẫn Homebrew & `.app` bundle** (`cli/compat.py`, `cli/browser_sniffer.py`, `daemon/play.py`):
   - Dịch vụ nền `launchd` (`brew services`) mặc định không có `/opt/homebrew/bin` (Apple Silicon) và `/usr/local/bin` (Intel) trong `PATH` — cần bổ sung vào danh sách lookup cho `yt-dlp`, `aria2c`, `ffmpeg`, `mpv`.
   - Dò ứng dụng `.app` trong `/Applications`: `VLC.app/Contents/MacOS/VLC`, `Brave Browser.app/Contents/MacOS/Brave Browser`, `Google Chrome.app/Contents/MacOS/Google Chrome` (Celluloid chỉ có trên Linux; trên macOS ưu tiên `mpv` → `vlc`).
4. **Mở Finder & thông báo macOS** (`daemon/server.py`, `cli/compat.py`):
   - `/api/open_path` đã hỗ trợ nhánh `sys.platform == "darwin"` dùng `open` (và `open -R <real_path>` khi `reveal=True`).
   - Thay `notify-send` bằng `osascript -e 'display notification "..." with title "AriaDM Downloader"'`.
5. **Allowlist ổ đĩa gắn ngoài** (`daemon/settings.py`): Bổ sung `/Volumes` vào `allowed_roots()` khi `sys.platform == "darwin"`.
6. **Phân phối qua Homebrew**:
   - Tạo Formula (`depends_on "python"`, `"yt-dlp"`, `"aria2"`, `"ffmpeg"`, `"mpv"`), thêm khối `service do` để người dùng chạy daemon nền bằng `brew services start` trong user Aqua GUI session.
   - `extension/manifest.json` đã gắn sẵn `"key"` cố định nên Extension ID (`jdihmigdgmpoaehhaigegpnikhccppjn`) không bị thay đổi khi thư mục `extension/` nằm trong `Cellar` / `pkgshare`.

---

## 📝 Cập nhật & Hỗ trợ đa nền tảng

Xem lịch sử cập nhật và chi tiết ghi chú đa nền tảng tại [`CHANGELOG.md`](CHANGELOG.md).

---

## 📄 Giấy phép (License)
Dự án được phát hành theo giấy phép mã nguồn mở **MIT License**.
