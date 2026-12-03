# -*- coding: utf-8 -*-
"""Download engine routing.

HLS/DASH -> yt-dlp native fragments (`-N`).
Direct files -> yt-dlp + aria2c (or yt-dlp native chunks).
Magnet/torrent -> aria2c.
Never `shell=True`; every argument is a list element.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from cli import compat
from cli.hls import Variant
from cli.util import has_video_ext, host_of, sanitize_filename, split_template

_PROGRESS_RE = re.compile(
    r"\[download\]\s+([\d.]+)%\s+of\s+~?\s*([^\s]+)(?:\s+at\s+([^\s]+))?(?:\s+ETA\s+([\d:]+))?"
)
_DEST_RE = re.compile(r"\[download\]\s+Destination:\s+(.+)")
_MERGE_RE = re.compile(r"(?:Merging formats into|\[Merger\] Merging formats into)\s+\"?(.+?)\"?$")
_ARIA2_PROGRESS_RE = re.compile(
    r"\[#\w+\s+([^\s/]+)/([^\s(]+)\((\d+)%\)"
    r"(?=[^\]]*\bDL:([^\s\]]+))?"
    r"(?=[^\]]*\bETA:([^\s\]]+))?[^\]]*\]"
)
_ARIA2_DEST_RE = re.compile(r"\[NOTICE\] Download complete:\s+(.+)")


def clean_header_value(value: str | None) -> str:
    """Strip CR/LF so header values cannot inject extra lines."""
    return " ".join((value or "").splitlines()).strip()


def sanitize_user_agent(value: str | None) -> str:
    """Allow printable single-line User-Agent up to 512 chars."""
    cleaned = clean_header_value(value)
    if not cleaned:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return ""
    if len(cleaned) > 512:
        return ""
    return cleaned

YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


def find_ytdlp() -> str | None:
    return compat.find_executable(
        ("yt-dlp",),
        extra_paths=[Path_home_local_bin("yt-dlp")] if not compat.IS_WINDOWS else (),
    )


def Path_home_local_bin(name: str):
    from pathlib import Path
    return Path.home() / ".local" / "bin" / name


def find_aria2c() -> str | None:
    return compat.find_executable(("aria2c",))


def find_ffmpeg() -> str | None:
    return compat.find_executable(("ffmpeg",))


def find_streamlink() -> str | None:
    return compat.find_executable(("streamlink",))


def find_nm3u8dl() -> str | None:
    return compat.find_executable(("N_m3u8DL-RE", "N_m3u8DL-RE.exe", "nm3u8dl-re"))


def is_youtube(url: str) -> bool:
    host = host_of(url)
    return any(host == known or host.endswith("." + known) for known in YOUTUBE_HOSTS)


def is_live_playlist(url: str) -> bool:
    return "/live/" in (url or "") or "livestream" in (url or "").lower()


@dataclass
class DownloadPlan:
    argv: list[str]
    kind: str
    dest_dir: str
    output_template: str
    engine: str
    url: str
    expected_ext: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "kind": self.kind,
            "url": self.url,
            "dest_dir": self.dest_dir,
            "output": self.output_template,
            "argv": self.argv,
            "notes": self.notes,
        }


@dataclass
class DownloadResult:
    ok: bool
    returncode: int
    file: str | None = None
    bytes: int | None = None
    error_code: str | None = None
    error_msg: str | None = None
    log_tail: list[str] = field(default_factory=list)


def _common_ytdlp_args(
    *,
    dest_dir: str,
    output_template: str,
    referer: str | None,
    user_agent: str | None,
    cookies_file: str | None,
    cookies_header: str | None,
    cookies_from_browser: str | None,
    proxy: str | None,
    archive: str | None,
    resume: bool,
    socket_timeout: float | None,
    retries: int,
) -> list[str]:
    args = [
        "-P", dest_dir,
        "-o", output_template,
        "--newline",
        "--no-mtime",
        "--retries", str(max(0, int(retries))),
    ]
    clean_ref = clean_header_value(referer)
    clean_ua = sanitize_user_agent(user_agent)
    clean_cookie = clean_header_value(cookies_header)
    if clean_ref:
        args.extend(["--referer", clean_ref])
    if clean_ua:
        args.extend(["--user-agent", clean_ua])
    if cookies_file:
        args.extend(["--cookies", cookies_file])
    if clean_cookie:
        args.extend(["--add-header", f"Cookie: {clean_cookie}"])
    if cookies_from_browser:
        args.extend(["--cookies-from-browser", cookies_from_browser])
    if proxy:
        args.extend(["--proxy", proxy])
    if archive:
        args.extend(["--download-archive", archive])
    if not resume:
        args.append("--no-continue")
    if socket_timeout:
        args.extend(["--socket-timeout", str(socket_timeout)])
    return args


def build_plan(
    variant: Variant,
    *,
    title: str = "video",
    dest_dir: str,
    output: str | None = None,
    connections: int = 16,
    referer: str | None = None,
    user_agent: str | None = None,
    cookies_file: str | None = None,
    cookies_header: str | None = None,
    cookies_from_browser: str | None = None,
    proxy: str | None = None,
    archive: str | None = None,
    resume: bool = True,
    socket_timeout: float | None = None,
    retries: int = 2,
) -> DownloadPlan:
    dest_dir = os.path.abspath(os.path.expanduser(dest_dir or "~/Downloads"))
    template = split_template(output or "", dest_dir, title)
    connections = max(1, min(32, int(connections or 16)))
    clean_ref = clean_header_value(referer)
    clean_ua = sanitize_user_agent(user_agent)
    clean_cookie = clean_header_value(cookies_header)
    if archive:
        os.makedirs(os.path.dirname(os.path.abspath(archive)), exist_ok=True)

    # Magnet / torrent: aria2c is the only engine that understands them.
    if variant.kind == "torrent" or variant.url.lower().startswith("magnet:"):
        aria2 = find_aria2c()
        if not aria2:
            from cli.report import AriaDMError
            raise AriaDMError("UNSUPPORTED", "aria2c is required for magnet/torrent downloads")
        is_magnet = variant.url.lower().startswith("magnet:")
        argv = [
            aria2,
            "--seed-time=0",
            "--enable-dht=true",
            "--bt-enable-lpd=true",
            "--bt-max-peers=60",
            "--file-allocation=none",
            f"-x{connections}", f"-s{connections}", "-k1M",
            "-d", dest_dir,
        ]
        if output:
            name = os.path.basename(output)
            if name and "%(" not in name:
                argv.extend(["-o", sanitize_filename(name, 80)])
        if not is_magnet:
            if clean_ref:
                argv.extend(["--referer", clean_ref])
            if clean_ua:
                argv.extend(["--user-agent", clean_ua])
            if clean_cookie:
                argv.extend(["--header", f"Cookie: {clean_cookie}"])
            if cookies_file and os.path.exists(cookies_file):
                argv.extend(["--load-cookies", cookies_file])
        argv.append(variant.url)
        return DownloadPlan(argv, "torrent", dest_dir, template, "aria2c", variant.url)

    ytdlp = find_ytdlp()
    if not ytdlp:
        from cli.report import AriaDMError
        raise AriaDMError("UNSUPPORTED", "yt-dlp not found (pipx install yt-dlp)")

    args = _common_ytdlp_args(
        dest_dir=dest_dir,
        output_template=template,
        referer=clean_ref or None,
        user_agent=clean_ua or None,
        cookies_file=cookies_file,
        cookies_header=clean_cookie or None,
        cookies_from_browser=cookies_from_browser,
        proxy=proxy,
        archive=archive,
        resume=resume,
        socket_timeout=socket_timeout,
        retries=retries,
    )
    args.insert(0, ytdlp)

    kind = variant.kind
    engine = "yt-dlp"

    if kind == "hls":
        args.extend([
            "--hls-prefer-native",
            "-N", str(connections),
            "--fragment-retries", "10",
        ])
        engine = "yt-dlp-hls-native"
        # aria2c cannot parse playlists; never add it here.
    elif kind == "dash":
        args.extend([
            "-N", str(connections),
            "--fragment-retries", "10",
        ])
        engine = "yt-dlp-dash"
    elif kind == "file":
        aria2 = find_aria2c()
        is_video = has_video_ext(variant.url) or (variant.ext and variant.ext in ("mp4", "webm", "mkv", "mov", "avi", "flv", "m4v", "ts"))
        if aria2 and not is_video:
            # Direct non-video files: run aria2c standalone for maximum speed & reliability
            aria_args = [
                aria2,
                "-c" if resume else "--no-continue",
                f"-x{connections}", f"-s{connections}", "-k1M",
                "--file-allocation=none",
                "--allow-overwrite=true",
                "-d", dest_dir,
            ]
            if output:
                name = os.path.basename(output)
                if name and "%(" not in name:
                    aria_args.extend(["-o", sanitize_filename(name, 100)])
            elif variant.ext:
                safe_title = sanitize_filename(title, 80)
                aria_args.extend(["-o", f"{safe_title}.{variant.ext}"])
            if clean_ref:
                aria_args.extend(["--referer", clean_ref])
            if clean_ua:
                aria_args.extend(["--user-agent", clean_ua])
            if clean_cookie:
                aria_args.extend(["--header", f"Cookie: {clean_cookie}"])
            if cookies_file and os.path.exists(cookies_file):
                aria_args.extend(["--load-cookies", cookies_file])
            if proxy:
                aria_args.extend(["--all-proxy", proxy])
            aria_args.append(variant.url)
            return DownloadPlan(argv=aria_args, kind="file", dest_dir=dest_dir,
                                output_template=template, engine="aria2c", url=variant.url,
                                expected_ext=variant.ext)
        elif aria2:
            args.extend([
                "--downloader", "aria2c",
                "--downloader-args",
                f"aria2c:-x{connections} -s{connections} -k1M --file-allocation=none",
            ])
            engine = "yt-dlp-aria2c"
        else:
            args.extend(["-N", str(connections), "--http-chunk-size", "10M"])
            engine = "yt-dlp-native"
    else:
        # yt-dlp extractor variant (page URL + format selector).
        args.extend(["--no-playlist", "-N", str(connections)])
        if variant.format_id:
            selector = f"{variant.format_id}+bestaudio/{variant.format_id}/best"
            args.extend(["-f", selector])
        engine = "yt-dlp-extractor"

    if is_youtube(variant.url):
        args.extend(["--remote-components", "ejs:github"])

    if variant.url.lower().startswith("magnet:"):
        from cli.report import AriaDMError
        raise AriaDMError("USAGE", "magnet links must use variant.kind='torrent'")

    args.append(variant.url)
    return DownloadPlan(argv=args, kind=kind, dest_dir=dest_dir,
                        output_template=template, engine=engine, url=variant.url,
                        expected_ext=variant.ext)


def _guess_error(lines: list[str]) -> tuple[str, str]:
    text = "\n".join(lines).lower()
    if "drm" in text or "protected by drm" in text or "widevine" in text:
        return "DRM", "content is DRM-protected"
    if "cloudflare" in text or "cf_clearance" in text or "just a moment" in text:
        return "CLOUDFLARE", "Cloudflare challenge blocked the download"
    if "login required" in text or "sign in to" in text or "private video" in text:
        return "LOGIN_REQUIRED", "login required"
    if "http error 403" in text or "forbidden" in text:
        return "AUTH", "HTTP 403 (referer/cookie may be missing)"
    if "http error 404" in text or "not found" in text:
        return "NO_STREAM", "HTTP 404 (stream may have expired)"
    if "no space left" in text or "disk full" in text:
        return "DISK", "no space left on device"
    if "permission denied" in text:
        return "DISK", "permission denied while writing output"
    if "requested format is not available" in text:
        return "NO_STREAM", "requested format is not available"
    if any(token in text for token in (
        "timed out", "timeout", "connection", "network is unreachable",
        "temporary failure in name resolution", "http error 5",
    )):
        return "NETWORK", "network error"
    return "INTERNAL", "download failed"


def _candidate_outputs(dest_dir: str, template: str, destination: str | None,
                       started_at: float) -> list[str]:
    candidates: list[str] = []
    if destination and os.path.exists(destination) and not destination.endswith((".part", ".ytdl")):
        candidates.append(destination)
    if os.path.isabs(template) and "%(" not in template and os.path.exists(template):
        candidates.append(template)

    # yt-dlp may skip an existing file and print no Destination line.
    prefix = ""
    base = os.path.basename(template)
    if "%(" in base:
        prefix = base.split("%(", 1)[0]
    try:
        for entry in os.scandir(dest_dir):
            if not entry.is_file():
                continue
            if entry.name.endswith((".part", ".ytdl", ".aria2", ".tmp")):
                continue
            if prefix and entry.name.startswith(prefix) and has_video_ext(entry.name):
                candidates.append(entry.path)
                continue
            if entry.stat().st_mtime + 1 < started_at:
                continue
            if has_video_ext(entry.name) or entry.name == os.path.basename(template):
                candidates.append(entry.path)
    except OSError:
        pass
    return candidates


def parse_progress_line(line: str) -> dict[str, Any] | None:
    """Parse yt-dlp or aria2c (HTTP/torrent) progress output into a unified dict."""
    match = _PROGRESS_RE.search(line)
    if match:
        try:
            pct = float(match.group(1))
        except ValueError:
            pct = 0.0
        return {
            "pct": round(pct, 1),
            "speed": match.group(3) or None,
            "eta": match.group(4) or None,
            "size": match.group(2) or None,
        }
    aria2_match = _ARIA2_PROGRESS_RE.search(line)
    if aria2_match:
        try:
            pct = float(aria2_match.group(3))
        except ValueError:
            pct = 0.0
        return {
            "pct": round(pct, 1),
            "speed": aria2_match.group(4) or None,
            "eta": aria2_match.group(5) or None,
            "size": aria2_match.group(2) or None,
        }
    return None


def run_plan(
    plan: DownloadPlan,
    *,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    on_log: Callable[[str], None] | None = None,
    on_spawn: Callable[[subprocess.Popen], None] | None = None,
    on_destination: Callable[[str], None] | None = None,
    new_session: bool = False,
    popen: Callable[..., subprocess.Popen] | None = None,
    timeout: float | None = None,
) -> DownloadResult:
    os.makedirs(plan.dest_dir, exist_ok=True)
    started_at = time.time()
    tail: list[str] = []
    destination: str | None = None
    merged: str | None = None
    spawn = popen or subprocess.Popen

    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if popen is None:
        popen_kwargs.update(compat.popen_detached_kwargs(new_session))
        if compat.IS_WINDOWS:
            extra_dirs = []
            for tool_path in (find_ffmpeg(), find_aria2c()):
                if tool_path:
                    parent = os.path.dirname(tool_path)
                    if parent and parent not in extra_dirs:
                        extra_dirs.append(parent)
            if extra_dirs:
                env = os.environ.copy()
                cur_path = env.get("PATH", "")
                env["PATH"] = os.pathsep.join(extra_dirs) + (os.pathsep + cur_path if cur_path else "")
                popen_kwargs["env"] = env
    elif not compat.IS_WINDOWS:
        popen_kwargs["start_new_session"] = new_session

    try:
        proc = spawn(plan.argv, **popen_kwargs)
    except FileNotFoundError as exc:
        return DownloadResult(False, 127, error_code="UNSUPPORTED", error_msg=str(exc))
    except OSError as exc:
        return DownloadResult(False, 126, error_code="INTERNAL", error_msg=str(exc))

    if on_spawn:
        on_spawn(proc)

    deadline = time.monotonic() + timeout if timeout else None
    try:
        if proc.stdout is not None:
            for raw in proc.stdout:
                line = raw.rstrip("\n")
                if not line:
                    continue
                tail.append(line)
                if len(tail) > 60:
                    tail.pop(0)
                if on_log:
                    on_log(line)

                if on_progress:
                    prog = parse_progress_line(line)
                    if prog:
                        on_progress(prog)

                dest_match = _DEST_RE.search(line) or _ARIA2_DEST_RE.search(line)
                if dest_match:
                    destination = dest_match.group(1).strip().strip('"')
                    if on_destination:
                        on_destination(destination)
                merge_match = _MERGE_RE.search(line)
                if merge_match:
                    merged = merge_match.group(1).strip().strip('"')
                    if on_destination:
                        on_destination(merged)
                if deadline and time.monotonic() > deadline:
                    proc.terminate()
                    tail.append("download timeout")
                    break
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        return DownloadResult(False, 130, error_code="CANCELLED", error_msg="cancelled by user",
                              log_tail=tail)

    if proc.returncode != 0:
        code, message = _guess_error(tail)
        return DownloadResult(False, proc.returncode, error_code=code,
                              error_msg=message, log_tail=tail)

    output = merged or destination
    if output and not os.path.exists(output):
        output = None
    if not output:
        found = _candidate_outputs(plan.dest_dir, plan.output_template, destination, started_at)
        if found:
            output = max(found, key=lambda p: os.path.getmtime(p))
    size = None
    if output and os.path.exists(output):
        try:
            size = os.path.getsize(output)
        except OSError:
            size = None
    return DownloadResult(True, 0, file=output, bytes=size, log_tail=tail)


def tool_report() -> dict[str, Any]:
    from cli.browser_sniffer import find_browser_executable
    return {
        "yt-dlp": find_ytdlp(),
        "aria2c": find_aria2c(),
        "ffmpeg": find_ffmpeg(),
        "streamlink": find_streamlink(),
        "N_m3u8DL-RE": find_nm3u8dl(),
        "brave": find_browser_executable(),
    }
