# -*- coding: utf-8 -*-
"""Unit & integration tests for Daemon Play API (FR-24, FR-26)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

os.environ.setdefault("ARIADM_CACHE_DIR", tempfile.mkdtemp(prefix="ariadm-play-cache-"))
os.environ.setdefault("ARIADM_CONFIG_DIR", tempfile.mkdtemp(prefix="ariadm-play-cfg-"))

from cli import paths  # noqa: E402
from daemon import play as daemon_play  # noqa: E402
from daemon import server as srv  # noqa: E402


class FakePlayerProc:
    _next_pid = 90000

    def __init__(self):
        FakePlayerProc._next_pid += 1
        self.pid = FakePlayerProc._next_pid
        self.returncode = None
        self._done = threading.Event()

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0
        self._done.set()

    def kill(self):
        self.returncode = -9
        self._done.set()

    def wait(self, timeout=None):
        if not self._done.wait(timeout=timeout):
            raise subprocess.TimeoutExpired(cmd="player", timeout=timeout)
        return self.returncode


class DaemonPlayTests(unittest.TestCase):
    def setUp(self):
        self.tmp_cache = tempfile.mkdtemp(prefix="ariadm-play-test-cache-")
        self.tmp_cfg = tempfile.mkdtemp(prefix="ariadm-play-test-cfg-")
        self.tmp_home = tempfile.mkdtemp(prefix="ariadm-play-test-home-")
        os.makedirs(os.path.join(self.tmp_home, "Downloads"), exist_ok=True)

        self.orig_env = {
            k: os.environ.get(k)
            for k in ("ARIADM_CACHE_DIR", "ARIADM_CONFIG_DIR", "HOME", "USERPROFILE", "DISPLAY", "WAYLAND_DISPLAY", "ARIADM_TOKEN")
        }
        os.environ["ARIADM_CACHE_DIR"] = self.tmp_cache
        os.environ["ARIADM_CONFIG_DIR"] = self.tmp_cfg
        os.environ["HOME"] = self.tmp_home
        os.environ["USERPROFILE"] = self.tmp_home
        os.environ["DISPLAY"] = ":0"
        os.environ.pop("ARIADM_TOKEN", None)

        with daemon_play._play_lock:
            daemon_play._sessions.clear()
            daemon_play._player_cache["ts"] = 0.0
            daemon_play._player_cache["players"] = []
            daemon_play._last_log_path = ""
            daemon_play._last_log_cleanup_ts = 0.0

        self.server = srv.create_server("127.0.0.1", 0)
        self.port = self.server.server_port
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        daemon_play.shutdown_all_sessions()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        for k, v in self.orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp_cache, ignore_errors=True)
        shutil.rmtree(self.tmp_cfg, ignore_errors=True)
        shutil.rmtree(self.tmp_home, ignore_errors=True)

    def _req(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(f"{self.base}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="ignore")
            return err.code, json.loads(raw) if raw else {}

    def test_infer_kind_and_build_argv_security(self):
        self.assertEqual(daemon_play.infer_media_kind("https://cdn.example/master.m3u8", None), "hls")
        self.assertEqual(daemon_play.infer_media_kind("https://cdn.example/manifest.mpd", None), "dash")
        self.assertEqual(daemon_play.infer_media_kind("https://cdn.example/movie.mp4", None), "file")
        self.assertEqual(daemon_play.infer_media_kind("https://www.youtube.com/watch?v=1", None), "page")
        self.assertEqual(daemon_play.infer_media_kind(None, "/home/u/a.mkv"), "file")

        argv = daemon_play.build_player_argv(
            player_id="mpv",
            player_path="/usr/bin/mpv",
            target="https://cdn.example/master.m3u8",
            is_local=False,
            kind="hls",
            title="-evil\x07title",
            referer="https://example.com",
            ua="Agent/1.0",
            cookies="secret_session=xyz",
            start=15,
            audio_only=True,
            header_file="/tmp/hdr.conf",
        )
        joined = " ".join(argv)
        self.assertNotIn("secret_session", joined)
        self.assertIn("--include=/tmp/hdr.conf", argv)
        self.assertIn("--vid=no", argv)
        self.assertIn("--start=15", argv)
        self.assertNotIn("\x07", joined)

        cel_argv = daemon_play.build_player_argv(
            player_id="celluloid",
            player_path="/usr/bin/celluloid",
            target="https://cdn.example/master.m3u8",
            is_local=False,
            kind="hls",
            title="Test",
            cookies="secret_session=xyz",
            start=10,
            audio_only=True,
            header_file="/tmp/hdr.conf",
        )
        self.assertIn("--new-window", cel_argv)
        self.assertIn("--mpv-include=/tmp/hdr.conf", cel_argv)
        self.assertIn("--mpv-vid=no", cel_argv)
        self.assertIn("--mpv-start=10", cel_argv)
        self.assertNotIn("secret_session", " ".join(cel_argv))

    def test_detect_players_cache_and_refresh(self):
        calls = []

        def fake_which(name):
            calls.append(name)
            return "/usr/bin/mpv" if name == "mpv" else None

        with mock.patch("daemon.play.shutil.which", side_effect=fake_which), \
                mock.patch("daemon.play._extract_version", return_value="0.38.0"):
            p1 = daemon_play.detect_players()
            p2 = daemon_play.detect_players()
            self.assertEqual(len(p1), 1)
            self.assertEqual(p1[0]["id"], "mpv")
            self.assertEqual(len(p2), 1)
            # Second call hits 60s cache (4 which checks only on first call: mpv, celluloid, vlc, cvlc)
            self.assertEqual(len(calls), 4)

            code, res = self._req("GET", "/api/players?refresh=1")
            self.assertEqual(code, 200)
            self.assertEqual(len(res["players"]), 1)
            self.assertEqual(len(calls), 8)

    def test_play_mpv_hls_cookies_dedup_limit_and_stop(self):
        spawned_argvs = []
        fake_procs = []

        def fake_popen(argv, **kwargs):
            spawned_argvs.append(argv)
            p = FakePlayerProc()
            fake_procs.append(p)
            return p

        players = [
            {"id": "mpv", "path": "/usr/bin/mpv", "version": "0.38.0", "capabilities": ["hls", "dash", "page", "cookies", "audio_only"]},
            {"id": "vlc", "path": "/usr/bin/vlc", "version": "3.0.21", "capabilities": ["hls", "audio_only"]},
        ]

        with mock.patch("daemon.play.detect_players", return_value=players), \
                mock.patch("daemon.play.subprocess.Popen", side_effect=fake_popen), \
                mock.patch("daemon.play.compat.terminate_process_tree", return_value=None):
            code, res = self._req("POST", "/api/play", {
                "url": "https://cdn.example.com/master.m3u8",
                "referer": "https://example.com/watch\r\nX-Evil: 1",
                "cookies": "sid=supersecret",
                "ua": "Mozilla/5.0",
                "title": "Test HLS",
            })
            self.assertEqual(code, 200)
            self.assertEqual(res["player"], "mpv")
            self.assertFalse(res["deduplicated"])
            sid = res["session_id"]

            # Cookie must NOT be in argv; header include file must be 0600
            argv = spawned_argvs[0]
            self.assertNotIn("supersecret", " ".join(argv))
            inc = [a for a in argv if a.startswith("--include=")][0].split("=", 1)[1]
            self.assertTrue(os.path.exists(inc))
            if sys.platform != "win32":
                self.assertEqual(os.stat(inc).st_mode & 0o777, 0o600)
            with open(inc, encoding="utf-8") as hdr_f:
                content = hdr_f.read()
            self.assertIn("Cookie: sid=supersecret", content)
            self.assertNotIn("\r", content)

            # Deduplicate same url + player
            code, dup = self._req("POST", "/api/play", {
                "url": "https://cdn.example.com/master.m3u8",
                "player": "mpv",
            })
            self.assertEqual(code, 200)
            self.assertTrue(dup["deduplicated"])
            self.assertEqual(dup["session_id"], sid)

            # Sessions list
            code, sess = self._req("GET", "/api/play/sessions")
            self.assertEqual(code, 200)
            self.assertEqual(len(sess["sessions"]), 1)
            self.assertEqual(sess["sessions"][0]["id"], sid)

            # Max players limit (default 3) -> 4th returns 409
            self._req("POST", "/api/play", {"url": "https://cdn.example.com/2.mp4"})
            self._req("POST", "/api/play", {"url": "https://cdn.example.com/3.mp4"})
            code, err409 = self._req("POST", "/api/play", {"url": "https://cdn.example.com/4.mp4"})
            self.assertEqual(code, 409)
            self.assertEqual(err409["code"], "TOO_MANY_SESSIONS")

            # Stop first session -> header file deleted
            with mock.patch("daemon.play._terminate_session_proc", side_effect=lambda s: (
                s["proc"].terminate(),
                daemon_play._remove_file_silent(s.get("header_file")),
            )):
                code, stop_res = self._req("POST", "/api/play/stop", {"session_id": sid})
                self.assertEqual(code, 200)
                self.assertEqual(stop_res["stopped"], 1)
                self.assertFalse(os.path.exists(inc))

                code, stop_missing = self._req("POST", "/api/play/stop", {"session_id": "nonexistent"})
                self.assertEqual(code, 404)

    def test_play_vlc_warnings_and_page_resolution(self):
        players = [
            {"id": "vlc", "path": "/usr/bin/vlc", "version": "3.0.21", "capabilities": ["hls", "audio_only"]},
        ]

        def fake_popen(argv, **kwargs):
            return FakePlayerProc()

        with mock.patch("daemon.play.detect_players", return_value=players), \
                mock.patch("daemon.play.subprocess.Popen", side_effect=fake_popen):
            # Cookie warning on VLC
            code, res = self._req("POST", "/api/play", {
                "url": "https://cdn.example.com/manifest.mpd",
                "cookies": "auth=1",
                "player": "vlc",
            })
            self.assertEqual(code, 200)
            self.assertIn("COOKIE_UNSUPPORTED", res["warnings"])
            self.assertIn("DASH_BEST_EFFORT", res["warnings"])

            # Page URL on VLC -> yt-dlp -g -f b failure -> 422 NO_COMBINED_FORMAT
            with mock.patch("daemon.play._resolve_vlc_page_url", side_effect=daemon_play.PlayError(422, "NO_COMBINED_FORMAT", "no format")):
                code, err = self._req("POST", "/api/play", {
                    "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "player": "vlc",
                })
                self.assertEqual(code, 422)
                self.assertEqual(err["code"], "NO_COMBINED_FORMAT")

    def test_play_error_cases_display_player_allowlist_and_schemes(self):
        # Magnet -> 400 UNSUPPORTED_MEDIA
        code, err = self._req("POST", "/api/play", {"url": "magnet:?xt=urn:btih:" + "a" * 40})
        self.assertEqual(code, 400)
        self.assertEqual(err["code"], "UNSUPPORTED_MEDIA")

        # Option-like URL -> 400 INVALID_REQUEST
        code, err = self._req("POST", "/api/play", {"url": "--exec=id"})
        self.assertEqual(code, 400)
        self.assertEqual(err["code"], "INVALID_REQUEST")

        # File outside allowlist -> 403 PATH_FORBIDDEN
        outside_sys = r"C:\Windows\System32\drivers\etc\hosts" if sys.platform == "win32" else "/etc/passwd"
        code, err = self._req("POST", "/api/play", {"file_path": outside_sys})
        self.assertEqual(code, 403)
        self.assertEqual(err["code"], "PATH_FORBIDDEN")

        # Missing file inside allowlist -> 404 FILE_NOT_FOUND
        code, err = self._req("POST", "/api/play", {"file_path": os.path.join(self.tmp_home, "Downloads", "nope.mp4")})
        self.assertEqual(code, 404)
        self.assertEqual(err["code"], "FILE_NOT_FOUND")

        # No player -> 404 NO_PLAYER
        with mock.patch("daemon.play.detect_players", return_value=[]):
            code, err = self._req("POST", "/api/play", {"url": "https://example.com/v.mp4"})
            self.assertEqual(code, 404)
            self.assertEqual(err["code"], "NO_PLAYER")

        # No DISPLAY / WAYLAND_DISPLAY -> 422 NO_DISPLAY (Linux/POSIX)
        os.environ.pop("DISPLAY", None)
        os.environ.pop("WAYLAND_DISPLAY", None)
        with mock.patch("daemon.play.compat.IS_WINDOWS", False):
            code, err = self._req("POST", "/api/play", {"url": "https://example.com/v.mp4"})
        self.assertEqual(code, 422)
        self.assertEqual(err["code"], "NO_DISPLAY")

    def test_vlc_capabilities_and_reap_orphan_sessions(self):
        with mock.patch("daemon.play.shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n == "vlc" else None), \
                mock.patch("daemon.play._extract_version", return_value="3.0.21"):
            players = daemon_play.detect_players(force=True)
            self.assertEqual(len(players), 1)
            self.assertEqual(players[0]["capabilities"], ["hls", "dash", "page", "audio_only"])

        play_dir = paths.ensure_dir(paths.play_log_dir(), mode=0o700)
        orphan_hdr = str(play_dir / "deadbeef.headers.conf")
        stale_hdr = str(play_dir / "stalehdr.headers.conf")
        with open(orphan_hdr, "w", encoding="utf-8") as f:
            f.write('referrer="https://example.com"\n')
        with open(stale_hdr, "w", encoding="utf-8") as f:
            f.write('referrer="https://stale.example.com"\n')

        from cli import compat
        spawn_kw = compat.popen_detached_kwargs(True)
        orphan_proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)", "--marker", orphan_hdr],
            **spawn_kw,
        )
        unrelated_proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)", "--other"],
            **spawn_kw,
        )
        try:
            orphan_pgid = os.getpgid(orphan_proc.pid) if hasattr(os, "getpgid") else None
            unrelated_pgid = os.getpgid(unrelated_proc.pid) if hasattr(os, "getpgid") else None
            with open(play_dir / "deadbeef.session.json", "w", encoding="utf-8") as f:
                json.dump({
                    "id": "deadbeef",
                    "pid": orphan_proc.pid,
                    "pgid": orphan_pgid,
                    "player": "python",
                    "player_path": sys.executable,
                    "header_file": orphan_hdr,
                    "target": "https://example.com/v.m3u8",
                }, f)
            # Stale record pointing to an unrelated process (PID reuse simulation) must NOT kill unrelated_proc
            with open(play_dir / "reusedpid.session.json", "w", encoding="utf-8") as f:
                json.dump({
                    "id": "reusedpid",
                    "pid": unrelated_proc.pid,
                    "pgid": unrelated_pgid,
                    "player": "mpv",
                    "player_path": "/usr/bin/mpv",
                    "header_file": "/tmp/does-not-exist",
                    "target": "https://example.com/other.m3u8",
                }, f)

            reaped = daemon_play.reap_orphan_sessions()
            self.assertEqual(reaped, 1)
            orphan_proc.wait(timeout=4)
            self.assertIsNotNone(orphan_proc.returncode)
            self.assertIsNone(unrelated_proc.poll())
            self.assertFalse(os.path.exists(orphan_hdr))
            self.assertFalse(os.path.exists(stale_hdr))
            self.assertFalse(os.path.exists(play_dir / "deadbeef.session.json"))
            self.assertFalse(os.path.exists(play_dir / "reusedpid.session.json"))
        finally:
            for p in (orphan_proc, unrelated_proc):
                if p.poll() is None:
                    p.kill()
                    p.wait()

    def test_subtitle_vtt_to_srt_preload_play_and_download_endpoint(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from daemon import subtitles as daemon_subtitles

        vtt_payload = (
            "WEBVTT\n\n"
            "NOTE comment block\n\n"
            "00:01.200 --> 00:03.500 align:start\n"
            "<c.cyan>Xin chào</c>\n\n"
            "00:05.000 --> 00:07.250\n"
            "Thế giới\n"
        ).encode("utf-8")
        sub_m3u8 = b"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10.0,\n/sub/seg1.vtt\n#EXT-X-ENDLIST\n"

        class SubHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                if self.path == "/sub/vi.vtt":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/vtt; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(vtt_payload)
                elif self.path == "/sub/sub.m3u8":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.end_headers()
                    self.wfile.write(sub_m3u8)
                elif self.path == "/sub/seg1.vtt":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/vtt")
                    self.end_headers()
                    self.wfile.write(vtt_payload)
                else:
                    self.send_response(404)
                    self.end_headers()

        srv_sub = HTTPServer(("127.0.0.1", 0), SubHandler)
        t_sub = threading.Thread(target=srv_sub.serve_forever, daemon=True)
        t_sub.start()
        base_sub = f"http://127.0.0.1:{srv_sub.server_port}"

        spawned_argvs = []
        players = [
            {"id": "mpv", "path": "/usr/bin/mpv", "version": "0.38.0", "capabilities": ["hls", "dash", "page", "cookies", "audio_only"]},
            {"id": "celluloid", "path": "/usr/bin/celluloid", "version": "0.30", "capabilities": ["hls", "dash", "page", "cookies", "audio_only"]},
            {"id": "vlc", "path": "/usr/bin/vlc", "version": "3.0.21", "capabilities": ["hls", "dash", "page", "audio_only"]},
        ]

        try:
            with mock.patch("daemon.play.detect_players", return_value=players), \
                    mock.patch("daemon.play.subprocess.Popen", side_effect=lambda argv, **kw: (spawned_argvs.append(argv), FakePlayerProc())[1]), \
                    mock.patch("daemon.play.compat.terminate_process_tree", return_value=None):
                # 1. Play with mpv + subtitle_url (VTT -> SRT pre-downloaded)
                c1, r1 = self._req("POST", "/api/play", {
                    "url": "https://cdn.example.com/v1.mp4",
                    "subtitle_url": f"{base_sub}/sub/vi.vtt",
                    "player": "mpv",
                })
                self.assertEqual(c1, 200)
                sub_file = r1.get("subtitle_file", "")
                self.assertTrue(sub_file.endswith(".srt") and os.path.isfile(sub_file))
                srt_text = open(sub_file, encoding="utf-8").read()
                self.assertIn("00:00:01,200 --> 00:00:03,500", srt_text)
                self.assertIn("Xin chào", srt_text)
                self.assertNotIn("<c.cyan>", srt_text)
                self.assertIn(f"--sub-file={sub_file}", spawned_argvs[-1])

                # 2. Play with celluloid -> --mpv-sub-file=
                c2, r2 = self._req("POST", "/api/play", {
                    "url": "https://cdn.example.com/v2.mp4",
                    "subtitle_url": f"{base_sub}/sub/vi.vtt",
                    "player": "celluloid",
                })
                self.assertEqual(c2, 200)
                self.assertIn(f"--mpv-sub-file={r2['subtitle_file']}", spawned_argvs[-1])

                # 3. Play with broken subtitle URL -> still plays with SUBTITLE_FETCH_FAILED warning
                c3, r3 = self._req("POST", "/api/play", {
                    "url": "https://cdn.example.com/v3.mp4",
                    "subtitle_url": f"{base_sub}/sub/missing.vtt",
                    "player": "vlc",
                })
                self.assertEqual(c3, 200)
                self.assertIn("SUBTITLE_FETCH_FAILED", r3["warnings"])

            # 4. Pre-download subtitle directly to user Download directory (including HLS subtitle playlist)
            code_dl, dl_res = self._req("POST", "/api/download_subtitle", {
                "url": f"{base_sub}/sub/sub.m3u8",
                "title": "Harry Potter",
                "lang": "vi",
            })
            self.assertEqual(code_dl, 200)
            self.assertEqual(dl_res["format"], "srt")
            self.assertTrue(dl_res["file_path"].endswith("Harry Potter.vi.srt"))
            self.assertTrue(os.path.isfile(dl_res["file_path"]))
            self.assertIn("1\n00:00:01,200 --> 00:00:03,500\nXin chào", open(dl_res["file_path"], encoding="utf-8").read())

            # Quick unit check for pure VTT converter
            self.assertIn("2\n00:00:05,000 --> 00:00:07,250\nThế giới", daemon_subtitles.vtt_to_srt(vtt_payload.decode("utf-8")))
        finally:
            srv_sub.shutdown()
            srv_sub.server_close()

    def test_browser_ua_omitted_logging_and_7day_cleanup(self):
        import time

        spawned_argvs = []
        fake_procs = []

        def fake_popen(argv, **kwargs):
            spawned_argvs.append((argv, kwargs))
            p = FakePlayerProc()
            fake_procs.append(p)
            return p

        players = [
            {"id": "mpv", "path": "/usr/bin/mpv", "version": "0.41.0", "capabilities": ["hls", "dash", "page", "cookies", "audio_only"]},
        ]

        with mock.patch("daemon.play.detect_players", return_value=players), \
                mock.patch("daemon.play.subprocess.Popen", side_effect=fake_popen), \
                mock.patch("daemon.play.compat.terminate_process_tree", return_value=None):
            # 1. Chrome UA must NOT be written to headers.conf (avoids Cloudflare JA3/UA mismatch),
            #    while referer and cookies stay intact.
            chrome_ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            code, res = self._req("POST", "/api/play", {
                "url": "https://c.surrit.com/123/video.m3u8",
                "referer": "https://missav.ws/vi/cen-031-uncensored-leak",
                "cookies": "__cf_bm=abc123",
                "ua": chrome_ua,
                "player": "mpv",
            })
            self.assertEqual(code, 200)
            argv, popen_kw = spawned_argvs[-1]
            self.assertIn("--term-status-msg=", argv)
            self.assertNotIn("--no-terminal", argv)
            self.assertEqual(popen_kw.get("stdin"), subprocess.DEVNULL)
            inc = [a for a in argv if a.startswith("--include=")][0].split("=", 1)[1]
            with open(inc, encoding="utf-8") as hdr_f:
                hdr_text = hdr_f.read()
            self.assertNotIn("user-agent=", hdr_text)
            self.assertIn('referrer="https://missav.ws/vi/cen-031-uncensored-leak"', hdr_text)
            self.assertIn('http-header-fields="Cookie: __cf_bm=abc123"', hdr_text)

            # Log file must start with sanitized metadata and capture abnormal exit
            log_path = daemon_play.last_play_log_path()
            self.assertTrue(os.path.isfile(log_path))
            fake_procs[-1].returncode = 2
            fake_procs[-1]._done.set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and daemon_play.list_sessions():
                time.sleep(0.02)
            with open(log_path, encoding="utf-8") as log_f:
                log_text = log_f.read()
            self.assertIn("[ariadm]", log_text)
            self.assertIn("start player=mpv", log_text)
            self.assertIn("exited (exit code 2)", log_text)
            self.assertNotIn("__cf_bm=abc123", log_text)

            # 2. Only browser UA without referer/cookies -> no empty headers.conf created
            code2, _ = self._req("POST", "/api/play", {
                "url": "https://cdn.example.com/only-ua.m3u8",
                "ua": chrome_ua,
                "player": "mpv",
            })
            self.assertEqual(code2, 200)
            argv2, _ = spawned_argvs[-1]
            self.assertFalse(any(a.startswith("--include=") for a in argv2))

            # 3. Non-browser custom UA is preserved
            code3, _ = self._req("POST", "/api/play", {
                "url": "https://cdn.example.com/custom-ua.m3u8",
                "ua": "CustomStreamClient/2.0",
                "player": "mpv",
            })
            self.assertEqual(code3, 200)
            argv3, _ = spawned_argvs[-1]
            inc3 = [a for a in argv3 if a.startswith("--include=")][0].split("=", 1)[1]
            with open(inc3, encoding="utf-8") as hdr3_f:
                self.assertIn('user-agent="CustomStreamClient/2.0"', hdr3_f.read())

        # 4. 7-day periodic log cleanup removes old logs (>7d) and keeps fresh logs
        play_dir = paths.ensure_dir(paths.play_log_dir(), mode=0o700)
        old_log = play_dir / "old00001.log"
        fresh_log = play_dir / "fresh001.log"
        old_log.write_text("old", encoding="utf-8")
        fresh_log.write_text("fresh", encoding="utf-8")
        now_ts = time.time()
        os.utime(old_log, (now_ts - 8 * 86400, now_ts - 8 * 86400))
        os.utime(fresh_log, (now_ts - 2 * 86400, now_ts - 2 * 86400))

        removed = daemon_play.cleanup_old_play_logs(max_age_days=7, now=now_ts)
        self.assertGreaterEqual(removed, 1)
        self.assertFalse(old_log.exists())
        self.assertTrue(fresh_log.exists())


if __name__ == "__main__":
    unittest.main()
