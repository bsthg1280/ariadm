#!/usr/bin/env bash
set -e

echo "🚀 Đang cài đặt AriaDM CLI & Daemon..."

INSTALL_DIR="$HOME/.local/bin"
mkdir -p "$INSTALL_DIR"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

chmod +x "$SCRIPT_DIR/cli/ariadm.py"
chmod +x "$SCRIPT_DIR/cli/sniffer_engine.py"
chmod +x "$SCRIPT_DIR/cli/browser_sniffer.py"
chmod +x "$SCRIPT_DIR/cli/ariadm_gui_stub.py"
chmod +x "$SCRIPT_DIR/daemon/server.py"

ln -sf "$SCRIPT_DIR/cli/ariadm.py" "$INSTALL_DIR/ariadm"
# Stub 1 phiên bản cho lệnh cũ để báo migration (sẽ gỡ ở v2.2)
ln -sf "$SCRIPT_DIR/cli/ariadm_gui_stub.py" "$INSTALL_DIR/ariadm-gui"

# Dọn desktop entry GUI cũ nếu tồn tại
DESKTOP_DIR="$HOME/.local/share/applications"
if [ -f "$DESKTOP_DIR/ariadm-gui.desktop" ]; then
  rm -f "$DESKTOP_DIR/ariadm-gui.desktop"
  update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
fi

echo "✅ Cài đặt thành công!"
echo "👉 Dùng CLI: ariadm <URL_video>  (hoặc: ariadm info <URL> --json)"
echo "👉 Khởi động Daemon cho Extension: python3 \"$SCRIPT_DIR/daemon/server.py\""
echo "🌐 Cài đặt Extension (Client GUI duy nhất từ v2.1):"
echo "   1. Mở brave://extensions hoặc chrome://extensions"
echo "   2. Bật Developer mode -> Load unpacked -> chọn: $SCRIPT_DIR/extension"
echo "   3. Cấp quyền tải & cookie; bấm icon AriaDM -> 'Mở AriaDM'"
echo "🌐 Browser engine (Cloudflare/JS): pip install 'playwright' && cài Brave"
echo "   hoặc: pip install -e \"$SCRIPT_DIR[browser]\""
