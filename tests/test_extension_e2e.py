# -*- coding: utf-8 -*-
"""Playwright E2E tests for the AriaDM unpacked Chrome extension (FR-21, FR-25, FR-26)."""

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from cli.browser_sniffer import find_browser_executable

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "extension"


class MockDaemonState:
    def __init__(self):
        self.lock = threading.Lock()
        self.require_token = ""
        self.settings = {
            "download_dir": "/tmp/ariadm-dl",
            "category_dirs": None,
            "connections": 16,
            "max_concurrent": 2,
            "notify": True,
            "player": "auto",
            "max_players": 3,
            "capabilities": ["settings", "system", "open_path", "category_dirs", "play"],
        }
        self.players = [
            {"id": "mpv", "path": "/usr/bin/mpv", "version": "0.38.0", "capabilities": ["hls", "dash", "page", "cookies", "audio_only"]},
            {"id": "vlc", "path": "/usr/bin/vlc", "version": "3.0.21", "capabilities": ["hls", "audio_only"]},
        ]
        self.tasks = [
            {
                "id": "xss-1",
                "url": "https://cdn.example.com/xss.mp4",
                "title": "<img src=x onerror=\"window.__xssTriggered=1\">SafeVideo",
                "filename": "SafeVideo.mp4",
                "file_path": "/tmp/ariadm-dl/SafeVideo.mp4",
                "progress": 100.0,
                "size": "12.0 MB",
                "speed": "Hoàn thành",
                "eta": "--",
                "status": "completed",
                "kind": "video",
                "engine": "yt-dlp-aria2c",
                "created_at": time.time() - 30,
                "updated_at": time.time() - 10,
            }
        ]
        self.streams = [
            {
                "url": "https://cdn.example.com/live/master.m3u8",
                "type": "HLS Stream",
                "kind": "hls",
                "title": "Sample HLS Stream",
                "pageUrl": "https://example.com/watch",
                "resolution": "1080p",
                "size": "--",
                "time": int(time.time() * 1000),
            }
        ]
        self.sessions = []
        self.play_calls = []
        self.stop_calls = []


def start_mock_daemon(state: MockDaemonState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send(self, code, payload):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            origin = self.headers.get("Origin")
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            else:
                self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-AriaDM-Token")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth_ok(self, path):
            if path == "/api/health" or not state.require_token:
                return True
            return self.headers.get("X-AriaDM-Token") == state.require_token

        def do_OPTIONS(self):
            self._send(200, {})

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if not self._auth_ok(path):
                self._send(401, {"error": "unauthorized"})
                return
            with state.lock:
                if path == "/api/health":
                    self._send(200, {
                        "status": "ok",
                        "version": "2.1.0",
                        "pid": os.getpid(),
                        "uptime_s": 5,
                        "port": self.server.server_port,
                        "engines": {"ytdlp": "2026.10.26", "aria2c": "/usr/bin/aria2c", "ffmpeg": "/usr/bin/ffmpeg"},
                        "capabilities": list(state.settings["capabilities"]),
                        "players": [p["id"] for p in state.players],
                    })
                    return
                if path == "/api/system":
                    self._send(200, {
                        "download_dir": state.settings["download_dir"],
                        "disk": {"total": 500_000_000_000, "free": 120_000_000_000, "used": 380_000_000_000},
                        "home": "/home/user",
                        "tasks_path": "/tmp/tasks.json",
                        "settings_path": "/tmp/settings.json",
                    })
                    return
                if path == "/api/settings":
                    self._send(200, dict(state.settings))
                    return
                if path == "/api/tasks":
                    self._send(200, {"tasks": list(state.tasks)})
                    return
                if path == "/api/streams":
                    self._send(200, {"streams": list(state.streams)})
                    return
                if path == "/api/players":
                    self._send(200, {"players": list(state.players)})
                    return
                if path == "/api/play/sessions":
                    self._send(200, {"sessions": list(state.sessions), "last_log_path": "/tmp/play.log"})
                    return
            self._send(404, {"error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            if not self._auth_ok(path):
                self._send(401, {"error": "unauthorized"})
                return
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            with state.lock:
                if path == "/download":
                    url = (body.get("url") or "").strip()
                    if not url or url.startswith("-"):
                        self._send(400, {"error": "invalid url"})
                        return
                    tid = f"t-{len(state.tasks) + 1}"
                    state.tasks.append({
                        "id": tid,
                        "url": url,
                        "title": body.get("filename") or os.path.basename(url.split("?")[0]) or "Added Task",
                        "filename": body.get("filename") or "",
                        "file_path": "",
                        "progress": 25.0,
                        "size": "100.0 MB",
                        "speed": "5.0 MB/s",
                        "eta": "00:15",
                        "status": "downloading",
                        "kind": "archive" if url.endswith(".zip") else "video",
                        "engine": "aria2c",
                        "created_at": time.time(),
                        "updated_at": time.time(),
                    })
                    self._send(200, {"status": "ok", "task_id": tid})
                    return
                if path == "/api/batch_download":
                    urls = body.get("urls") or []
                    created = []
                    for u in urls:
                        if u.startswith("http"):
                            tid = f"b-{len(state.tasks) + 1}"
                            state.tasks.append({
                                "id": tid,
                                "url": u,
                                "title": os.path.basename(u) or "Batch",
                                "progress": 0.0,
                                "size": "--",
                                "speed": "Đang khởi tạo...",
                                "eta": "--",
                                "status": "starting",
                                "kind": "archive",
                                "engine": "aria2c",
                                "created_at": time.time(),
                                "updated_at": time.time(),
                            })
                            created.append(tid)
                    self._send(200, {"status": "ok", "task_ids": created, "created": len(created), "skipped": len(urls) - len(created)})
                    return
                if path == "/api/cancel_task":
                    for t in state.tasks:
                        if t["id"] == body.get("task_id"):
                            t["status"] = "cancelled"
                            t["speed"] = "Đã huỷ"
                    self._send(200, {"status": "ok"})
                    return
                if path == "/api/delete_task":
                    state.tasks = [t for t in state.tasks if t["id"] != body.get("task_id")]
                    self._send(200, {"status": "ok"})
                    return
                if path == "/api/clear_streams":
                    state.streams.clear()
                    self._send(200, {"status": "ok"})
                    return
                if path == "/api/settings":
                    state.settings.update(body)
                    self._send(200, dict(state.settings))
                    return
                if path == "/api/play":
                    state.play_calls.append(body)
                    sid = f"play-{len(state.sessions) + 1}"
                    player = body.get("player") or state.settings["player"]
                    if player == "auto":
                        player = "mpv"
                    state.sessions.append({
                        "id": sid,
                        "url": body.get("url", ""),
                        "file_path": body.get("file_path", ""),
                        "title": body.get("title", "Media"),
                        "player": player,
                        "pid": 4242,
                        "started_at": time.time(),
                        "state": "playing",
                        "warnings": [],
                    })
                    self._send(200, {"status": "ok", "session_id": sid, "player": player, "pid": 4242, "deduplicated": False, "warnings": []})
                    return
                if path == "/api/play/stop":
                    state.stop_calls.append(body)
                    if body.get("all"):
                        n = len(state.sessions)
                        state.sessions.clear()
                    else:
                        before = len(state.sessions)
                        state.sessions = [s for s in state.sessions if s["id"] != body.get("session_id")]
                        n = before - len(state.sessions)
                    self._send(200, {"status": "ok", "stopped": n})
                    return
            self._send(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


class ExtensionE2ETests(unittest.TestCase):
    def setUp(self):
        self.profile_dir = tempfile.mkdtemp(prefix="ariadm-e2e-prof-")
        self.daemon_state = MockDaemonState()
        self.server, self.server_thread = start_mock_daemon(self.daemon_state)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
            self.server_thread.join(timeout=2)
        except Exception:
            pass
        shutil.rmtree(self.profile_dir, ignore_errors=True)

    def test_extension_ui_full_flows(self):
        console_errors = []
        page_errors = []

        with sync_playwright() as p:
            exe = find_browser_executable()
            if exe and os.path.basename(exe).lower() == "msedge.exe":
                self.skipTest("Microsoft Edge blocks sideloaded --load-extension in automated E2E")
            if not exe and not os.path.exists(p.chromium.executable_path):
                self.skipTest("playwright chromium or brave/chrome binary required for extension E2E")
            launch_kwargs = {
                "headless": False,
                "args": [
                    "--headless=new",
                    "--no-sandbox",
                    f"--disable-extensions-except={EXT_DIR}",
                    f"--load-extension={EXT_DIR}",
                ],
            }
            if exe:
                launch_kwargs["executable_path"] = exe
            context = p.chromium.launch_persistent_context(self.profile_dir, **launch_kwargs)
            try:
                # Wait for MV3 service worker to extract extension ID
                sw = context.service_workers[0] if context.service_workers else context.wait_for_event("serviceworker", timeout=10000)
                ext_id = urlparse(sw.url).netloc
                self.assertTrue(ext_id)

                # Wait for first-install #/welcome page opened by onInstalled, or open app.html
                page = context.pages[-1] if len(context.pages) > 1 else context.new_page()
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

                page.goto(f"chrome-extension://{ext_id}/app.html#/welcome", wait_until="domcontentloaded")
                page.wait_for_selector("text=Chào mừng đến với AriaDM", timeout=5000)
                welcome_text = page.locator("#app-main").inner_text()
                self.assertIn("mpv/Celluloid/VLC", welcome_text)

                # Configure dynamic mock daemon URL in chrome.storage.local
                page.evaluate(
                    """async (baseUrl) => {
                        await chrome.storage.local.set({
                            ariadm_prefs: {
                                baseUrl,
                                token: "",
                                theme: "dark",
                                pollIntervalMs: 500,
                                lastRoute: "#/tasks",
                                keepLastRoute: true,
                                filters: { status: "all", category: "all" },
                                sort: { key: "created_at", dir: "desc" },
                                toasts: true,
                                welcomeShown: false
                            }
                        });
                    }""",
                    self.base_url,
                )
                page.reload(wait_until="domcontentloaded")
                page.click("button:has-text('Bắt đầu sử dụng AriaDM')")
                page.wait_for_function("() => window.location.hash === '#/tasks'")

                # 1. Online & XSS title safe (AC-02.4)
                page.locator("#health-pill").wait_for(timeout=5000)
                page.wait_for_function("() => document.querySelector('#health-pill')?.classList.contains('state-online')")
                row_text = page.locator("tr.task-row .task-title-text").first.inner_text()
                self.assertIn("<img src=x", row_text)
                self.assertIsNone(page.evaluate("() => window.__xssTriggered"))

                # 2. Add single URL (AC-03.1)
                page.click("#btn-add-url")
                page.locator("#modal-host input[type='url']").first.fill("https://cdn.example.com/archive.zip")
                page.click("#modal-host .modal-footer button.btn-primary")
                page.wait_for_selector("text=archive.zip", timeout=5000)

                # 3. Search filter (AC-02.2)
                page.fill("#search-input", "archive.zip")
                page.wait_for_timeout(300)
                self.assertEqual(page.locator("tr.task-row").count(), 1)
                page.fill("#search-input", "")
                page.wait_for_timeout(300)
                self.assertEqual(page.locator("tr.task-row").count(), 2)

                # 4. Cancel active task (AC-04.1)
                page.locator("tr.task-row", has_text="archive.zip").click()
                page.click(".toolbar button:has-text('Huỷ')")
                page.wait_for_selector("tr.task-row:has-text('cancelled')", timeout=5000)

                # 5. Streams Grabber, Play dropdown (single listener + dismiss), & Play mpv + Stop (FR-06, FR-25)
                page.goto(f"chrome-extension://{ext_id}/app.html#/streams", wait_until="domcontentloaded")
                page.wait_for_selector("text=Sample HLS Stream", timeout=5000)
                # Ensure polling re-renders do not stack document click listeners
                page.evaluate("""() => {
                    window.__docClickAdds = 0;
                    const orig = document.addEventListener.bind(document);
                    document.addEventListener = (type, ...rest) => {
                        if (type === "click") window.__docClickAdds += 1;
                        return orig(type, ...rest);
                    };
                }""")
                page.wait_for_timeout(1200)
                self.assertEqual(page.evaluate("() => window.__docClickAdds"), 0)
                page.click("#app-main .split-play-arrow")
                self.assertFalse(page.locator("#app-main .split-dropdown").is_hidden())
                page.click("h2")
                self.assertTrue(page.locator("#app-main .split-dropdown").is_hidden())
                page.click("#app-main .split-play-main")
                page.wait_for_selector("#app-main button:has-text('Đang phát (mpv)')", timeout=5000)
                self.assertEqual(len(self.daemon_state.play_calls), 1)
                page.click("#app-main button:has-text('Dừng')")
                page.wait_for_selector("#app-main .split-play-main", timeout=5000)
                self.assertEqual(len(self.daemon_state.stop_calls), 1)

                # 6. Settings & route persistence (AC-01.2, AC-07.3, FR-26)
                page.goto(f"chrome-extension://{ext_id}/app.html#/settings", wait_until="domcontentloaded")
                page.wait_for_selector("text=Cài đặt Phát media", timeout=5000)
                page.locator("input[name='default-player'][value='vlc']").check()
                page.click("#app-main button:has-text('Lưu cài đặt phát')")
                page.wait_for_timeout(300)
                self.assertEqual(self.daemon_state.settings["player"], "vlc")

                # Reopen without hash -> restores #/settings
                page.goto(f"chrome-extension://{ext_id}/app.html", wait_until="domcontentloaded")
                page.wait_for_function("() => window.location.hash === '#/settings'")

                # 7. Token 401 banner (AC-08.2)
                self.daemon_state.require_token = "need-token"
                page.click("#app-sidebar button:has-text('Cài đặt')")
                page.wait_for_selector("text=HTTP 401", timeout=5000)

                # 8. Offline banner (AC-08.1)
                self.server.shutdown()
                page.goto(f"chrome-extension://{ext_id}/app.html#/tasks", wait_until="domcontentloaded")
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("text=Không kết nối được daemon 8899", timeout=5000)

                self.assertEqual(page_errors, [])
                # Allow network fetch console noise only when server intentionally shut down at step 7/8
                csp_errors = [e for e in console_errors if "Content Security Policy" in e or "CSP" in e]
                self.assertEqual(csp_errors, [])
            finally:
                context.close()


if __name__ == "__main__":
    unittest.main()
