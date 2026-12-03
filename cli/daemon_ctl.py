# -*- coding: utf-8 -*-
"""Helpers for probing and auto-starting the AriaDM local daemon on demand."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from cli import compat, paths

REPO_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[1]
)
DEFAULT_PORT = 8899


def _daemon_python_executable() -> str:
    """Prefer pythonw.exe on Windows so auto-started daemon has no console window."""
    if compat.IS_WINDOWS:
        exe = Path(sys.executable)
        if exe.name.lower() == "python.exe":
            pythonw = exe.with_name("pythonw.exe")
            if pythonw.is_file():
                return str(pythonw)
    return sys.executable


def _resolve_daemon_command() -> tuple[list[str] | None, str]:
    """Return (argv, cwd) to launch the daemon in both source and frozen .exe modes."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for name in ("ariadm-daemon-bg.exe", "ariadm-daemon.exe", "ariadm-daemon"):
            cand = exe_dir / name
            if cand.is_file():
                return [str(cand)], str(exe_dir)
        return None, str(exe_dir)

    server_script = REPO_ROOT / "daemon" / "server.py"
    if server_script.is_file():
        return [_daemon_python_executable(), str(server_script)], str(REPO_ROOT)
    return None, str(REPO_ROOT)


def is_daemon_alive(host: str = "127.0.0.1", port: int = DEFAULT_PORT, timeout: float = 0.6) -> bool:
    """Return True if the AriaDM daemon REST API responds healthy on host:port."""
    url = f"http://{host}:{port}/api/health"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
            return data.get("status") == "ok" and isinstance(data.get("capabilities"), list)
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, OSError):
        return False


def _is_port_listening(host: str = "127.0.0.1", port: int = DEFAULT_PORT, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_daemon_running(
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    wait_seconds: float = 8.0,
) -> dict[str, Any]:
    """Ensure the AriaDM daemon is listening on host:port, starting it detached if needed."""
    if is_daemon_alive(host=host, port=port):
        return {"ok": True, "started": False, "port": port}

    if os.environ.get("ARIADM_NO_AUTOSTART", "").strip() == "1":
        return {"ok": False, "started": False, "skipped": True, "port": port}

    cache_dir = paths.ensure_dir(paths.cache_dir(), mode=0o700)
    lock_path = cache_dir / "daemon-start.lock"
    with compat.file_lock(lock_path):
        if is_daemon_alive(host=host, port=port):
            return {"ok": True, "started": False, "port": port}

        if _is_port_listening(host=host, port=port):
            return {
                "ok": False,
                "started": False,
                "error": f"Port {port} is already occupied by another process",
                "port": port,
            }

        daemon_cmd, root_str = _resolve_daemon_command()
        if not daemon_cmd:
            return {"ok": False, "started": False, "error": "daemon/server.py not found", "port": port}

        log_path = cache_dir / "daemon.log"
        fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        log_handle = os.fdopen(fd, "ab")
        paths.chmod_private(log_path, 0o600)

        env = os.environ.copy()
        if not getattr(sys, "frozen", False):
            python_path = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{root_str}{os.pathsep}{python_path}" if python_path else root_str
        env["ARIADM_PORT"] = str(port)
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONUTF8", "1")

        proc: subprocess.Popen[bytes] | None = None
        spawn_kwargs = compat.popen_detached_kwargs(True, close_fds=True)
        try:
            if compat.IS_WINDOWS:
                breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
                try:
                    bw_kwargs = dict(spawn_kwargs)
                    bw_kwargs["creationflags"] = bw_kwargs.get("creationflags", 0) | breakaway
                    proc = subprocess.Popen(
                        daemon_cmd,
                        cwd=root_str,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=log_handle,
                        stderr=subprocess.STDOUT,
                        **bw_kwargs,
                    )
                except OSError:
                    proc = None
            if proc is None:
                proc = subprocess.Popen(
                    daemon_cmd,
                    cwd=root_str,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    **spawn_kwargs,
                )
        finally:
            try:
                log_handle.close()
            except OSError:
                pass

        deadline = time.monotonic() + max(0.5, float(wait_seconds))
        while time.monotonic() < deadline:
            if is_daemon_alive(host=host, port=port, timeout=1.0):
                return {"ok": True, "started": True, "pid": proc.pid, "port": port}
            if proc.poll() is not None:
                return {
                    "ok": False,
                    "started": False,
                    "error": f"Daemon exited early with code {proc.returncode}",
                    "port": port,
                }
            time.sleep(0.1)

        return {"ok": False, "started": False, "error": "Timed out waiting for daemon health", "port": port}
