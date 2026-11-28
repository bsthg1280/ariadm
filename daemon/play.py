# -*- coding: utf-8 -*-
"""Desktop media playback (mpv / VLC) managed by the AriaDM daemon (FR-24, FR-26)."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from cli import paths
from cli.engine_router import clean_header_value, find_ytdlp, sanitize_user_agent
from cli.hls import probe_playlist
from cli.util import has_direct_ext
from daemon import settings as daemon_settings
from daemon import subtitles as daemon_subtitles

_PLAYER_CACHE_TTL = 60.0
_MAX_LOG_BYTES = 2 * 1024 * 1024
_STOP_WAIT_SECONDS = 2.0

_play_lock = threading.RLock()
_player_cache: dict[str, Any] = {"ts": 0.0, "players": []}
_sessions: dict[str, dict[str, Any]] = {}
_last_log_path: str = ""


class PlayError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _clean_title(title: str | None) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", "", str(title or "")).strip()
    if not text:
        return "AriaDM Media"
    return text[:200]


def _extract_version(binary_path: str) -> str:
    try:
        res = subprocess.run(
            [binary_path, "--version"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        out = (res.stdout or res.stderr or "").strip()
        if not out:
            return "--"
        first_line = out.splitlines()[0].strip()
        m = re.search(r"(\d+\.\d+(?:\.\d+)*[^\s]*)", first_line)
        return m.group(1) if m else first_line[:64]
    except Exception:
        return "--"


def _probe_player_list(*, with_version: bool) -> list[dict[str, Any]]:
    specs = [
        ("mpv", ("mpv",), ["hls", "dash", "page", "cookies", "audio_only"]),
        ("celluloid", ("celluloid",), ["hls", "dash", "page", "cookies", "audio_only"]),
        ("vlc", ("vlc", "cvlc"), ["hls", "dash", "page", "audio_only"]),
    ]
    found: list[dict[str, Any]] = []
    for pid, names, caps in specs:
        bin_path = None
        for name in names:
            bin_path = shutil.which(name)
            if bin_path:
                break
        if bin_path:
            found.append({
                "id": pid,
                "path": bin_path,
                "version": _extract_version(bin_path) if with_version else "--",
                "capabilities": list(caps),
            })
    return found


def detect_players(*, force: bool = False, nonblocking: bool = False) -> list[dict[str, Any]]:
    """Detect available mpv, Celluloid and VLC installations (cached for 60 s)."""
    now = time.monotonic()
    with _play_lock:
        if not force and _player_cache["ts"] > 0 and (now - _player_cache["ts"]) < _PLAYER_CACHE_TTL:
            return [dict(p) for p in _player_cache["players"]]

    if nonblocking:
        threading.Thread(target=detect_players, kwargs={"force": True}, daemon=True).start()
        return _probe_player_list(with_version=False)

    found = _probe_player_list(with_version=True)

    with _play_lock:
        _player_cache["ts"] = time.monotonic()
        _player_cache["players"] = [dict(p) for p in found]

    return found


def infer_media_kind(url: str | None, file_path: str | None, explicit_kind: str | None = None) -> str:
    if explicit_kind in ("hls", "dash", "file", "page"):
        return explicit_kind
    if file_path:
        return "file"
    raw = (url or "").strip()
    try:
        path = urlparse(raw).path.lower()
    except ValueError:
        path = raw.split("?", 1)[0].lower()
    low = raw.lower()
    if path.endswith(".mpd") or ".mpd" in low:
        return "dash"
    if path.endswith((".m3u8", ".vl")) or ".m3u8" in low or "/manifest" in path:
        return "hls"
    if has_direct_ext(raw):
        return "file"
    return "page"


def _is_torrent_like(url: str) -> bool:
    low = url.strip().lower()
    if low.startswith("magnet:"):
        return True
    try:
        path = urlparse(low).path
    except ValueError:
        path = low.split("?", 1)[0]
    return path.endswith(".torrent")


def _mpv_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _write_mpv_header_file(session_id: str, referer: str, ua: str, cookies: str) -> str:
    play_dir = paths.ensure_dir(paths.play_log_dir(), mode=0o700)
    header_path = play_dir / f"{session_id}.headers.conf"
    lines: list[str] = []
    if ua:
        lines.append(f'user-agent="{_mpv_escape(ua)}"')
    if referer:
        lines.append(f'referrer="{_mpv_escape(referer)}"')
    if cookies:
        lines.append(f'http-header-fields="Cookie: {_mpv_escape(cookies)}"')
    content = "\n".join(lines) + ("\n" if lines else "")
    fd = os.open(str(header_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    paths.chmod_private(header_path, 0o600)
    return str(header_path)


def _remove_file_silent(path: str | None) -> None:
    if not path:
        return
    try:
        if os.path.exists(path):
            os.unlink(path)
    except OSError:
        pass


def _trim_log_file(log_path: str) -> None:
    try:
        size = os.path.getsize(log_path)
        if size <= _MAX_LOG_BYTES:
            return
        with open(log_path, "rb") as f:
            f.seek(size - _MAX_LOG_BYTES)
            tail = f.read()
        with open(log_path, "wb") as f:
            f.write(tail)
        paths.chmod_private(log_path, 0o600)
    except OSError:
        pass


def _resolve_vlc_page_url(url: str, referer: str, ua: str) -> str:
    ytdlp = find_ytdlp()
    if not ytdlp:
        raise PlayError(422, "NO_COMBINED_FORMAT", "Thiếu yt-dlp để resolve trang cho VLC; hãy dùng mpv hoặc tải về")
    cmd = [ytdlp, "-g", "-f", "b", "--no-playlist"]
    if referer:
        cmd.extend(["--referer", referer])
    if ua:
        cmd.extend(["--user-agent", ua])
    cmd.append(url)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15.0)
    except subprocess.TimeoutExpired as exc:
        raise PlayError(422, "NO_COMBINED_FORMAT", "Resolve URL cho VLC quá thời gian; hãy dùng mpv hoặc tải về") from exc
    except OSError as exc:
        raise PlayError(422, "NO_COMBINED_FORMAT", f"Không thể chạy yt-dlp: {exc}") from exc

    if res.returncode != 0:
        raise PlayError(422, "NO_COMBINED_FORMAT", "VLC không resolve được định dạng kết hợp; hãy dùng mpv hoặc tải về")
    lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip().startswith(("http://", "https://"))]
    if not lines:
        raise PlayError(422, "NO_COMBINED_FORMAT", "VLC không tìm thấy luồng kết hợp; hãy dùng mpv hoặc tải về")
    return lines[0]


def build_player_argv(
    *,
    player_id: str,
    player_path: str,
    target: str,
    is_local: bool,
    kind: str,
    title: str,
    referer: str = "",
    ua: str = "",
    cookies: str = "",
    start: float | None = None,
    audio_only: bool = False,
    header_file: str | None = None,
    subtitle_path: str | None = None,
) -> list[str]:
    """Build safe argv list (no shell, no cookies in argv)."""
    clean_title = _clean_title(title)
    if player_id == "mpv":
        argv = [
            player_path,
            "--no-terminal",
            "--force-window=yes",
            "--keep-open=no",
            f"--force-media-title={clean_title}",
        ]
        if start is not None and start > 0:
            argv.append(f"--start={start}")
        if audio_only:
            argv.append("--vid=no")
        if not is_local and kind == "page":
            argv.extend(["--ytdl=yes", "--ytdl-format=bestvideo+bestaudio/best"])
        if not is_local and header_file:
            argv.append(f"--include={header_file}")
        if subtitle_path:
            argv.append(f"--sub-file={subtitle_path}")
        argv.append("--")
        argv.append(target)
        return argv

    if player_id == "celluloid":
        argv = [
            player_path,
            "--new-window",
            f"--mpv-force-media-title={clean_title}",
        ]
        if start is not None and start > 0:
            argv.append(f"--mpv-start={start}")
        if audio_only:
            argv.append("--mpv-vid=no")
        if not is_local and kind == "page":
            argv.extend(["--mpv-ytdl=yes", "--mpv-ytdl-format=bestvideo+bestaudio/best"])
        if not is_local and header_file:
            argv.append(f"--mpv-include={header_file}")
        if subtitle_path:
            argv.append(f"--mpv-sub-file={subtitle_path}")
        argv.append("--")
        argv.append(target)
        return argv

    # VLC
    argv = [
        player_path,
        "--play-and-exit",
        "--no-video-title-show",
        f"--meta-title={clean_title}",
    ]
    if start is not None and start > 0:
        argv.append(f"--start-time={int(start)}")
    if audio_only:
        argv.append("--no-video")
    if subtitle_path:
        argv.append(f"--sub-file={subtitle_path}")
    if not is_local:
        if ua:
            argv.append(f"--http-user-agent={ua}")
        if referer:
            argv.append(f"--http-referrer={referer}")
    argv.append("--")
    argv.append(target)
    return argv


def _kill_pid_or_pgid(pid: int, pgid: int | None = None) -> None:
    """Terminate process (group) cleanly with SIGTERM then SIGKILL fallback."""
    if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
        return
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError, OSError):
        return

    target_pgid = pgid if isinstance(pgid, int) and pgid > 1 and pgid != os.getpgrp() else None
    try:
        if target_pgid:
            os.killpg(target_pgid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        return

    deadline = time.monotonic() + _STOP_WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except OSError:
            break
        time.sleep(0.05)

    try:
        if target_pgid:
            os.killpg(target_pgid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _session_record_path(session_id: str) -> Path:
    return paths.play_log_dir() / f"{session_id}.session.json"


def _write_session_record(session: dict[str, Any]) -> None:
    play_dir = paths.ensure_dir(paths.play_log_dir(), mode=0o700)
    rec_path = play_dir / f"{session['id']}.session.json"
    pid = int(session.get("pid") or 0)
    try:
        pgid = os.getpgid(pid) if pid > 1 else None
    except OSError:
        pgid = None
    record = {
        "id": session["id"],
        "pid": pid,
        "pgid": pgid,
        "player": session.get("player"),
        "player_path": session.get("player_path") or "",
        "header_file": session.get("header_file") or "",
        "target": session.get("target") or session.get("file_path") or session.get("url") or "",
        "started_at": session.get("started_at"),
    }
    tmp_path = rec_path.with_suffix(".session.tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False)
    os.replace(tmp_path, rec_path)
    paths.chmod_private(rec_path, 0o600)


def _remove_session_record(session_id: str | None) -> None:
    if not session_id:
        return
    _remove_file_silent(str(_session_record_path(session_id)))


def _pid_matches_session(pid: int, rec: dict[str, Any]) -> bool:
    if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    cmdline_path = Path(f"/proc/{pid}/cmdline")
    try:
        raw = cmdline_path.read_bytes()
    except OSError:
        return False
    args = [part.decode("utf-8", errors="ignore") for part in raw.split(b"\x00") if part]
    if not args:
        return False
    expected_bins = {
        os.path.basename(str(v)).lower()
        for v in (rec.get("player_path"), rec.get("player"))
        if v
    }
    bin_match = any(
        any(b in os.path.basename(tok).lower() for b in expected_bins)
        for tok in args[:2]
    ) if expected_bins else False
    if not bin_match:
        return False
    joined = "\n".join(args)
    markers = [str(m) for m in (rec.get("header_file"), rec.get("target")) if m]
    return any(m in joined for m in markers)


def reap_orphan_sessions() -> int:
    """Clean up leftover player processes & header files from crashed/killed daemon runs."""
    play_dir = paths.play_log_dir()
    if not play_dir.exists():
        return 0
    with _play_lock:
        active_ids = set(_sessions.keys())
        active_headers = {s.get("header_file") for s in _sessions.values() if s.get("header_file")}

    reaped = 0
    for rec_file in sorted(play_dir.glob("*.session.json")):
        sid = rec_file.name[:-len(".session.json")]
        if sid in active_ids:
            continue
        rec: dict[str, Any] = {}
        try:
            rec = json.loads(rec_file.read_text(encoding="utf-8"))
        except Exception:
            rec = {}
        pid = rec.get("pid")
        pgid = rec.get("pgid")
        if isinstance(pid, int) and _pid_matches_session(pid, rec):
            _kill_pid_or_pgid(pid, pgid if isinstance(pgid, int) else None)
            reaped += 1
        hdr = rec.get("header_file")
        if isinstance(hdr, str) and hdr:
            try:
                if Path(hdr).resolve().parent == play_dir.resolve():
                    _remove_file_silent(hdr)
            except OSError:
                pass
        _remove_file_silent(str(rec_file))

    for hdr_file in sorted(play_dir.glob("*.headers.conf")):
        if str(hdr_file) not in active_headers:
            _remove_file_silent(str(hdr_file))

    return reaped


def _terminate_session_proc(session: dict[str, Any]) -> None:
    proc = session.get("proc")
    if proc is not None and hasattr(proc, "poll") and proc.poll() is None:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=_STOP_WAIT_SECONDS)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
    _remove_file_silent(session.get("header_file"))
    session["header_file"] = None
    _remove_session_record(session.get("id"))
    if session.get("log_path"):
        _trim_log_file(session["log_path"])


def _reap_dead_sessions_locked() -> None:
    dead_ids: list[str] = []
    for sid, s in _sessions.items():
        proc = s.get("proc")
        if proc is None or not hasattr(proc, "poll"):
            dead_ids.append(sid)
            continue
        rc = proc.poll()
        if rc is not None:
            s["state"] = "stopped" if rc == 0 else "error"
            _remove_file_silent(s.get("header_file"))
            s["header_file"] = None
            _remove_session_record(sid)
            if s.get("log_path"):
                _trim_log_file(s["log_path"])
            dead_ids.append(sid)
        elif s.get("state") == "starting":
            s["state"] = "playing"
    for sid in dead_ids:
        _sessions.pop(sid, None)


def _public_session(s: dict[str, Any]) -> dict[str, Any]:
    out = {
        "id": s["id"],
        "title": s["title"],
        "player": s["player"],
        "pid": s["pid"],
        "started_at": s["started_at"],
        "state": s["state"],
        "warnings": list(s.get("warnings") or []),
    }
    if s.get("url"):
        out["url"] = s["url"]
    if s.get("file_path"):
        out["file_path"] = s["file_path"]
    if s.get("subtitle_file"):
        out["subtitle_file"] = s["subtitle_file"]
    return out


def list_sessions() -> list[dict[str, Any]]:
    with _play_lock:
        _reap_dead_sessions_locked()
        return [_public_session(s) for s in _sessions.values()]


def last_play_log_path() -> str:
    with _play_lock:
        return _last_log_path


def _watch_session(session_id: str, proc: Any) -> None:
    try:
        proc.wait()
    except Exception:
        pass
    hdr_to_remove: str | None = None
    with _play_lock:
        s = _sessions.get(session_id)
        if not s:
            return
        rc = proc.poll() if hasattr(proc, "poll") else 0
        s["state"] = "stopped" if rc == 0 else "error"
        hdr_to_remove = s.get("header_file")
        s["header_file"] = None
        if s.get("log_path"):
            _trim_log_file(s["log_path"])
        player_id = s.get("player")
        _sessions.pop(session_id, None)
    _remove_session_record(session_id)
    if hdr_to_remove:
        if player_id == "celluloid" and rc == 0:
            # Give primary GApplication instance time to load --mpv-include on handoff.
            time.sleep(2.0)
        _remove_file_silent(hdr_to_remove)


def start_play(payload: dict[str, Any], *, popen=None) -> dict[str, Any]:
    global _last_log_path
    if not isinstance(payload, dict):
        raise PlayError(400, "INVALID_REQUEST", "Payload phải là JSON object")

    raw_url = payload.get("url")
    raw_file = payload.get("file_path")
    has_url = isinstance(raw_url, str) and bool(raw_url.strip())
    has_file = isinstance(raw_file, str) and bool(raw_file.strip())
    if has_url == has_file:
        raise PlayError(400, "INVALID_REQUEST", "Phải cung cấp đúng một trong hai trường: url hoặc file_path")

    cfg = daemon_settings.load_settings()

    explicit_kind = payload.get("kind")
    if explicit_kind is not None and explicit_kind not in ("hls", "dash", "file", "page"):
        raise PlayError(400, "INVALID_REQUEST", "kind không hợp lệ")

    req_player = payload.get("player")
    if req_player is None:
        req_player = cfg.get("player", "auto")
    if req_player not in daemon_settings.VALID_PLAYERS:
        raise PlayError(400, "INVALID_REQUEST", "player phải là auto, mpv, celluloid hoặc vlc")

    start_val: float | None = None
    if payload.get("start") is not None:
        if isinstance(payload["start"], bool):
            raise PlayError(400, "INVALID_REQUEST", "start phải là số >= 0")
        try:
            start_val = float(payload["start"])
        except (TypeError, ValueError) as exc:
            raise PlayError(400, "INVALID_REQUEST", "start phải là số >= 0") from exc
        if start_val < 0:
            raise PlayError(400, "INVALID_REQUEST", "start phải >= 0")

    audio_only = bool(payload.get("audio_only", False))
    referer = clean_header_value(payload.get("referer"))
    cookies = clean_header_value(payload.get("cookies"))
    ua = sanitize_user_agent(payload.get("ua"))

    target = ""
    real_file_path = ""
    clean_url = ""
    is_local = False

    if has_url:
        clean_url = raw_url.strip()
        if clean_url.startswith("-"):
            raise PlayError(400, "INVALID_REQUEST", "URL không được bắt đầu bằng '-'")
        if _is_torrent_like(clean_url):
            raise PlayError(400, "UNSUPPORTED_MEDIA", "Không hỗ trợ phát trực tiếp magnet/torrent")
        try:
            parsed = urlparse(clean_url)
        except ValueError as exc:
            raise PlayError(400, "INVALID_REQUEST", "URL không hợp lệ") from exc
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise PlayError(400, "UNSUPPORTED_MEDIA", "Chỉ hỗ trợ phát URL http:// hoặc https://")
        target = clean_url
    else:
        raw_fp = raw_file.strip()
        if daemon_settings.has_dotdot_segment(raw_fp) or not os.path.isabs(os.path.expanduser(raw_fp)):
            raise PlayError(400, "INVALID_REQUEST", "file_path phải là đường dẫn tuyệt đối hợp lệ")
        ok, real_fp, err = daemon_settings.validate_allowed_path(raw_fp, require_absolute=True)
        if not ok:
            raise PlayError(403, "PATH_FORBIDDEN", err)
        if not os.path.isfile(real_fp):
            raise PlayError(404, "FILE_NOT_FOUND", f"Không tìm thấy file: {real_fp}")
        real_file_path = real_fp
        target = real_fp
        is_local = True

    kind = infer_media_kind(clean_url, real_file_path, explicit_kind)
    title = _clean_title(
        payload.get("title")
        or (os.path.basename(real_file_path) if real_file_path else os.path.basename(urlparse(clean_url).path) or clean_url)
    )

    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise PlayError(422, "NO_DISPLAY", "Thiếu DISPLAY/WAYLAND_DISPLAY. Hãy chạy daemon trong phiên desktop.")

    players = detect_players()
    if not players:
        raise PlayError(404, "NO_PLAYER", "Không tìm thấy mpv, Celluloid hoặc VLC trên hệ thống")

    by_id = {p["id"]: p for p in players}
    warnings: list[str] = []
    if req_player == "auto":
        chosen = by_id.get("mpv") or by_id.get("celluloid") or by_id.get("vlc")
    elif req_player in by_id:
        chosen = by_id[req_player]
    else:
        chosen = by_id.get("mpv") or by_id.get("celluloid") or by_id.get("vlc")
        warnings.append("PLAYER_FALLBACK")

    assert chosen is not None
    player_id = chosen["id"]
    player_path = chosen["path"]

    target_key = (player_id, real_file_path if is_local else clean_url)
    max_players = int(cfg.get("max_players", 3))

    with _play_lock:
        _reap_dead_sessions_locked()
        for existing in _sessions.values():
            existing_key = (existing["player"], existing.get("file_path") or existing.get("url") or "")
            if existing_key == target_key:
                return {
                    "status": "ok",
                    "session_id": existing["id"],
                    "player": existing["player"],
                    "pid": existing["pid"],
                    "deduplicated": True,
                    "warnings": list(existing.get("warnings") or []),
                }
        if len(_sessions) >= max_players:
            raise PlayError(409, "TOO_MANY_SESSIONS", f"Đã đạt giới hạn {max_players} phiên phát đồng thời")

    # Resolve/warn before spawning
    resolved_target = target
    if player_id == "vlc" and not is_local:
        if cookies:
            warnings.append("COOKIE_UNSUPPORTED")
        if kind == "dash":
            warnings.append("DASH_BEST_EFFORT")
        if kind == "page":
            resolved_target = _resolve_vlc_page_url(clean_url, referer, ua)

    session_id = os.urandom(4).hex()
    header_file: str | None = None
    if player_id in ("mpv", "celluloid") and not is_local and (referer or ua or cookies):
        header_file = _write_mpv_header_file(session_id, referer, ua, cookies)

    subtitle_file: str | None = None
    raw_sub_path = payload.get("subtitle_path")
    raw_sub_url = payload.get("subtitle_url")
    if isinstance(raw_sub_path, str) and raw_sub_path.strip():
        sub_fp = raw_sub_path.strip()
        if not daemon_settings.has_dotdot_segment(sub_fp) and os.path.isabs(os.path.expanduser(sub_fp)):
            ok_sub, real_sub, _ = daemon_settings.validate_allowed_path(sub_fp, require_absolute=True)
            cache_root = os.path.realpath(str(daemon_subtitles.subtitles_cache_dir()))
            in_cache = os.path.commonpath([cache_root, os.path.realpath(os.path.expanduser(sub_fp))]) == cache_root
            if (ok_sub or in_cache) and os.path.isfile(real_sub):
                subtitle_file = real_sub
            else:
                warnings.append("SUBTITLE_NOT_FOUND")
        else:
            warnings.append("SUBTITLE_INVALID")
    elif isinstance(raw_sub_url, str) and raw_sub_url.strip():
        try:
            subtitle_file = daemon_subtitles.prepare_play_subtitle(
                raw_sub_url.strip(), referer=referer, ua=ua, cookies=cookies
            )
        except Exception:
            warnings.append("SUBTITLE_FETCH_FAILED")
    elif not is_local and kind == "hls" and bool(payload.get("auto_subtitle", False)):
        try:
            pl_headers = {k: v for k, v in (("Referer", referer), ("User-Agent", ua), ("Cookie", cookies)) if v}
            info = probe_playlist(clean_url, headers=pl_headers, timeout=2.0)
            if info.subtitles:
                preferred = next(
                    (s for s in info.subtitles if (s.lang or "").lower().startswith("vi") or s.default),
                    info.subtitles[0],
                )
                subtitle_file = daemon_subtitles.prepare_play_subtitle(
                    preferred.url, referer=referer, ua=ua, cookies=cookies
                )
        except Exception:
            pass

    argv = build_player_argv(
        player_id=player_id,
        player_path=player_path,
        target=resolved_target,
        is_local=is_local,
        kind=kind,
        title=title,
        referer=referer,
        ua=ua,
        cookies=cookies,
        start=start_val,
        audio_only=audio_only,
        header_file=header_file,
        subtitle_path=subtitle_file,
    )

    play_dir = paths.ensure_dir(paths.play_log_dir(), mode=0o700)
    log_path = str(play_dir / f"{session_id}.log")
    spawn = popen or subprocess.Popen

    try:
        log_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        log_handle = os.fdopen(log_fd, "ab")
    except OSError as exc:
        _remove_file_silent(header_file)
        raise PlayError(500, "SPAWN_FAILED", f"Không thể mở file log: {exc}") from exc

    try:
        proc = spawn(
            argv,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception as exc:
        log_handle.close()
        _remove_file_silent(header_file)
        raise PlayError(500, "SPAWN_FAILED", f"Không thể khởi chạy {player_id}: {exc}") from exc
    finally:
        try:
            log_handle.close()
        except Exception:
            pass

    session = {
        "id": session_id,
        "url": clean_url if not is_local else "",
        "file_path": real_file_path if is_local else "",
        "title": title,
        "player": player_id,
        "player_path": player_path,
        "target": resolved_target,
        "pid": proc.pid,
        "started_at": time.time(),
        "state": "playing" if proc.poll() is None else ("stopped" if proc.returncode == 0 else "error"),
        "warnings": warnings,
        "proc": proc,
        "header_file": header_file,
        "subtitle_file": subtitle_file or "",
        "log_path": log_path,
    }

    with _play_lock:
        _reap_dead_sessions_locked()
        if len(_sessions) >= max_players:
            _terminate_session_proc(session)
            raise PlayError(409, "TOO_MANY_SESSIONS", f"Đã đạt giới hạn {max_players} phiên phát đồng thời")
        _sessions[session_id] = session
        _last_log_path = log_path
        _write_session_record(session)

    threading.Thread(target=_watch_session, args=(session_id, proc), daemon=True).start()

    result = {
        "status": "ok",
        "session_id": session_id,
        "player": player_id,
        "pid": proc.pid,
        "deduplicated": False,
        "warnings": warnings,
    }
    if subtitle_file:
        result["subtitle_file"] = subtitle_file
    return result


def stop_sessions(*, session_id: str | None = None, stop_all: bool = False) -> int:
    to_stop: list[dict[str, Any]] = []
    with _play_lock:
        _reap_dead_sessions_locked()
        if stop_all:
            to_stop = list(_sessions.values())
            _sessions.clear()
        elif session_id:
            s = _sessions.pop(session_id, None)
            if s is not None:
                to_stop = [s]
            else:
                return -1
        else:
            return -1

    for s in to_stop:
        _terminate_session_proc(s)
    return len(to_stop)


def shutdown_all_sessions() -> None:
    stop_sessions(stop_all=True)
