# 🚀 AriaDM — Multi-threaded Download Manager (IDM Clone)

<p align="center">
  <b>Trình quản lý và tăng tốc tải xuống đa luồng mã nguồn mở theo phong cách IDM (IDM Clone) cho Linux Desktop.</b><br>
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

### Cài đặt nhanh:
```bash
git clone https://github.com/bsthg1280/ariadm.git
cd ariadm
chmod +x install.sh
./install.sh
```

### Khởi động Daemon cục bộ:
```bash
python3 daemon/server.py
```

### Cài đặt WebExtension vào Trình duyệt:
1. Mở `chrome://extensions/` (hoặc `brave://extensions/`).
2. Bật **Developer mode** → bấm **Load unpacked** → chọn thư mục `extension/`.

---

## 📝 Cập nhật & Hỗ trợ đa nền tảng

Xem lịch sử cập nhật và ghi chú hướng dẫn port sang **Windows** / **macOS (Homebrew)** tại [`CHANGELOG.md`](CHANGELOG.md).

---

## 📄 Giấy phép (License)
Dự án được phát hành theo giấy phép mã nguồn mở **MIT License**.
