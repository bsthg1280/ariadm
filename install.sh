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
chmod +x "$SCRIPT_DIR/daemon/native_host.py"

ln -sf "$SCRIPT_DIR/cli/ariadm.py" "$INSTALL_DIR/ariadm"
# Stub 1 phiên bản cho lệnh cũ để báo migration (sẽ gỡ ở v2.2)
ln -sf "$SCRIPT_DIR/cli/ariadm_gui_stub.py" "$INSTALL_DIR/ariadm-gui"

# Cài Native Messaging host để Extension tự động kích hoạt daemon khi mở UI
EXT_ID="$(python3 -c 'import base64,hashlib,json,os,sys
ext_dir = sys.argv[1]
mf = os.path.join(ext_dir, "manifest.json")
raw = None
if os.path.isfile(mf):
    key = json.load(open(mf, encoding="utf-8")).get("key")
    if isinstance(key, str) and key.strip():
        raw = base64.b64decode(key.strip())
if raw is None:
    raw = os.path.realpath(ext_dir).encode()
d = hashlib.sha256(raw).hexdigest()[:32]
print("".join(chr(ord("a")+int(c,16)) for c in d))' "$SCRIPT_DIR/extension")"
NM_JSON="$(python3 -c 'import json,os,sys
path, ext_id = sys.argv[1], sys.argv[2]
origins = [f"chrome-extension://{ext_id}/"]
for item in os.environ.get("ARIADM_ALLOWED_EXTENSIONS", "").split(","):
    cid = item.strip().lower()
    if cid:
        url = f"chrome-extension://{cid}/"
        if url not in origins:
            origins.append(url)
print(json.dumps({
    "name": "com.ariadm.daemon",
    "description": "AriaDM Local Daemon Auto-Start Host",
    "path": path,
    "type": "stdio",
    "allowed_origins": origins,
}, indent=2))' "$SCRIPT_DIR/daemon/native_host.py" "$EXT_ID")"

for browser_cfg in \
  "$HOME/.config/BraveSoftware/Brave-Browser" \
  "$HOME/.config/google-chrome" \
  "$HOME/.config/chromium" \
  "$HOME/.config/microsoft-edge"; do
  if [ -d "$browser_cfg" ]; then
    mkdir -p "$browser_cfg/NativeMessagingHosts"
    printf '%s\n' "$NM_JSON" > "$browser_cfg/NativeMessagingHosts/com.ariadm.daemon.json"
  fi
done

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
