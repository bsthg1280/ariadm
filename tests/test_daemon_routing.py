# -*- coding: utf-8 -*-
"""Daemon URL routing / argv safety tests (no network, no real downloads)."""

import os
import sys
import tempfile
import unittest
from unittest import mock

# The daemon module loads the persisted task store at import time, so keep the
# tests away from the real ~/.cache/ariadm/tasks.json and ~/.config/ariadm.
os.environ.setdefault("ARIADM_CACHE_DIR", tempfile.mkdtemp(prefix="ariadm-daemon-test-"))
os.environ.setdefault("ARIADM_CONFIG_DIR", tempfile.mkdtemp(prefix="ariadm-daemon-cfg-"))

from daemon import server as srv  # noqa: E402


class FakeProc:
    def __init__(self):
        self.stdout = []
        self.returncode = 0

    def wait(self):
        return self.returncode


class UrlClassificationTests(unittest.TestCase):
    def test_hls_detection_ignores_plain_vl_substring(self):
        self.assertTrue(srv._is_hls_url("https://cdn.example.com/master.m3u8?token=1"))
        self.assertTrue(srv._is_hls_url("https://cdn.example.com/index.vl"))
        self.assertFalse(srv._is_hls_url("https://www.vlive.tv/video/123"))

    def test_dash_detection(self):
        self.assertTrue(srv._is_dash_url("https://cdn.example.com/manifest.mpd"))
        self.assertFalse(srv._is_dash_url("https://cdn.example.com/mp3"))

    def test_torrent_detection(self):
        self.assertTrue(srv._is_torrent_url("magnet:?xt=urn:btih:" + "a" * 40))
        self.assertTrue(srv._is_torrent_url("https://example.com/file.torrent"))
        self.assertFalse(srv._is_torrent_url("https://example.com/file.zip"))

    def test_valid_task_url_blocks_option_like_strings(self):
        self.assertTrue(srv._valid_task_url("https://example.com/a.zip"))
        self.assertTrue(srv._valid_task_url("ftp://example.com/a.zip"))
        self.assertTrue(srv._valid_task_url("magnet:?xt=urn:btih:" + "a" * 40))
        self.assertFalse(srv._valid_task_url("--exec=touch /tmp/pwned"))
        self.assertFalse(srv._valid_task_url("file:///etc/passwd"))
        self.assertFalse(srv._valid_task_url("magnet:"))

    def test_cookie_header_cannot_inject_lines(self):
        self.assertEqual(srv._clean_header_value("a=b\r\nX-Evil: 1"), "a=b X-Evil: 1")

    def test_task_ids_do_not_collide(self):
        ids = {srv._new_task_id() for _ in range(200)}
        self.assertEqual(len(ids), 200)

    def test_stop_proc_kills_process_group(self):
        import subprocess
        from cli import compat
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            **compat.popen_detached_kwargs(True),
        )
        try:
            srv._stop_proc(proc)
            proc.wait(timeout=5)
            self.assertIsNotNone(proc.returncode)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


class DownloadRoutingTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="ariadm-daemon-home-")
        self.orig_home = os.environ.get("HOME")
        os.environ["HOME"] = self.home
        self.calls = []
        self.fake = FakeProc()

    def tearDown(self):
        if self.orig_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.orig_home

    def _run(self, task_id, url, filename="", cookies=""):
        def fake_popen(argv, **kwargs):
            self.calls.append(argv)
            return self.fake

        with mock.patch("cli.engine_router.shutil.which", side_effect=lambda n: f"/usr/bin/{n}"), \
                mock.patch("daemon.server.shutil.which", side_effect=lambda n: f"/usr/bin/{n}"), \
                mock.patch("daemon.server.subprocess.Popen", side_effect=fake_popen), \
                mock.patch("daemon.server.task_store.upsert_task", lambda *a, **k: {}):
            srv.TASKS[task_id] = {
                "id": task_id, "url": url, "title": "test",
                "status": "starting", "file_path": "",
            }
            srv.run_download_task(task_id, url, filename=filename, cookies=cookies)
        return self.calls

    def test_magnet_uses_aria2c_without_seeding(self):
        magnet = "magnet:?xt=urn:btih:" + "a" * 40
        calls = self._run("t-magnet", magnet)
        argv = calls[0]
        self.assertEqual(argv[0], "/usr/bin/aria2c")
        self.assertIn("--seed-time=0", argv)
        self.assertIn("--bt-enable-lpd=true", argv)
        self.assertEqual(argv[-1], magnet)
        self.assertEqual(srv.TASKS["t-magnet"]["engine"], "aria2c")
        self.assertEqual(srv.TASKS["t-magnet"]["kind"], "torrent")

    def test_torrent_url_forwards_cookies(self):
        calls = self._run(
            "t-torrent", "https://example.com/file.torrent", cookies="sid=abc"
        )
        argv = calls[0]
        self.assertEqual(argv[0], "/usr/bin/aria2c")
        self.assertIn("Cookie: sid=abc", argv)
        self.assertIn("--seed-time=0", argv)

    def test_hls_uses_ytdlp_native_fragments(self):
        argv = self._run("t-hls", "https://cdn.example.com/master.m3u8")[0]
        self.assertEqual(argv[0], "/usr/bin/yt-dlp")
        self.assertIn("--hls-prefer-native", argv)
        self.assertIn("-N", argv)

    def test_youtube_enables_ejs_component(self):
        argv = self._run("t-yt", "https://www.youtube.com/watch?v=abc")[0]
        self.assertEqual(argv[0], "/usr/bin/yt-dlp")
        self.assertIn("ejs:github", argv)

    def test_direct_archive_uses_aria2c(self):
        argv = self._run("t-zip", "https://example.com/file.zip", filename="a.zip")[0]
        self.assertEqual(argv[0], "/usr/bin/aria2c")
        self.assertIn("-x16", argv)
        self.assertNotIn("--seed-time=0", argv)

    def test_invalid_url_never_spawns_process(self):
        calls = self._run("t-bad", "--exec=touch /tmp/pwned")
        self.assertEqual(calls, [])
        self.assertEqual(srv.TASKS["t-bad"]["status"], "error")


if __name__ == "__main__":
    unittest.main()
