# -*- coding: utf-8 -*-
"""Small shared helpers: formatting, URL safety, filenames, job ids."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import socket
from urllib.parse import urlparse

_VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".m4v", ".ts")
_AUDIO_EXTS = (".mp3", ".flac", ".wav", ".aac", ".ogg", ".m4a", ".opus", ".wma")
_ARCHIVE_EXTS = (".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".zst", ".7zip")
_DOC_EXTS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".epub", ".csv")
_PKG_EXTS = (".exe", ".msi", ".apk", ".deb", ".rpm", ".pkg", ".appimage")
_DISC_EXTS = (".iso", ".img", ".dmg", ".bin", ".cue")

DIRECT_EXTS = (
    _VIDEO_EXTS + _AUDIO_EXTS + _ARCHIVE_EXTS + _DOC_EXTS + _PKG_EXTS + _DISC_EXTS + (".torrent",)
)


def sha1_hex(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8", "ignore")).hexdigest()


def job_id(url: str, quality: str = "best") -> str:
    """Stable id used for resume / idempotency."""
    return sha1_hex(f"{url}\x00{quality}")[:12]


def format_bytes(b) -> str:
    if not b or b <= 0:
        return "--"
    value = float(b)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0:
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} PB"


def format_duration(seconds) -> str:
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return "--"
    if total <= 0:
        return "--"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def sanitize_filename(name: str, max_len: int = 100) -> str:
    """Make a user/title supplied string safe as a single path component."""
    if not name:
        return "video"
    # Drop control characters and path separators, Windows-reserved characters.
    clean = re.sub(r"[\x00-\x1f\x7f]", "", str(name))
    clean = re.sub(r'[\\/*?:"<>|]', "", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    # A component must never be able to escape dest_dir or point at a device.
    clean = clean.strip(".").strip()
    if not clean or clean in (".", ".."):
        clean = "video"
    if len(clean) > max_len:
        clean = clean[:max_len].rstrip().rstrip(".")
    return clean or "video"


def has_video_ext(path: str) -> bool:
    return path.lower().endswith(_VIDEO_EXTS)


def has_direct_ext(path: str) -> bool:
    clean = path.split("?")[0].split("#")[0].lower()
    return clean.endswith(DIRECT_EXTS)


def is_direct_file_url(url: str) -> bool:
    try:
        path = urlparse(url).path
        return has_direct_ext(path)
    except Exception:
        return False


def categorize_file(name_or_url: str) -> str:
    path = name_or_url.split("?")[0].split("#")[0].lower()
    if path.endswith(_VIDEO_EXTS) or ".m3u8" in path or ".mpd" in path:
        return "video"
    if path.endswith(_AUDIO_EXTS):
        return "audio"
    if path.endswith(_ARCHIVE_EXTS):
        return "archive"
    if path.endswith(_DOC_EXTS):
        return "document"
    if path.endswith(_PKG_EXTS):
        return "package"
    if path.endswith(_DISC_EXTS):
        return "disc"
    if path.endswith(".torrent") or name_or_url.startswith("magnet:"):
        return "torrent"
    return "other"


def is_http_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def is_private_host(host: str) -> bool:
    if not host:
        return True
    host = host.strip("[]").lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    # Resolve DNS names so an agent cannot use a public name for a private IP.
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            return True
    return False


def validate_url(url: str, *, allow_private: bool = False) -> str:
    """Validate a URL before it is handed to a browser or downloader."""
    url = (url or "").strip()
    if not url:
        raise ValueError("empty URL")
    if url.lower().startswith("magnet:"):
        return url
    if not is_http_url(url):
        raise ValueError(f"unsupported URL scheme: {url.split(':', 1)[0]}")
    if not allow_private and is_private_host(host_of(url)):
        raise ValueError("refusing private/loopback address (use --allow-private)")
    return url


def split_template(output: str, dest_dir: str, title: str) -> str:
    """Turn -o/--output into a yt-dlp output template inside dest_dir."""
    name = (output or "").strip()
    if not name:
        return f"{sanitize_filename(title)}.%(ext)s"
    if "%(" in name:
        return name

    dest_root = os.path.abspath(os.path.expanduser(dest_dir))
    if os.path.isabs(name):
        resolved = os.path.abspath(name)
        try:
            inside = os.path.commonpath([dest_root, resolved]) == dest_root
        except ValueError:
            inside = False
        if not inside:
            name = os.path.join(dest_root, os.path.basename(name))
    else:
        # Never let -o escape dest_dir via ../ components.
        name = os.path.join(dest_root, os.path.basename(name))

    head, tail = os.path.split(name)
    base, ext = os.path.splitext(tail)
    if ext.lower() in _VIDEO_EXTS:
        # Keep the requested extension literal.
        return os.path.join(head, f"{sanitize_filename(base, 80)}{ext}")
    return os.path.join(head, f"{sanitize_filename(base, 80)}.%(ext)s")
