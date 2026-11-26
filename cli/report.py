# -*- coding: utf-8 -*-
"""Machine-readable output contract, exit codes and job manifests.

stdout is reserved for data (JSON / NDJSON / --print). Every human log,
progress line and warning goes to stderr.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from enum import IntEnum
from typing import Any

from cli import paths


class ExitCode(IntEnum):
    OK = 0
    USAGE = 2
    UNSUPPORTED = 3
    AUTH = 4
    NETWORK = 5
    DISK = 6
    PARTIAL = 7


# Error code -> exit code. Kept stable for agents.
ERROR_EXIT = {
    "USAGE": ExitCode.USAGE,
    "UNSUPPORTED": ExitCode.UNSUPPORTED,
    "DRM": ExitCode.UNSUPPORTED,
    "NO_STREAM": ExitCode.UNSUPPORTED,
    "AUTH": ExitCode.AUTH,
    "CLOUDFLARE": ExitCode.AUTH,
    "LOGIN_REQUIRED": ExitCode.AUTH,
    "GEO": ExitCode.AUTH,
    "NETWORK": ExitCode.NETWORK,
    "DISK": ExitCode.DISK,
    "INTERNAL": ExitCode.UNSUPPORTED,
    "CANCELLED": ExitCode.PARTIAL,
}


class AriaDMError(Exception):
    def __init__(self, code: str, message: str, *, exit_code: int | None = None):
        super().__init__(message)
        self.code = code or "INTERNAL"
        self.message = message or self.code
        self.exit_code = int(exit_code) if exit_code is not None else int(ERROR_EXIT.get(self.code, ExitCode.UNSUPPORTED))

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "msg": self.message}


class Reporter:
    """Thread-safe writer for the CLI contract."""

    def __init__(self, *, json_mode: bool = False, ndjson: bool = False,
                 quiet: bool = False, verbose: bool = False,
                 stdout=None, stderr=None):
        self.json_mode = bool(json_mode)
        self.ndjson = bool(ndjson)
        self.quiet = bool(quiet)
        self.verbose = bool(verbose)
        self._out = stdout or sys.stdout
        self._err = stderr or sys.stderr
        self._lock = threading.Lock()
        self._start = time.time()

    # ------------------------------------------------------------------ events
    def event(self, ev: str, **fields: Any) -> None:
        if not self.ndjson:
            return
        payload = {"ev": ev}
        payload.update(fields)
        self._write_json(self._out, payload)

    def result(self, payload: dict[str, Any]) -> None:
        if not self.json_mode:
            return
        self._write_json(self._out, payload)

    def _write_json(self, stream, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        with self._lock:
            stream.write(line + "\n")
            stream.flush()

    # ------------------------------------------------------------------- human
    def text(self, message: str = "") -> None:
        """Human stdout (tables, --print). Never used in json/ndjson mode."""
        if self.json_mode or self.ndjson:
            return
        with self._lock:
            self._out.write(message + "\n")
            self._out.flush()

    def print_field(self, value: str) -> None:
        with self._lock:
            self._out.write(str(value) + "\n")
            self._out.flush()

    def log(self, message: str, level: str = "info") -> None:
        if self.quiet and level not in ("error", "warn"):
            return
        if level == "debug" and not self.verbose:
            return
        prefix = {"info": "", "warn": "warning: ", "error": "error: ", "debug": "debug: "}.get(level, "")
        with self._lock:
            self._err.write(prefix + message + "\n")
            self._err.flush()

    def warn(self, message: str) -> None:
        self.log(message, "warn")

    def progress(self, pct: float, speed: str | None = None, eta: str | None = None) -> None:
        """Single-line progress on stderr (human mode only)."""
        if self.json_mode or self.ndjson or self.quiet:
            return
        try:
            is_tty = self._err.isatty()
        except Exception:
            is_tty = False
        if not is_tty:
            return
        parts = [f"{pct:5.1f}%"]
        if speed:
            parts.append(speed)
        if eta:
            parts.append(f"ETA {eta}")
        with self._lock:
            self._err.write("\r" + "  ".join(parts))
            self._err.flush()
            if pct >= 100:
                self._err.write("\n")
                self._err.flush()

    def error(self, message: str) -> None:
        self.log(message, "error")

    def debug(self, message: str) -> None:
        self.log(message, "debug")

    @property
    def elapsed(self) -> float:
        return time.time() - self._start


# --------------------------------------------------------------------- manifests
def write_job_manifest(job_id: str, payload: dict[str, Any]) -> None:
    directory = paths.ensure_dir(paths.jobs_dir())
    target = directory / f"{job_id}.json"
    tmp = directory / f".{job_id}.tmp"
    data = dict(payload)
    data.setdefault("updated_at", time.time())
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        paths.chmod_private(tmp)
        os.replace(tmp, target)
        paths.chmod_private(target)
    except OSError:
        # A read-only cache must never break a download.
        pass


def read_job_manifest(job_id: str) -> dict[str, Any] | None:
    target = paths.jobs_dir() / f"{job_id}.json"
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def completed_file_from_manifest(job_id: str) -> str | None:
    """Return a finished file for idempotent re-runs, if it still exists."""
    manifest = read_job_manifest(job_id)
    if not manifest or manifest.get("status") != "done":
        return None
    file_path = manifest.get("file")
    if file_path and os.path.exists(file_path):
        return file_path
    return None
