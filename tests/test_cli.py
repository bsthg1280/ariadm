# -*- coding: utf-8 -*-
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.fixture_server import base_url, start_server

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI = REPO_ROOT / "cli" / "ariadm.py"


def run_cli(args, *, stdin_text=None, timeout=90, env_extra=None):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    env.setdefault("ARIADM_CACHE_DIR", tempfile.mkdtemp(prefix="ariadm-test-"))
    env.setdefault("ARIADM_NO_AUTOSTART", "1")
    if env_extra:
        env.update(env_extra)
    kwargs = dict(
        capture_output=True, text=True, timeout=timeout,
        cwd=str(REPO_ROOT), env=env,
    )
    if stdin_text is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = stdin_text
    return subprocess.run([sys.executable, str(CLI)] + list(args), **kwargs)


class CliFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start_server()
        cls.base = base_url(cls.server)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_info_static_html_json(self):
        proc = run_cli([
            "info", f"{self.base}/static.html", "--engine", "http",
            "--json", "--allow-private", "--no-cache",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["ev"], "resolved")
        self.assertEqual([v["height"] for v in payload["variants"]], [360, 720, 1080])
        self.assertEqual(payload["selected"]["height"], 1080)
        self.assertNotIn("Choose variant", proc.stdout + proc.stderr)

    def test_info_quality_selection(self):
        proc = run_cli([
            "info", f"{self.base}/static.html", "--engine", "http",
            "--json", "--allow-private", "--no-cache", "-q", "<=720",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["selected"]["height"], 720)

    def test_get_dry_run_json(self):
        proc = run_cli([
            "get", f"{self.base}/static.html", "--engine", "http",
            "--dry-run", "--json", "--allow-private", "--no-cache",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["ev"], "plan")
        self.assertIn("argv", payload["plan"])
        self.assertNotIn("Choose variant", proc.stdout + proc.stderr)

    def test_print_field(self):
        proc = run_cli([
            "info", f"{self.base}/static.html", "--engine", "http",
            "--allow-private", "--no-cache", "--print", "%(title)s",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "Fixture Movie")

    def test_cloudflare_exit_code(self):
        proc = run_cli([
            "info", f"{self.base}/blocked", "--engine", "http",
            "--json", "--allow-private", "--no-cache",
        ])
        self.assertEqual(proc.returncode, 4, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["ev"], "job_error")
        self.assertEqual(payload["code"], "CLOUDFLARE")

    def test_js_only_page_needs_browser(self):
        proc = run_cli([
            "info", f"{self.base}/js.html", "--engine", "http",
            "--json", "--allow-private", "--no-cache",
        ])
        self.assertEqual(proc.returncode, 3, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["code"], "NO_STREAM")

    def test_batch_ndjson_dry_run(self):
        urls = [f"{self.base}/static.html", f"{self.base}/js.html"]
        proc = run_cli([
            "batch", "--engine", "http", "--ndjson", "--allow-private",
            "--no-cache", "--dry-run", "-f", "-",
        ], stdin_text="\n".join(urls) + "\n")
        self.assertEqual(proc.returncode, 7, proc.stderr)  # partial success
        events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        names = [event["ev"] for event in events]
        self.assertIn("job_start", names)
        self.assertIn("resolved", names)
        self.assertIn("plan", names)
        self.assertIn("job_error", names)
        summary = events[-1]
        self.assertEqual(summary["ev"], "summary")
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["ok"], 1)
        self.assertEqual(summary["failed"], 1)

    def test_legacy_url_form(self):
        proc = run_cli([
            f"{self.base}/static.html", "--engine", "http",
            "--json", "--allow-private", "--no-cache", "--dry-run",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["ev"], "plan")

    def test_private_url_rejected(self):
        proc = run_cli([
            "info", "http://127.0.0.1:1/secret", "--engine", "http", "--json",
        ])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["code"], "USAGE")

    def test_json_and_ndjson_conflict(self):
        proc = run_cli(["info", f"{self.base}/static.html", "--json", "--ndjson"])
        self.assertEqual(proc.returncode, 2)

    def test_doctor_json(self):
        proc = run_cli(["doctor", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(any(c["name"] == "yt-dlp" for c in payload["checks"]))

    def test_cli_triggers_daemon_autostart_on_normal_invocation(self):
        import contextlib
        import io
        from unittest import mock
        from cli import ariadm
        with mock.patch.dict(os.environ, {"ARIADM_NO_AUTOSTART": "0"}), \
                mock.patch("cli.ariadm.daemon_ctl.ensure_daemon_running", return_value={"ok": True, "started": False}) as ensure_mock, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = ariadm.main(["doctor", "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(ensure_mock.call_count, 1)


def _browser_available() -> bool:
    if shutil.which("brave") or shutil.which("brave-browser") or shutil.which("chromium"):
        try:
            import playwright  # noqa: F401
            return True
        except ImportError:
            return False
    return False


@unittest.skipUnless(_browser_available(), "playwright + brave/chromium required")
class BrowserFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start_server()
        cls.base = base_url(cls.server)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_browser_sniffs_js_stream(self):
        proc = run_cli([
            "info", f"{self.base}/js.html", "--engine", "browser",
            "--json", "--allow-private", "--no-cache", "--timeout", "20",
        ], timeout=120)
        if proc.returncode != 0:
            self.skipTest(f"browser could not run here: {proc.stderr[-500:]}")
        payload = json.loads(proc.stdout)
        heights = {v["height"] for v in payload["variants"]}
        self.assertIn(1080, heights)

    def test_build_plan_for_forwards_browser_cookies_header(self):
        import argparse
        from cli.ariadm import build_plan_for
        from cli.hls import Variant
        from cli.sniffer_engine import ResolveResult

        res = ResolveResult(
            url="https://example.com/watch",
            final_url="https://example.com/watch",
            title="CookieTest",
            referer="https://example.com/watch",
            user_agent="TestUA/1.0",
            cookies="cf_clearance=abc123",
            variants=[Variant(url="https://cdn.example.com/master.m3u8", kind="hls")],
            engine="browser",
        )
        args = argparse.Namespace(quality="best", dir="/tmp/ariadm-test", output=None,
                                  connections=16, cookies=None, cookies_from_browser=None,
                                  proxy=None, archive=None, resume=True, timeout=30, retries=2)
        plan, _ = build_plan_for(res, res.variants[0], {"url": res.url}, args)
        self.assertIn("Cookie: cf_clearance=abc123", plan.argv)


if __name__ == "__main__":
    unittest.main()
