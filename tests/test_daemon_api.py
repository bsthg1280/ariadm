# -*- coding: utf-8 -*-
"""HTTP integration tests for daemon API (FR-13, FR-14, FR-15, FR-18, FR-19, FR-20, FR-21)."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

os.environ.setdefault("ARIADM_CACHE_DIR", tempfile.mkdtemp(prefix="ariadm-api-cache-"))
os.environ.setdefault("ARIADM_CONFIG_DIR", tempfile.mkdtemp(prefix="ariadm-api-cfg-"))

from cli import paths  # noqa: E402
from daemon import server as srv  # noqa: E402


class DaemonApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp_cache = tempfile.mkdtemp(prefix="ariadm-http-cache-")
        self.tmp_cfg = tempfile.mkdtemp(prefix="ariadm-http-cfg-")
        self.tmp_home = tempfile.mkdtemp(prefix="ariadm-http-home-")
        os.makedirs(os.path.join(self.tmp_home, "Downloads"), exist_ok=True)

        self.orig_env = {
            k: os.environ.get(k)
            for k in (
                "ARIADM_CACHE_DIR",
                "ARIADM_CONFIG_DIR",
                "HOME",
                "USERPROFILE",
                "ARIADM_TOKEN",
                "ARIADM_ALLOW_ANY_DIR",
                "ARIADM_ALLOWED_EXTENSIONS",
                "ARIADM_ALLOW_ANY_EXTENSION",
            )
        }
        os.environ["ARIADM_CACHE_DIR"] = self.tmp_cache
        os.environ["ARIADM_CONFIG_DIR"] = self.tmp_cfg
        os.environ["HOME"] = self.tmp_home
        os.environ["USERPROFILE"] = self.tmp_home
        os.environ.pop("ARIADM_TOKEN", None)
        os.environ.pop("ARIADM_ALLOW_ANY_DIR", None)
        os.environ.pop("ARIADM_ALLOWED_EXTENSIONS", None)
        os.environ.pop("ARIADM_ALLOW_ANY_EXTENSION", None)

        with srv._lock:
            srv.TASKS.clear()
            srv.STREAMS.clear()
        srv._engine_cache["ts"] = 0.0
        srv._engine_cache["engines"] = None

        self.server = srv.create_server("127.0.0.1", 0)
        self.port = self.server.server_port
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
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

    def _req(self, method, path, body=None, headers=None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(f"{self.base}{path}", data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="ignore")
            try:
                parsed = json.loads(raw) if raw else {}
            except ValueError:
                parsed = {"raw": raw}
            return err.code, parsed

    def test_health_and_system(self):
        t0 = time.monotonic()
        code, health = self._req("GET", "/api/health")
        elapsed = time.monotonic() - t0
        self.assertEqual(code, 200)
        self.assertLess(elapsed, 0.1)
        self.assertEqual(health["status"], "ok")
        self.assertIn("settings", health["capabilities"])
        self.assertIn("play", health["capabilities"])
        self.assertIn("engines", health)

        code, sysinfo = self._req("GET", "/api/system")
        self.assertEqual(code, 200)
        self.assertIn("disk", sysinfo)
        self.assertGreater(sysinfo["disk"]["total"], 0)
        self.assertIn("tasks_path", sysinfo)
        self.assertIn("settings_path", sysinfo)

    def test_origin_enforcement(self):
        code, _ = self._req("GET", "/api/tasks", headers={"Origin": "https://evil.example"})
        self.assertEqual(code, 403)
        # Untrusted extension ID must be rejected
        code, _ = self._req("GET", "/api/tasks", headers={"Origin": "chrome-extension://abcdefghijklmnop"})
        self.assertEqual(code, 403)
        # Real AriaDM unpacked extension ID must be accepted
        ariadm_id = srv._compute_unpacked_ext_id(srv.REPO_ROOT / "extension")
        code, _ = self._req("GET", "/api/tasks", headers={"Origin": f"chrome-extension://{ariadm_id}"})
        self.assertEqual(code, 200)
        # Additional allowlisted extension ID via ARIADM_ALLOWED_EXTENSIONS
        os.environ["ARIADM_ALLOWED_EXTENSIONS"] = "custom-ff-ext"
        code, _ = self._req("GET", "/api/tasks", headers={"Origin": "moz-extension://custom-ff-ext"})
        self.assertEqual(code, 200)
        code, _ = self._req("GET", "/api/tasks", headers={"Origin": "moz-extension://other-ff-ext"})
        self.assertEqual(code, 403)
        code, _ = self._req("GET", "/api/tasks", headers={"Origin": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)

    def test_optional_token_auth(self):
        os.environ["ARIADM_TOKEN"] = "s3cr3t-token"
        # Health remains public
        code, _ = self._req("GET", "/api/health")
        self.assertEqual(code, 200)
        # Missing token -> 401
        code, _ = self._req("GET", "/api/tasks")
        self.assertEqual(code, 401)
        # Wrong token -> 401
        code, _ = self._req("GET", "/api/tasks", headers={"X-AriaDM-Token": "wrong"})
        self.assertEqual(code, 401)
        # Header token -> 200
        code, _ = self._req("GET", "/api/tasks", headers={"X-AriaDM-Token": "s3cr3t-token"})
        self.assertEqual(code, 200)
        # Query token -> 200
        code, _ = self._req("GET", "/api/tasks?token=s3cr3t-token")
        self.assertEqual(code, 200)

    def test_settings_validation_and_persistence(self):
        code, initial = self._req("GET", "/api/settings")
        self.assertEqual(code, 200)
        self.assertIn("category_dirs", initial["capabilities"])

        new_dir = os.path.join(self.tmp_home, "Videos")
        code, updated = self._req("POST", "/api/settings", {
            "download_dir": new_dir,
            "connections": 8,
            "player": "mpv",
            "max_players": 4,
            "category_dirs": {"video": os.path.join(self.tmp_home, "Movies")},
        })
        self.assertEqual(code, 200)
        self.assertEqual(updated["download_dir"], os.path.realpath(new_dir))
        self.assertTrue(os.path.isdir(new_dir))
        self.assertEqual(updated["connections"], 8)
        self.assertEqual(updated["player"], "mpv")
        self.assertEqual(updated["max_players"], 4)

        # Outside allowlist -> 400 and must NOT create directory
        if sys.platform == "win32":
            sys_drive = os.environ.get("SystemDrive", "C:").rstrip("\\/")
            bad_dir = f"{sys_drive}\\ariadm-forbidden-test-dir-should-not-exist"
        else:
            bad_dir = "/tmp/ariadm-forbidden-test-dir-should-not-exist"
        if os.path.exists(bad_dir):
            shutil.rmtree(bad_dir)
        code, err = self._req("POST", "/api/settings", {"download_dir": bad_dir})
        self.assertEqual(code, 400)
        self.assertFalse(os.path.exists(bad_dir))

        # Traversal -> 400
        code, _ = self._req("POST", "/api/settings", {"download_dir": os.path.join(self.tmp_home, "../etc")})
        self.assertEqual(code, 400)

        # File permissions 0600 (POSIX)
        if sys.platform != "win32":
            mode = os.stat(paths.config_dir() / "settings.json").st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_open_path_allowlist_and_symlinks(self):
        target = os.path.join(self.tmp_home, "Downloads", "sample.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("ok")

        with mock.patch("daemon.server.subprocess.Popen") as popen_mock:
            code, res = self._req("POST", "/api/open_path", {"path": target, "reveal": True})
            self.assertEqual(code, 200)
            self.assertEqual(res["status"], "ok")
            args, kwargs = popen_mock.call_args
            if sys.platform == "win32":
                self.assertEqual(args[0], ["explorer.exe", f"/select,{os.path.realpath(target)}"])
            else:
                self.assertEqual(args[0][1], os.path.realpath(os.path.dirname(target)))
            self.assertFalse(kwargs.get("shell", False))

        # Outside allowlist -> 403
        outside_sys = r"C:\Windows\System32\drivers\etc\hosts" if sys.platform == "win32" else "/etc/passwd"
        code, _ = self._req("POST", "/api/open_path", {"path": outside_sys})
        self.assertEqual(code, 403)

        # Symlink escaping allowlist -> 403
        symlink_path = os.path.join(self.tmp_home, "Downloads", "escape")
        try:
            os.symlink(outside_sys, symlink_path)
        except OSError:
            symlink_path = None
        if symlink_path is not None:
            code, _ = self._req("POST", "/api/open_path", {"path": symlink_path})
            self.assertEqual(code, 403)

        # Missing file inside allowlist -> 404
        code, _ = self._req("POST", "/api/open_path", {"path": os.path.join(self.tmp_home, "Downloads", "missing.txt")})
        self.assertEqual(code, 404)

    def test_open_gui_returns_410(self):
        code, body = self._req("POST", "/api/open_gui", {})
        self.assertEqual(code, 410)
        self.assertIn("GUI moved", body.get("error", ""))

    def test_download_batch_streams_sync_and_delete_allowlist(self):
        # Bad URL -> 400
        code, _ = self._req("POST", "/download", {"url": "--exec=id"})
        self.assertEqual(code, 400)

        with mock.patch("daemon.server.run_download_task"):
            code, dl = self._req("POST", "/download", {
                "url": "https://example.com/file.zip",
                "filename": "file.zip",
                "ua": "TestAgent/1.0",
            })
            self.assertEqual(code, 200)
            self.assertIn("task_id", dl)

            code, batch = self._req("POST", "/api/batch_download", {
                "urls": ["https://example.com/1.zip", "--bad", "file:///etc/passwd", "https://example.com/2.zip"],
            })
            self.assertEqual(code, 200)
            self.assertEqual(batch["created"], 2)
            self.assertEqual(batch["skipped"], 2)

        # Register stream & list & clear
        code, _ = self._req("POST", "/api/register_stream", {
            "url": "https://cdn.example.com/master.m3u8",
            "referer": "https://example.com/watch",
            "filename": "Movie",
        })
        self.assertEqual(code, 200)
        code, streams = self._req("GET", "/api/streams")
        self.assertEqual(code, 200)
        self.assertEqual(len(streams["streams"]), 1)
        code, _ = self._req("POST", "/api/clear_streams", {})
        self.assertEqual(code, 200)
        code, streams = self._req("GET", "/api/streams")
        self.assertEqual(streams["streams"], [])

        # sync_task with fake proc must NOT break /api/tasks (FR-19)
        code, _ = self._req("POST", "/api/sync_task", {
            "id": "sync-1",
            "url": "https://example.com/a.mp4",
            "title": "Synced",
            "status": "downloading",
            "proc": "fake-not-a-popen",
        })
        self.assertEqual(code, 200)
        code, tasks_res = self._req("GET", "/api/tasks")
        self.assertEqual(code, 200)
        self.assertTrue(any(t["id"] == "sync-1" for t in tasks_res["tasks"]))

        # delete_file outside allowlist -> 409, file preserved
        outside_fd, outside_path = tempfile.mkstemp(prefix="ariadm-outside-")
        os.close(outside_fd)
        try:
            with srv._lock:
                srv.TASKS["ext-1"] = {"id": "ext-1", "url": "https://example.com/x", "file_path": outside_path, "status": "completed"}
            code, _ = self._req("POST", "/api/delete_task", {"task_id": "ext-1", "delete_file": True})
            self.assertEqual(code, 409)
            self.assertTrue(os.path.exists(outside_path))
        finally:
            if os.path.exists(outside_path):
                os.unlink(outside_path)

        # delete_file inside allowlist -> 200, file deleted
        inside_path = os.path.join(self.tmp_home, "Downloads", "deleteme.txt")
        with open(inside_path, "w", encoding="utf-8") as f:
            f.write("bye")
        with srv._lock:
            srv.TASKS["int-1"] = {"id": "int-1", "url": "https://example.com/y", "file_path": inside_path, "status": "completed"}
        code, _ = self._req("POST", "/api/delete_task", {"task_id": "int-1", "delete_file": True})
        self.assertEqual(code, 200)
        self.assertFalse(os.path.exists(inside_path))

    def test_cancel_stubborn_process_group_killed_within_6s(self):
        # Process ignoring SIGTERM so SIGKILL/taskkill escalation is exercised (AC-19.3)
        from cli import compat
        spawn_kw = compat.popen_detached_kwargs(True)
        proc = subprocess.Popen(
            [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"],
            **spawn_kw,
        )
        try:
            with srv._lock:
                srv.TASKS["stubborn"] = {
                    "id": "stubborn",
                    "url": "https://example.com/big.bin",
                    "status": "downloading",
                    "proc": proc,
                }
            code, _ = self._req("POST", "/api/cancel_task", {"task_id": "stubborn"})
            self.assertEqual(code, 200)
            self.assertEqual(srv.TASKS["stubborn"]["status"], "cancelled")
            proc.wait(timeout=6.5)
            self.assertIsNotNone(proc.returncode)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_max_concurrent_enforced_queued_cancel_and_dynamic_bump(self):
        code, _ = self._req("POST", "/api/settings", {"max_concurrent": 1})
        self.assertEqual(code, 200)

        first_started = threading.Event()
        second_started = threading.Event()
        release_all = threading.Event()
        started_titles = []
        run_lock = threading.Lock()

        def fake_run_plan(plan, **kwargs):
            with run_lock:
                started_titles.append(plan.title)
                idx = len(started_titles)
            if idx == 1:
                first_started.set()
            elif idx == 2:
                second_started.set()
            release_all.wait(timeout=5.0)
            return mock.Mock(ok=True, exit_code=0, engine=plan.engine, file="/tmp/fake.zip", error_msg="")

        fake_plan = mock.Mock(engine="aria2c", title="f1.zip")
        try:
            with mock.patch("daemon.server.engine_router.build_plan", side_effect=lambda *a, **kw: mock.Mock(engine="aria2c", title=kw.get("title", "x"))), \
                    mock.patch("daemon.server.engine_router.run_plan", side_effect=fake_run_plan):
                c1, r1 = self._req("POST", "/download", {"url": "https://example.com/1.zip", "filename": "f1.zip"})
                self.assertEqual(c1, 200)
                self.assertTrue(first_started.wait(timeout=2.0))

                # Second task must wait in queued state while max_concurrent == 1
                c2, r2 = self._req("POST", "/download", {"url": "https://example.com/2.zip", "filename": "f2.zip"})
                self.assertEqual(c2, 200)
                deadline = time.monotonic() + 2.0
                q_status = None
                while time.monotonic() < deadline:
                    _, tasks_res = self._req("GET", "/api/tasks")
                    t2 = next((t for t in tasks_res["tasks"] if t["id"] == r2["task_id"]), None)
                    if t2 and t2["status"] == "queued":
                        q_status = "queued"
                        break
                    time.sleep(0.05)
                self.assertEqual(q_status, "queued")
                self.assertEqual(len(started_titles), 1)

                # Cancelling a queued task prevents it from ever invoking run_plan
                self._req("POST", "/api/cancel_task", {"task_id": r2["task_id"]})

                # Queue a 3rd task, then bump max_concurrent -> 2 so it starts immediately without waiting for task 1
                c3, _ = self._req("POST", "/download", {"url": "https://example.com/3.zip", "filename": "f3.zip"})
                self.assertEqual(c3, 200)
                time.sleep(0.1)
                self.assertFalse(second_started.is_set())

                self._req("POST", "/api/settings", {"max_concurrent": 2})
                self.assertTrue(second_started.wait(timeout=2.0))
                self.assertEqual(started_titles, ["f1.zip", "f3.zip"])
        finally:
            release_all.set()
            # Give worker threads time to exit cleanly
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with srv._dl_cond:
                    if srv._active_downloads == 0:
                        break
                time.sleep(0.05)

    def test_sigterm_shuts_down_cleanly(self):
        code = (
            "import os, threading\n"
            "from daemon import server as srv\n"
            "s = srv.create_server('127.0.0.1', 0)\n"
            "srv.install_signal_handlers(s)\n"
            "print('READY', flush=True)\n"
            "try:\n"
            "    s.serve_forever()\n"
            "finally:\n"
            "    srv.daemon_play.shutdown_all_sessions()\n"
            "    srv.shutdown_all_downloads()\n"
            "    s.server_close()\n"
            "print('CLEAN_EXIT', flush=True)\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(srv.REPO_ROOT)
        popen_extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {}
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            **popen_extra,
        )
        try:
            ready = proc.stdout.readline().strip()
            self.assertEqual(ready, "READY")
            sig = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM) if sys.platform == "win32" else signal.SIGTERM
            proc.send_signal(sig)
            out, err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, msg=err)
            self.assertIn("CLEAN_EXIT", out)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_daemon_ctl_and_native_host_framing(self):
        import socket
        import struct
        from cli import daemon_ctl
        from daemon import native_host

        # Live server in self.port must be detected healthy
        self.assertTrue(daemon_ctl.is_daemon_alive(port=self.port))

        # Port occupied by non-AriaDM socket -> ensure_daemon_running detects busy port
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(5)
        busy_port = sock.getsockname()[1]
        try:
            busy_res = daemon_ctl.ensure_daemon_running(port=busy_port)
            self.assertFalse(busy_res["ok"])
            self.assertIn("occupied", busy_res.get("error", ""))
        finally:
            sock.close()

        # ARIADM_NO_AUTOSTART=1 skips spawning on unused port
        with mock.patch.dict(os.environ, {"ARIADM_NO_AUTOSTART": "1"}):
            skip_res = daemon_ctl.ensure_daemon_running(port=busy_port)
            self.assertFalse(skip_res["ok"])
            self.assertTrue(skip_res.get("skipped"))

        # Native Messaging host binary framing round-trip over stdin/stdout
        payload = json.dumps({"action": "ping", "port": self.port}).encode("utf-8")
        frame_in = struct.pack("<I", len(payload)) + payload
        env = dict(os.environ)
        env["PYTHONPATH"] = str(srv.REPO_ROOT)
        proc = subprocess.run(
            [sys.executable, str(srv.REPO_ROOT / "daemon" / "native_host.py")],
            input=frame_in,
            capture_output=True,
            timeout=5,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="ignore"))
        self.assertGreater(len(proc.stdout), 4)
        (resp_len,) = struct.unpack("<I", proc.stdout[:4])
        resp = json.loads(proc.stdout[4:4 + resp_len].decode("utf-8"))
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["port"], self.port)


if __name__ == "__main__":
    unittest.main()
