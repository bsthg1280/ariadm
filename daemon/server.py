#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AriaDM Local Daemon Server
Cung cấp API REST cục bộ cổng 8899 cho WebExtension và CLI điều khiển tác vụ tải đa luồng & phát media.
(Cổng 1001 được dành riêng cho cầu nối WebSocket plugin.v3 của IDM.)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

REPO_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[1]
)
if not getattr(sys, "frozen", False) and str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli import compat, engine_router, paths, task_store
from cli.hls import Variant
from cli.util import categorize_file, has_direct_ext
from daemon import play as daemon_play
from daemon import settings as daemon_settings
from daemon import subtitles as daemon_subtitles

PORT = 8899  # 1001 is reserved for the IDM plugin.v3 WebSocket bridge
SERVER_VERSION = "2.1.0"
_START_TIME = time.monotonic()

_ENGINE_CACHE_TTL = 60.0
_engine_cache: dict[str, Any] = {"ts": 0.0, "engines": None}


def _recover_stale_tasks(tasks: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """A task left in an active state has no live subprocess after a restart."""
    stale = {"downloading", "starting", "pending", "queued", "resolving"}
    changed = False
    for task in tasks.values():
        if task.get("status") in stale:
            task["status"] = "error"
            task["speed"] = "Bị gián đoạn (daemon khởi động lại)"
            changed = True
    if changed:
        task_store.save_tasks(tasks)
    return tasks


TASKS: dict[str, dict[str, Any]] = _recover_stale_tasks(task_store.load_tasks())
STREAMS: dict[str, list[dict[str, Any]]] = {}  # referer -> list of streams
_lock = threading.Lock()
_dl_cond = threading.Condition()
_active_downloads = 0


def _compute_unpacked_ext_id(ext_dir: Path) -> str:
    """Derive Chromium/Brave/Edge deterministic extension ID from manifest key or unpacked directory path."""
    manifest_path = ext_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            raw_key = manifest.get("key")
            if isinstance(raw_key, str) and raw_key.strip():
                der_bytes = base64.b64decode(raw_key.strip())
                digest = hashlib.sha256(der_bytes).hexdigest()[:32]
                return "".join(chr(ord("a") + int(ch, 16)) for ch in digest)
        except Exception:
            pass
    real = os.path.realpath(str(ext_dir))
    raw_bytes = real.encode("utf-16le") if compat.IS_WINDOWS else real.encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()[:32]
    return "".join(chr(ord("a") + int(ch, 16)) for ch in digest)


_DEFAULT_EXTENSION_ID = "jdihmigdgmpoaehhaigegpnikhccppjn"


def _allowed_extension_ids() -> set[str]:
    allowed = {_DEFAULT_EXTENSION_ID, _compute_unpacked_ext_id(REPO_ROOT / "extension")}
    extra = os.environ.get("ARIADM_ALLOWED_EXTENSIONS", "")
    for item in extra.split(","):
        cleaned = item.strip().lower()
        if cleaned:
            allowed.add(cleaned)
    return allowed


def _notify_download_queue() -> None:
    with _dl_cond:
        _dl_cond.notify_all()


def _acquire_download_slot(task_id: str) -> bool:
    """Wait until an active download slot is available under settings.max_concurrent."""
    global _active_downloads
    marked_queued = False
    with _dl_cond:
        while True:
            with _lock:
                task = TASKS.get(task_id)
                if task is None or task.get("status") == "cancelled":
                    return False
            cfg = daemon_settings.load_settings()
            limit = max(1, min(8, int(cfg.get("max_concurrent", 2))))
            if _active_downloads < limit:
                _active_downloads += 1
                with _lock:
                    task = TASKS.get(task_id)
                    if task is None or task.get("status") == "cancelled":
                        _active_downloads = max(0, _active_downloads - 1)
                        _dl_cond.notify_all()
                        return False
                    if task.get("status") == "queued":
                        task["status"] = "starting"
                        task["speed"] = "Đang khởi tạo..."
                        task_store.upsert_task(task_id, task)
                return True
            if not marked_queued:
                with _lock:
                    task = TASKS.get(task_id)
                    if task is None or task.get("status") == "cancelled":
                        return False
                    task["status"] = "queued"
                    task["speed"] = "Đang chờ hàng đợi..."
                    task_store.upsert_task(task_id, task)
                marked_queued = True
            _dl_cond.wait(timeout=0.5)


def _release_download_slot() -> None:
    global _active_downloads
    with _dl_cond:
        _active_downloads = max(0, _active_downloads - 1)
        _dl_cond.notify_all()


def format_bytes(b: float) -> str:
    if not b or b <= 0:
        return "--"
    val = float(b)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0:
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} PB"


def _clean_header_value(value: str | None) -> str:
    """Strip CR/LF so a captured cookie cannot inject extra headers."""
    return engine_router.clean_header_value(value)


def _url_path(url: str) -> str:
    try:
        return urlparse(url).path.lower()
    except ValueError:
        return (url or "").split("?")[0].lower()


def _is_hls_url(url: str) -> bool:
    low = (url or "").lower()
    return _url_path(url).endswith((".m3u8", ".vl")) or ".m3u8" in low


def _is_dash_url(url: str) -> bool:
    return _url_path(url).endswith(".mpd") or ".mpd" in (url or "").lower()


def _is_torrent_url(url: str) -> bool:
    low = (url or "").strip().lower()
    return low.startswith("magnet:") or _url_path(url).endswith(".torrent")


def _valid_task_url(url: str) -> bool:
    """Only http(s)/ftp/magnet; blocks option-like strings reaching the tools."""
    raw = (url or "").strip()
    if not raw or raw.startswith("-"):
        return False
    low = raw.lower()
    if low.startswith("magnet:"):
        return len(low) > len("magnet:?")
    if not low.startswith(("http://", "https://", "ftp://")):
        return False
    try:
        parsed = urlparse(raw)
        return bool(parsed.netloc)
    except ValueError:
        return False


def _new_task_id() -> str:
    """Short, collision-resistant id (timestamp-only ids can collide)."""
    return os.urandom(4).hex()


def _get_token() -> str:
    return os.environ.get("ARIADM_TOKEN", "").strip()


def _stop_proc(proc: Any) -> None:
    """Terminate the whole process group/tree; escalate to force-kill after 5 s if needed."""
    if proc is None or not hasattr(proc, "poll") or proc.poll() is not None:
        return
    compat.terminate_process_tree(proc.pid, proc=proc, wait_seconds=5.0)


def _classify_variant(url: str) -> Variant:
    if _is_torrent_url(url):
        return Variant(url=url, kind="torrent")
    if _is_hls_url(url):
        return Variant(url=url, kind="hls")
    if _is_dash_url(url):
        return Variant(url=url, kind="dash")
    if has_direct_ext(url):
        path = _url_path(url)
        ext = path.rsplit(".", 1)[-1] if "." in path else None
        return Variant(url=url, kind="file", ext=ext)
    return Variant(url=url, kind="ytdlp")


def _refresh_engine_cache() -> dict[str, str | None]:
    ytdlp_path = engine_router.find_ytdlp()
    ytdlp_ver: str | None = None
    if ytdlp_path:
        try:
            res = subprocess.run(
                [ytdlp_path, "--version"],
                capture_output=True,
                text=True,
                timeout=2.0,
                **compat.popen_detached_kwargs(True),
            )
            ytdlp_ver = (res.stdout or "").strip() or ytdlp_path
        except Exception:
            ytdlp_ver = ytdlp_path

    engines = {
        "ytdlp": ytdlp_ver,
        "aria2c": engine_router.find_aria2c(),
        "ffmpeg": engine_router.find_ffmpeg(),
    }
    _engine_cache["ts"] = time.monotonic()
    _engine_cache["engines"] = dict(engines)
    return engines


def _engine_status(*, force: bool = False, nonblocking: bool = False) -> dict[str, str | None]:
    now = time.monotonic()
    if not force and _engine_cache["engines"] is not None and (now - _engine_cache["ts"]) < _ENGINE_CACHE_TTL:
        return dict(_engine_cache["engines"])
    if nonblocking:
        threading.Thread(target=_refresh_engine_cache, daemon=True).start()
        return {
            "ytdlp": engine_router.find_ytdlp(),
            "aria2c": engine_router.find_aria2c(),
            "ffmpeg": engine_router.find_ffmpeg(),
        }
    return _refresh_engine_cache()


def _execute_download_task(
    task_id: str,
    url: str,
    referer: str = "",
    filename: str = "",
    cookies: str = "",
    ua: str = "",
    connections: int | None = None,
) -> None:
    task = TASKS.get(task_id)
    if task is None or task.get("status") == "cancelled":
        return
    cfg = daemon_settings.load_settings()

    variant = _classify_variant(url)
    kind = categorize_file(filename or url)
    dest_dir = daemon_settings.resolve_dest_dir(kind, cfg)
    os.makedirs(dest_dir, exist_ok=True)
    conn = max(1, min(32, int(connections or cfg.get("connections", 16))))

    clean_ref = _clean_header_value(referer)
    clean_cookie = _clean_header_value(cookies)
    clean_ua = engine_router.sanitize_user_agent(ua)

    try:
        plan = engine_router.build_plan(
            variant,
            title=filename or task.get("title") or "Download",
            dest_dir=dest_dir,
            output=filename or None,
            connections=conn,
            referer=clean_ref or None,
            user_agent=clean_ua or None,
            cookies_header=clean_cookie or None,
        )
    except Exception as exc:
        task["status"] = "error"
        task["speed"] = str(exc)
        task_store.upsert_task(task_id, task)
        return

    task["engine"] = plan.engine
    task["kind"] = kind
    task["referer"] = clean_ref
    task_store.upsert_task(task_id, task)

    last_persist = [time.time()]

    def on_spawn(proc: Any) -> None:
        with _lock:
            task["proc"] = proc
            if task.get("status") != "cancelled":
                task["status"] = "downloading"
        task_store.upsert_task(task_id, task)

    def on_progress(prog: dict[str, Any]) -> None:
        task["progress"] = float(prog.get("pct") or 0.0)
        if prog.get("size"):
            task["size"] = str(prog["size"])
        if prog.get("speed"):
            task["speed"] = str(prog["speed"])
        if prog.get("eta"):
            task["eta"] = str(prog["eta"])
        now = time.time()
        if now - last_persist[0] >= 1.0:
            task_store.upsert_task(task_id, task)
            last_persist[0] = now

    def on_destination(dest: str) -> None:
        task["file_path"] = dest
        if not task.get("title") or task["title"] in ("Video Download", "Download", "Batch Download"):
            task["title"] = os.path.basename(dest)

    def on_log(line: str) -> None:
        if "[ffmpeg]" in line or "Merging" in line or "hlsnative" in line:
            task["speed"] = "Ghép video (ffmpeg)..."

    try:
        result = engine_router.run_plan(
            plan,
            on_progress=on_progress,
            on_log=on_log,
            on_spawn=on_spawn,
            on_destination=on_destination,
            new_session=True,
            popen=subprocess.Popen,
        )
        task.pop("proc", None)
        if result.ok:
            task["progress"] = 100.0
            task["status"] = "completed"
            task["speed"] = "Hoàn thành"
            task["eta"] = "--"
            if result.file:
                task["file_path"] = result.file
            elif not task.get("file_path") and filename:
                expected = os.path.join(dest_dir, filename)
                if os.path.exists(expected):
                    task["file_path"] = expected
            task_store.upsert_task(task_id, task)
            if cfg.get("notify", True):
                compat.send_desktop_notification(
                    "AriaDM Downloader", f"Đã tải xong: {task.get('title', '')}"
                )
        else:
            if task.get("status") != "cancelled":
                task["status"] = "error"
                task["speed"] = result.error_msg or "Lỗi tải xuống"
            task_store.upsert_task(task_id, task)
    except Exception as exc:
        task.pop("proc", None)
        if task.get("status") != "cancelled":
            task["status"] = "error"
            task["speed"] = str(exc)
        task_store.upsert_task(task_id, task)


def run_download_task(
    task_id: str,
    url: str,
    referer: str = "",
    filename: str = "",
    cookies: str = "",
    ua: str = "",
    connections: int | None = None,
) -> None:
    task = TASKS.get(task_id)
    if task is None:
        return

    if not _valid_task_url(url):
        task["status"] = "error"
        task["speed"] = "URL không hợp lệ"
        task_store.upsert_task(task_id, task)
        return

    if not _acquire_download_slot(task_id):
        return
    try:
        _execute_download_task(
            task_id, url,
            referer=referer, filename=filename,
            cookies=cookies, ua=ua, connections=connections,
        )
    finally:
        _release_download_slot()


class AriaDMHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _origin_allowed(self) -> bool:
        """Block drive-by requests from arbitrary web pages and untrusted extensions."""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        try:
            parsed = urlparse(origin)
        except ValueError:
            return False
        if parsed.scheme in ("chrome-extension", "moz-extension"):
            if os.environ.get("ARIADM_ALLOW_ANY_EXTENSION", "").strip() == "1":
                return True
            ext_id = (parsed.hostname or "").lower()
            return bool(ext_id) and ext_id in _allowed_extension_ids()
        return (
            parsed.scheme in ("http", "https")
            and parsed.hostname in ("127.0.0.1", "localhost", "::1")
        )

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        origin = self.headers.get("Origin")
        if origin and self._origin_allowed():
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        elif not origin:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-AriaDM-Token")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _reject_origin(self) -> bool:
        if self._origin_allowed():
            return False
        raw = b'{"error":"forbidden origin"}'
        self.send_response(403)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        return True

    def _authorized(self, path: str) -> bool:
        if path == "/api/health":
            return True
        expected = _get_token()
        if not expected:
            return True
        provided = self.headers.get("X-AriaDM-Token") or ""
        if not provided:
            query = parse_qs(urlparse(self.path).query)
            provided = query.get("token", [""])[0] or ""
        return bool(provided) and hmac.compare_digest(provided, expected)

    def _reject_auth(self, path: str) -> bool:
        if self._authorized(path):
            return False
        self._send_json(401, {"error": "unauthorized"})
        return True

    def _read_json_body(self) -> dict[str, Any] | None:
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length).decode("utf-8", errors="ignore")
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def do_OPTIONS(self) -> None:
        if self._reject_origin():
            return
        self.send_response(204)
        origin = self.headers.get("Origin")
        if origin and self._origin_allowed():
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        elif not origin:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-AriaDM-Token")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self._reject_origin():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if self._reject_auth(path):
            return

        if path == "/api/health":
            players = [p["id"] for p in daemon_play.detect_players(nonblocking=True)]
            self._send_json(200, {
                "status": "ok",
                "version": SERVER_VERSION,
                "pid": os.getpid(),
                "uptime_s": int(time.monotonic() - _START_TIME),
                "port": self.server.server_port if hasattr(self.server, "server_port") else PORT,
                "engines": _engine_status(nonblocking=True),
                "capabilities": list(daemon_settings.CAPABILITIES),
                "players": players,
            })
            return

        if path == "/api/system":
            cfg = daemon_settings.load_settings()
            dl_dir = cfg.get("download_dir") or daemon_settings.default_download_dir()
            probe = Path(dl_dir)
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            try:
                usage = shutil.disk_usage(str(probe))
                disk = {"total": usage.total, "free": usage.free, "used": usage.used}
            except OSError:
                disk = {"total": 0, "free": 0, "used": 0}
            self._send_json(200, {
                "download_dir": dl_dir,
                "disk": disk,
                "home": os.path.expanduser("~"),
                "tasks_path": str(task_store._store_file()),
                "settings_path": str(daemon_settings.settings_file()),
                "last_play_log": daemon_play.last_play_log_path(),
            })
            return

        if path == "/api/settings":
            self._send_json(200, daemon_settings.settings_response())
            return

        if path == "/api/players":
            query = parse_qs(parsed.query)
            force = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
            self._send_json(200, {"players": daemon_play.detect_players(force=force)})
            return

        if path == "/api/play/sessions":
            self._send_json(200, {
                "sessions": daemon_play.list_sessions(),
                "last_log_path": daemon_play.last_play_log_path(),
            })
            return

        if path == "/api/streams":
            all_streams = []
            with _lock:
                for lst in STREAMS.values():
                    for s in lst:
                        all_streams.append({
                            "url": s["url"],
                            "type": s.get("type", s.get("kind", "File")),
                            "kind": s["kind"],
                            "category": s.get("category", s["kind"]),
                            "lang": s.get("lang", ""),
                            "label": s.get("label", ""),
                            "title": s.get("title", s.get("fn", "")),
                            "fn": s["fn"],
                            "pageUrl": s.get("pageUrl", s.get("ref", "")),
                            "ref": s["ref"],
                            "resolution": s.get("resolution", "--"),
                            "size": s.get("size", "--"),
                            "time": int(s.get("time", s["t"] * 1000)),
                            "t": s["t"],
                        })
            all_streams.sort(key=lambda item: item.get("t", 0), reverse=True)
            self._send_json(200, {"streams": all_streams[:100]})
            return

        if path == "/api/tasks":
            task_list = []
            with _lock:
                for tid, t in list(TASKS.items()):
                    task_list.append({
                        "id": tid,
                        "url": t.get("url", ""),
                        "title": t.get("title", ""),
                        "filename": t.get("filename", ""),
                        "file_path": t.get("file_path", ""),
                        "progress": float(t.get("progress", 0.0) or 0.0),
                        "size": t.get("size", "--"),
                        "speed": t.get("speed", "--"),
                        "eta": t.get("eta", "--"),
                        "status": t.get("status", "pending"),
                        "kind": t.get("kind") or categorize_file(t.get("filename") or t.get("url", "")),
                        "engine": t.get("engine", "aria2c"),
                        "referer": t.get("referer", ""),
                        "created_at": t.get("created_at", 0),
                        "updated_at": t.get("updated_at", 0),
                    })
            self._send_json(200, {"tasks": task_list})
            return

        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self._reject_origin():
            return
        path = urlparse(self.path).path
        if self._reject_auth(path):
            return

        data = self._read_json_body()
        if data is None:
            self._send_json(400, {"error": "invalid json"})
            return

        if path == "/download":
            url = (data.get("url", "") or "").strip()
            referer = data.get("referer", "")
            filename = data.get("filename", "")
            cookies = data.get("cookies", "")
            ua = data.get("ua", "")
            connections = data.get("connections")
            if not _valid_task_url(url):
                self._send_json(400, {"error": "unsupported url"})
                return
            task_id = _new_task_id()
            now = time.time()
            entry = {
                "id": task_id,
                "url": url,
                "title": filename or "Video Download",
                "filename": filename or "",
                "file_path": "",
                "progress": 0.0,
                "size": "--",
                "speed": "Đang khởi tạo...",
                "eta": "--",
                "status": "starting",
                "kind": categorize_file(filename or url),
                "engine": "aria2c" if (_is_torrent_url(url) or has_direct_ext(url)) else "yt-dlp",
                "referer": _clean_header_value(referer),
                "created_at": now,
                "updated_at": now,
            }
            with _lock:
                TASKS[task_id] = entry
            task_store.upsert_task(task_id, entry)
            threading.Thread(
                target=run_download_task,
                args=(task_id, url, referer, filename, cookies, ua, connections),
                daemon=True,
            ).start()
            self._send_json(200, {"status": "ok", "task_id": task_id})
            return

        if path == "/api/batch_download":
            urls = data.get("urls", [])
            if not isinstance(urls, list):
                self._send_json(400, {"error": "urls must be an array"})
                return
            referer = data.get("referer", "")
            cookies = data.get("cookies", "")
            ua = data.get("ua", "")
            connections = data.get("connections")
            created: list[str] = []
            skipped = 0
            now = time.time()
            for u in urls:
                u = (str(u) if u is not None else "").strip()
                if not _valid_task_url(u):
                    skipped += 1
                    continue
                tid = _new_task_id()
                entry = {
                    "id": tid,
                    "url": u,
                    "title": os.path.basename(u.split("?")[0]) or "Batch Download",
                    "filename": "",
                    "file_path": "",
                    "progress": 0.0,
                    "size": "--",
                    "speed": "Đang khởi tạo...",
                    "eta": "--",
                    "status": "starting",
                    "kind": categorize_file(u),
                    "engine": "aria2c" if (_is_torrent_url(u) or has_direct_ext(u)) else "yt-dlp",
                    "referer": _clean_header_value(referer),
                    "created_at": now,
                    "updated_at": now,
                }
                with _lock:
                    TASKS[tid] = entry
                task_store.upsert_task(tid, entry)
                threading.Thread(
                    target=run_download_task,
                    args=(tid, u, referer, "", cookies, ua, connections),
                    daemon=True,
                ).start()
                created.append(tid)
            self._send_json(200, {"status": "ok", "task_ids": created, "created": len(created), "skipped": skipped})
            return

        if path == "/api/register_stream":
            url = (data.get("url", "") or "").strip()
            if not url or not url.lower().startswith(("http://", "https://")):
                self._send_json(400, {"error": "invalid stream url"})
                return
            ref = (data.get("referer", "") or "").split("#")[0]
            fn = str(data.get("filename", "") or "")[:200]
            url_path = _url_path(url)
            req_kind = str(data.get("kind") or "").strip().lower()
            kind = "video"
            stream_type = "Video"
            category = str(data.get("category") or "").strip().lower()
            if req_kind == "subtitle" or category == "subtitle" or url_path.endswith((".vtt", ".srt", ".ass", ".ssa", ".ttml", ".dfxp")) or "timedtext" in url_path:
                kind = "subtitle"
                category = "subtitle"
                ext_lbl = os.path.splitext(url_path)[1].lstrip(".").upper() or "SUB"
                stream_type = f"Subtitle ({ext_lbl})"
            elif _is_hls_url(url):
                kind = "hls"
                stream_type = "HLS Stream"
            elif _is_dash_url(url):
                kind = "dash"
                stream_type = "DASH Stream"
            elif _is_torrent_url(url):
                kind = "torrent"
                stream_type = "Torrent"
            elif "youtube.com" in url or "youtu.be" in url:
                kind = "youtube"
                stream_type = "YouTube Video"
            elif has_direct_ext(url):
                kind = categorize_file(url)
                stream_type = kind.upper()

            now = time.time()
            with _lock:
                lst = STREAMS.setdefault(ref, [])
                if not any(s["url"] == url for s in lst):
                    entry = {
                        "url": url,
                        "ref": ref,
                        "pageUrl": ref,
                        "fn": fn,
                        "title": fn or os.path.basename(url_path) or "Stream",
                        "kind": kind,
                        "category": category or kind,
                        "lang": str(data.get("lang") or "")[:32],
                        "label": str(data.get("label") or "")[:120],
                        "type": stream_type,
                        "resolution": data.get("resolution") or "--",
                        "size": data.get("size") or "--",
                        "t": now,
                        "time": int(now * 1000),
                    }
                    lst.append(entry)
                    del lst[:-50]
            self._send_json(200, {"status": "ok"})
            return

        if path == "/api/sync_task":
            clean = task_store.sanitize_task_data(data)
            tid = clean.get("id")
            if tid:
                with _lock:
                    existing = dict(TASKS.get(tid, {}))
                    existing.pop("proc", None)
                    existing.update(clean)
                    TASKS[tid] = existing
                task_store.upsert_task(tid, clean, notify_daemon=False)
            self._send_json(200, {"status": "ok"})
            return

        if path == "/api/open_gui":
            self._send_json(410, {"error": "GUI moved to extension", "hint": "Mở icon AriaDM"})
            return

        if path == "/api/settings":
            try:
                updated = daemon_settings.update_settings(data)
                _notify_download_queue()
                self._send_json(200, daemon_settings.settings_response(updated))
            except daemon_settings.SettingsValidationError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"error": f"Không thể lưu cài đặt: {exc}"})
            return

        if path == "/api/open_path":
            raw_path = data.get("path")
            reveal = bool(data.get("reveal", False))
            if not isinstance(raw_path, str) or not raw_path.strip():
                self._send_json(400, {"error": "missing path"})
                return
            ok, real_path, err = daemon_settings.validate_allowed_path(raw_path, require_absolute=True)
            if not ok:
                self._send_json(403, {"error": err})
                return
            if not os.path.exists(real_path):
                self._send_json(404, {"error": "path not found"})
                return
            try:
                if compat.IS_WINDOWS:
                    if reveal and not os.path.isdir(real_path):
                        subprocess.Popen(["explorer.exe", f"/select,{real_path}"])
                    else:
                        target = os.path.dirname(real_path) if (reveal and not os.path.isdir(real_path)) else real_path
                        os.startfile(target)
                elif sys.platform == "darwin":
                    if reveal and not os.path.isdir(real_path):
                        subprocess.Popen(["open", "-R", real_path])
                    else:
                        subprocess.Popen(["open", real_path])
                else:
                    target = os.path.dirname(real_path) if (reveal and not os.path.isdir(real_path)) else real_path
                    opener = shutil.which("xdg-open") or "xdg-open"
                    subprocess.Popen([opener, target], start_new_session=True)
                self._send_json(200, {"status": "ok"})
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
            return

        if path == "/api/cancel_task":
            task_id = data.get("task_id", "")
            proc_to_stop = None
            with _lock:
                task = TASKS.get(task_id)
                if task:
                    proc = task.get("proc")
                    if proc is not None and hasattr(proc, "poll") and proc.poll() is None:
                        proc_to_stop = proc
                    task["status"] = "cancelled"
                    task["speed"] = "Đã huỷ"
                    task_store.upsert_task(task_id, task)
            if proc_to_stop is not None:
                threading.Thread(target=_stop_proc, args=(proc_to_stop,), daemon=True).start()
            _notify_download_queue()
            self._send_json(200, {"status": "ok"})
            return

        if path == "/api/clear_streams":
            with _lock:
                STREAMS.clear()
            self._send_json(200, {"status": "ok"})
            return

        if path == "/api/clear_tasks":
            all_clear = bool(data.get("all", False))
            procs_to_stop = []
            with _lock:
                if all_clear:
                    for t in TASKS.values():
                        proc = t.get("proc")
                        if proc is not None and hasattr(proc, "poll") and proc.poll() is None:
                            procs_to_stop.append(proc)
                    TASKS.clear()
                    task_store.save_tasks({})
                else:
                    for tid in list(TASKS.keys()):
                        if TASKS[tid].get("status") in ("completed", "done", "cancelled", "error"):
                            del TASKS[tid]
                    task_store.clear_completed_tasks()
            for p in procs_to_stop:
                threading.Thread(target=_stop_proc, args=(p,), daemon=True).start()
            _notify_download_queue()
            self._send_json(200, {"status": "ok"})
            return

        if path == "/api/delete_task":
            task_id = data.get("task_id", "")
            delete_file = bool(data.get("delete_file", False))
            proc_to_stop = None
            with _lock:
                task = TASKS.get(task_id)
                if task:
                    file_path = task.get("file_path") or ""
                    if delete_file and file_path:
                        ok, real_fp, err = daemon_settings.validate_allowed_path(file_path, require_absolute=True)
                        if not ok:
                            self._send_json(409, {"error": err})
                            return
                        if os.path.exists(real_fp) and os.path.isfile(real_fp):
                            try:
                                os.remove(real_fp)
                            except OSError as exc:
                                self._send_json(500, {"error": f"Không thể xoá file: {exc}"})
                                return
                    proc = task.get("proc")
                    if proc is not None and hasattr(proc, "poll") and proc.poll() is None:
                        proc_to_stop = proc
                    del TASKS[task_id]
                    task_store.delete_task(task_id)
            if proc_to_stop is not None:
                threading.Thread(target=_stop_proc, args=(proc_to_stop,), daemon=True).start()
            _notify_download_queue()
            self._send_json(200, {"status": "ok"})
            return

        if path == "/api/play":
            try:
                result = daemon_play.start_play(data)
                self._send_json(200, result)
            except daemon_play.PlayError as exc:
                self._send_json(exc.status, {"error": exc.message, "code": exc.code})
            except Exception as exc:
                self._send_json(500, {"error": str(exc), "code": "SPAWN_FAILED"})
            return

        if path == "/api/play/stop":
            stop_all = bool(data.get("all", False))
            session_id = data.get("session_id")
            if not stop_all and not (isinstance(session_id, str) and session_id.strip()):
                self._send_json(400, {"error": "missing session_id or all"})
                return
            stopped = daemon_play.stop_sessions(
                session_id=session_id.strip() if isinstance(session_id, str) else None,
                stop_all=stop_all,
            )
            if stopped < 0:
                self._send_json(404, {"error": "session not found"})
                return
            self._send_json(200, {"status": "ok", "stopped": stopped})
            return

        if path == "/api/download_subtitle":
            url = (data.get("url") or "").strip()
            cfg = daemon_settings.load_settings()
            dest_dir = (data.get("dest_dir") or "").strip() or cfg.get("download_dir") or daemon_settings.default_download_dir()
            ok_dir, real_dir, err_dir = daemon_settings.validate_allowed_path(dest_dir, require_absolute=True)
            if not ok_dir:
                self._send_json(403, {"error": err_dir, "code": "PATH_FORBIDDEN"})
                return
            try:
                res = daemon_subtitles.download_subtitle_to_dir(
                    url,
                    dest_dir=real_dir,
                    filename=str(data.get("filename") or ""),
                    title=str(data.get("title") or ""),
                    lang=str(data.get("lang") or ""),
                    referer=str(data.get("referer") or ""),
                    ua=str(data.get("ua") or ""),
                    cookies=str(data.get("cookies") or ""),
                )
                self._send_json(200, res)
            except daemon_subtitles.SubtitleError as exc:
                self._send_json(exc.status, {"error": exc.message, "code": exc.code})
            except Exception as exc:
                self._send_json(500, {"error": str(exc), "code": "SUBTITLE_FAILED"})
            return

        self._send_json(404, {"error": "not found"})


def shutdown_all_downloads() -> None:
    procs_to_stop: list[Any] = []
    with _lock:
        for tid, task in list(TASKS.items()):
            proc = task.pop("proc", None)
            if proc is not None and hasattr(proc, "poll") and proc.poll() is None:
                procs_to_stop.append(proc)
            if task.get("status") in ("downloading", "starting", "queued", "pending", "resolving"):
                task["status"] = "cancelled"
                task["speed"] = "Đã dừng (daemon thoát)"
                task_store.upsert_task(tid, task)
    _notify_download_queue()
    for p in procs_to_stop:
        _stop_proc(p)


def install_signal_handlers(server: ThreadingHTTPServer) -> None:
    """Handle SIGTERM/SIGINT so serve_forever exits cleanly and runs finally cleanup."""
    if threading.current_thread() is not threading.main_thread():
        return
    stopping = threading.Event()

    def _handle_signal(signum: int, _frame: Any) -> None:
        if stopping.is_set():
            return
        stopping.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handle_signal)


def create_server(host: str = "127.0.0.1", port: int = PORT) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), AriaDMHandler)


def main() -> None:
    if sys.stdout is None or sys.stderr is None:
        try:
            log_file = paths.ensure_dir(paths.cache_dir(), mode=0o700) / "daemon.log"
            fh = open(log_file, "a", encoding="utf-8", errors="replace", buffering=1)
            if sys.stdout is None:
                sys.stdout = fh
            if sys.stderr is None:
                sys.stderr = fh
        except OSError:
            pass
    compat.configure_stdio_utf8()
    port = int(os.environ.get("ARIADM_PORT") or PORT)
    daemon_play.reap_orphan_sessions()
    server = create_server("127.0.0.1", port)
    install_signal_handlers(server)
    print(f"🚀 AriaDM Daemon đang lắng nghe tại http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐã dừng AriaDM Daemon.")
    finally:
        daemon_play.shutdown_all_sessions()
        shutdown_all_downloads()
        server.server_close()


if __name__ == "__main__":
    main()
