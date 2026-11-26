# -*- coding: utf-8 -*-
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from cli.browser_sniffer import BrowserSniffer, _looks_like_playlist, load_netscape_cookies
from cli.report import AriaDMError
from cli.sniffer_engine import VideoSniffer
from tests.fixture_server import base_url, start_server


class DirectUrlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start_server()
        cls.base = base_url(cls.server)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def make(self):
        return VideoSniffer(engine="http", allow_private=True, timeout=5, no_cache=True)

    def test_direct_master_playlist(self):
        result = self.make().resolve(f"{self.base}/master.m3u8")
        self.assertEqual(result.engine, "http")
        self.assertEqual([v.height for v in result.variants], [360, 720, 1080])

    def test_direct_media_playlist(self):
        result = self.make().resolve(f"{self.base}/v1080/index.m3u8")
        self.assertEqual(len(result.variants), 1)
        self.assertEqual(result.variants[0].kind, "hls")
        self.assertAlmostEqual(result.variants[0].duration, 17.5)

    def test_direct_file_does_not_fetch(self):
        # The URL does not need to exist: the resolver must not download a file
        # just to discover it is a direct file.
        result = self.make().resolve(f"{self.base}/not-there.mp4")
        self.assertEqual(result.variants[0].kind, "file")
        self.assertEqual(result.variants[0].ext, "mp4")

    def test_private_url_is_usage_error(self):
        sniffer = VideoSniffer(engine="http", timeout=5)
        with self.assertRaises(AriaDMError) as ctx:
            sniffer.resolve("http://127.0.0.1:1/x")
        self.assertEqual(ctx.exception.code, "USAGE")


class CookieFileTests(unittest.TestCase):
    def test_netscape_cookie_file(self):
        content = (
            "# Netscape HTTP Cookie File\n"
            "#HttpOnly_.example.com\tTRUE\t/\tTRUE\t1893456000\tsid\tsecret\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tlang\tvi\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as handle:
            handle.write(content)
            path = handle.name
        try:
            cookies = load_netscape_cookies(path)
        finally:
            os.unlink(path)
        self.assertEqual(len(cookies), 2)
        self.assertEqual(cookies[0]["name"], "sid")
        self.assertTrue(cookies[0]["httpOnly"])
        self.assertTrue(cookies[0]["secure"])
        self.assertEqual(cookies[0]["expires"], 1893456000)
        self.assertNotIn("expires", cookies[1])


class PersistentContextSessionTests(unittest.TestCase):
    def test_persistent_context_loads_storage_state_without_kwarg(self):
        tmp_dir = tempfile.mkdtemp(prefix="ariadm-state-test-")
        state_path = os.path.join(tmp_dir, "state.json")
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({
                "cookies": [{"name": "cf_clearance", "value": "ok", "domain": ".example.com", "path": "/"}],
                "origins": [{"origin": "https://example.com", "localStorage": [{"name": "k", "value": "v"}]}],
            }, f)

        seen_kwargs = {}
        added_cookies = []
        init_scripts = []

        class FakeContext:
            def add_cookies(self, c):
                added_cookies.extend(c)

            def add_init_script(self, s):
                init_scripts.append(s)

            def route(self, *a, **k):
                pass

            def close(self):
                pass

        class FakeChromium:
            def launch_persistent_context(self, **kwargs):
                seen_kwargs.update(kwargs)
                self.assert_not_in_storage_state(kwargs)
                return FakeContext()

            def assert_not_in_storage_state(self, kwargs):
                if "storage_state" in kwargs:
                    raise TypeError("unexpected keyword argument 'storage_state'")

        class FakePwInstance:
            def __init__(self):
                self.chromium = FakeChromium()

            def stop(self):
                pass

        class FakePwStarter:
            def start(self):
                return FakePwInstance()

        sniffer = BrowserSniffer(profile_dir=os.path.join(tmp_dir, "prof"), storage_state=state_path)
        try:
            with mock.patch("cli.browser_sniffer._load_sync_playwright", return_value=lambda: FakePwStarter()):
                sniffer._start(headless=True)
            self.assertNotIn("storage_state", seen_kwargs)
            self.assertEqual(len(added_cookies), 1)
            self.assertEqual(added_cookies[0]["name"], "cf_clearance")
            self.assertEqual(len(init_scripts), 1)
            self.assertTrue(sniffer._session_used)
        finally:
            sniffer.close()
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_looks_like_playlist_and_block_media_default(self):
        self.assertEqual(_looks_like_playlist("https://cdn.ex/stream.vl", ""), "hls")
        self.assertEqual(_looks_like_playlist("https://cdn.ex/hls/manifest?id=1", ""), "hls")
        self.assertIsNone(_looks_like_playlist("https://site.ex/manifest.json", "application/json"))
        s = BrowserSniffer()
        self.assertFalse(s._block_media)


if __name__ == "__main__":
    unittest.main()
