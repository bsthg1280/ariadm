#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Chrome/Brave Native Messaging host allowing the extension to auto-start AriaDM daemon."""

from __future__ import annotations

import json
import os
import struct
import sys
from pathlib import Path
from typing import Any, BinaryIO

_REAL_FILE = os.path.realpath(__file__)
REPO_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(_REAL_FILE).resolve().parents[1]
)
if not getattr(sys, "frozen", False) and str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli import daemon_ctl  # noqa: E402


def read_native_message(stream: BinaryIO) -> dict[str, Any] | None:
    raw_len = stream.read(4)
    if not raw_len or len(raw_len) < 4:
        return None
    (msg_len,) = struct.unpack("<I", raw_len)
    if msg_len <= 0 or msg_len > 1024 * 1024:
        return None
    raw_body = stream.read(msg_len)
    if len(raw_body) < msg_len:
        return None
    data = json.loads(raw_body.decode("utf-8"))
    return data if isinstance(data, dict) else {}


def write_native_message(stream: BinaryIO, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    stream.write(struct.pack("<I", len(encoded)))
    stream.write(encoded)
    stream.flush()


def handle_request(req: dict[str, Any]) -> dict[str, Any]:
    action = str(req.get("action") or "").strip()
    port = int(req.get("port") or daemon_ctl.DEFAULT_PORT)
    if action == "ensure_daemon":
        return daemon_ctl.ensure_daemon_running(port=port)
    if action == "ping":
        return {"ok": daemon_ctl.is_daemon_alive(port=port), "port": port}
    return {"ok": False, "error": f"unknown action: {action}"}


def main() -> int:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    req = read_native_message(sys.stdin.buffer)
    if req is None:
        return 0
    try:
        resp = handle_request(req)
    except Exception as exc:
        resp = {"ok": False, "error": str(exc)}
    write_native_message(sys.stdout.buffer, resp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
