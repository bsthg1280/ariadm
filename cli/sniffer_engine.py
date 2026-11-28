# -*- coding: utf-8 -*-
"""Resolve router: yt-dlp -> static HTTP -> Playwright browser.

This module replaces the old guess-based extractors. It never invents a
resolution: variants come from yt-dlp metadata or from a real master playlist.
"""

from __future__ import annotations

import gzip
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable

from cli.browser_sniffer import BrowserSniffer, SniffResult
from cli.hls import Variant, estimate_size, probe_playlist
from cli.report import AriaDMError
from cli.util import (
    format_bytes,
    has_direct_ext,
    host_of,
    validate_url,
)

DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)

YTDLP_HOSTS = (
    "youtube.com", "youtu.be", "youtube-nocookie.com",
    "tiktok.com", "facebook.com", "fb.watch", "instagram.com",
    "twitter.com", "x.com", "bilibili.com", "vimeo.com",
    "dailymotion.com", "twitch.tv", "soundcloud.com",
    "drive.google.com", "reddit.com", "v.redd.it", "ok.ru",
    "vk.com", "streamable.com", "rumble.com", "kick.com",
)

_MEDIA_RE = re.compile(
    r"https?://[^\s\"'<>\\]+?\.(?:m3u8|mpd|mp4|webm|m4v|mov|mkv|zip|rar|7z|tar|gz|bz2|xz|iso|img|dmg|deb|rpm|exe|msi|apk|pdf|mp3|flac)(?:\?[^\s\"'<>\\]*)?",
    re.I,
)
_MEDIA_REL_RE = re.compile(
    r"[\"'(]([^\"'()\s<>]+?\.(?:m3u8|mpd|mp4|webm|m4v|mov|mkv|zip|rar|7z|tar|gz|bz2|xz|iso|img|dmg|deb|rpm|exe|msi|apk|pdf|mp3|flac)(?:\?[^\"'()\s<>]*)?)",
    re.I,
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


@dataclass
class ResolveResult:
    url: str
    final_url: str
    title: str
    referer: str
    user_agent: str
    cookies: str
    variants: list[Variant]
    engine: str
    challenge: str | None = None
    session_used: bool = False
    subtitles: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "final_url": self.final_url,
            "title": self.title,
            "engine": self.engine,
            "challenge": self.challenge,
            "session_used": self.session_used,
            "variants": [v.to_dict() for v in self.variants],
            "subtitles": list(self.subtitles),
        }


def _fetch_bytes(url: str, *, referer: str | None = None, user_agent: str = DEFAULT_UA,
                 timeout: float = 10.0, cookies: str | None = None) -> tuple[bytes, str]:
    headers = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",
    }
    if referer:
        headers["Referer"] = referer
    if cookies:
        headers["Cookie"] = cookies
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip":
            raw = gzip.decompress(raw)
        elif encoding == "deflate":
            try:
                raw = zlib.decompress(raw)
            except zlib.error:
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
        content_type = (resp.headers.get_content_type() or "").lower()
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw, f"{content_type}; charset={charset}"


def _decode(raw: bytes, content_type: str) -> str:
    match = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    charset = match.group(1) if match else "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _clean_title(raw: str) -> str:
    title = re.sub(r"\s+", " ", html_lib.unescape(raw or "")).strip()
    return title[:200] or "Video"


class VideoSniffer:
    def __init__(
        self,
        ua: str = DEFAULT_UA,
        *,
        engine: str = "auto",
        timeout: float = 30,
        no_browser: bool = False,
        headless: bool | str = "auto",
        headed_ok: bool = False,
        cdp_url: str | None = None,
        profile_dir: str | None = None,
        cookies_file: str | None = None,
        cookies_from_browser: str | None = None,
        click: str | None = None,
        no_cache: bool = False,
        ephemeral: bool = False,
        proxy: str | None = None,
        allow_private: bool = False,
        verbose: bool = False,
        log: Callable[[str], None] | None = None,
        browser_sniffer: BrowserSniffer | None = None,
    ):
        self.ua = ua or DEFAULT_UA
        self.engine = (engine or "auto").lower()
        self.timeout = float(timeout)
        self.no_browser = bool(no_browser)
        self.headless = headless
        self.headed_ok = bool(headed_ok)
        self.cdp_url = cdp_url
        self.profile_dir = profile_dir
        self.cookies_file = cookies_file
        self.cookies_from_browser = cookies_from_browser
        self.click = click
        self.no_cache = no_cache
        self.ephemeral = ephemeral
        self.proxy = proxy
        self.allow_private = allow_private
        self.verbose = verbose
        self._log_cb = log or (lambda _msg: None)
        self._browser = browser_sniffer
        self._owns_browser = browser_sniffer is None
        self._browser_lock = threading.Lock()
        self._local = threading.local()
        self._last_ytdlp_error = ""

    @property
    def last_challenge(self) -> str | None:
        return getattr(self._local, "challenge", None)

    @last_challenge.setter
    def last_challenge(self, value: str | None) -> None:
        self._local.challenge = value

    # ------------------------------------------------------------------ public
    def resolve(self, page_url: str, quality: str = "best", retries: int = 2) -> ResolveResult:
        try:
            page_url = validate_url(page_url.strip(), allow_private=self.allow_private)
        except ValueError as exc:
            raise AriaDMError("USAGE", str(exc)) from exc
        self.last_challenge = None

        if page_url.lower().startswith("magnet:") or page_url.lower().endswith(".torrent"):
            return self._resolve_torrent(page_url)

        if self.engine == "browser":
            return self._resolve_browser(page_url)
        if self.engine == "ytdlp":
            result = self._resolve_ytdlp(page_url)
            if result:
                return result
            raise AriaDMError("NO_STREAM", self._last_ytdlp_error or "yt-dlp found no video formats")
        if self.engine == "http":
            result = self._resolve_http(page_url)
            if result:
                return result
            if self.last_challenge:
                raise AriaDMError("CLOUDFLARE", "static HTTP request hit a challenge")
            raise AriaDMError("NO_STREAM", "no media URL found in HTML")

        # auto: cheap engines first, browser last.
        host = host_of(page_url)
        known_extractor = any(host == known or host.endswith("." + known)
                              for known in YTDLP_HOSTS)
        if known_extractor:
            result = self._resolve_ytdlp(page_url)
            if result and result.variants:
                return result
            # HTML on these sites is a shell; regex fallback only produces
            # placeholders like /manifest.webm. Go straight to the browser.
            if self.no_browser:
                raise AriaDMError("NO_STREAM",
                                  self._last_ytdlp_error or "yt-dlp found no video formats")
            return self._resolve_browser(page_url)

        for attempt in range(max(1, int(retries) + 1)):
            result = self._resolve_http(page_url)
            if result and result.variants:
                return result
            if self.last_challenge:
                break
            if attempt < retries:
                time.sleep(0.4)

        if self.no_browser:
            if self.last_challenge:
                raise AriaDMError("CLOUDFLARE", "challenge detected; browser disabled")
            raise AriaDMError("NO_STREAM", "no stream found (browser disabled)")

        return self._resolve_browser(page_url)

    def close(self) -> None:
        if self._browser is not None and self._owns_browser:
            self._browser.close()
        self._browser = None

    # -------------------------------------------------------------- torrent
    def _resolve_torrent(self, url: str) -> ResolveResult:
        title = "BitTorrent"
        if url.lower().startswith("magnet:"):
            match = re.search(r"[?&]dn=([^&]+)", url)
            if match:
                title = urllib.parse.unquote_plus(match.group(1))
        variant = Variant(url=url, kind="torrent", name="P2P Swarm", height=None)
        return ResolveResult(
            url=url, final_url=url, title=title, referer="",
            user_agent=self.ua, cookies="", variants=[variant], engine="torrent",
        )

    # --------------------------------------------------------------- yt-dlp
    def _resolve_ytdlp(self, page_url: str) -> ResolveResult | None:
        ytdlp = shutil.which("yt-dlp") or (
            os.path.expanduser("~/.local/bin/yt-dlp")
            if os.path.exists(os.path.expanduser("~/.local/bin/yt-dlp")) else None
        )
        if not ytdlp:
            self._last_ytdlp_error = "yt-dlp not found"
            return None
        cmd = [
            ytdlp,
            "--no-download",
            "--dump-json",
            "--no-playlist",
            "--no-warnings",
            "--socket-timeout", str(max(5, int(self.timeout))),
            page_url,
        ]
        if any(h in page_url for h in YTDLP_HOSTS[:3]):
            cmd[-1:-1] = ["--remote-components", "ejs:github"]
        if self.cookies_file:
            cmd[-1:-1] = ["--cookies", self.cookies_file]
        elif self.cookies_from_browser:
            cmd[-1:-1] = ["--cookies-from-browser", self.cookies_from_browser]
        self._log(f"yt-dlp resolve: {page_url}")
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=max(30, self.timeout * 2 + 10),
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            self._log(f"yt-dlp failed: {exc}")
            self._last_ytdlp_error = f"yt-dlp failed: {exc}"
            return None
        if proc.returncode != 0 or not proc.stdout.strip():
            self._log(f"yt-dlp exit {proc.returncode}")
            error_lines = (proc.stderr or "").strip().splitlines()
            self._last_ytdlp_error = error_lines[-1] if error_lines else f"yt-dlp exit {proc.returncode}"
            return None
        try:
            data = json.loads(proc.stdout.splitlines()[0])
        except ValueError:
            return None

        title = _clean_title(data.get("title") or "Video")
        variants: list[Variant] = []
        best_by_height: dict[int, Variant] = {}
        for fmt in data.get("formats") or []:
            if fmt.get("vcodec") in (None, "none"):
                continue
            height = fmt.get("height")
            if not height:
                continue
            height = int(height)
            size = fmt.get("filesize") or fmt.get("filesize_approx") or 0
            variant = Variant(
                url=page_url,
                height=height,
                width=fmt.get("width"),
                bandwidth=int(fmt.get("tbr") * 1000) if fmt.get("tbr") else None,
                codecs=fmt.get("vcodec"),
                kind="ytdlp",
                name=fmt.get("format_note") or fmt.get("format_id"),
                format_id=str(fmt.get("format_id")) if fmt.get("format_id") else None,
                ext=fmt.get("ext"),
                filesize=int(size) if size else None,
                duration=float(data.get("duration")) if data.get("duration") else None,
            )
            previous = best_by_height.get(height)
            if previous is None or (variant.filesize or 0) > (previous.filesize or 0):
                best_by_height[height] = variant
        variants = sorted(best_by_height.values(), key=lambda v: v.height or 0, reverse=True)

        if not variants and data.get("url"):
            variants.append(Variant(
                url=data["url"], height=data.get("height"), width=data.get("width"),
                kind="file", ext=data.get("ext"),
                filesize=data.get("filesize") or data.get("filesize_approx"),
                duration=data.get("duration"),
            ))

        if not variants:
            return None
        return ResolveResult(
            url=page_url, final_url=data.get("webpage_url") or page_url,
            title=title, referer=page_url, user_agent=self.ua, cookies="",
            variants=variants, engine="yt-dlp",
        )

    # ------------------------------------------------------------------ http
    def _resolve_http(self, page_url: str) -> ResolveResult | None:
        parsed = urllib.parse.urlparse(page_url)
        path = parsed.path.lower()
        headers = {"Referer": page_url, "User-Agent": self.ua}

        # Direct playlist/file URL: do not download a 1 GB file just to sniff it.
        if path.endswith((".m3u8", ".vl")):
            playlist_title = os.path.splitext(os.path.basename(path))[0] or "Video"
            try:
                info = probe_playlist(page_url, headers=headers, timeout=self.timeout)
            except Exception as exc:
                self._log(f"playlist probe failed: {exc}")
                return None
            if info.kind == "master" and info.variants:
                return ResolveResult(
                    url=page_url, final_url=page_url, title=playlist_title,
                    referer=page_url, user_agent=self.ua, cookies="",
                    variants=info.variants, engine="http",
                )
            if info.kind == "media":
                return ResolveResult(
                    url=page_url, final_url=page_url, title=playlist_title,
                    referer=page_url, user_agent=self.ua, cookies="",
                    variants=[Variant(url=page_url, kind="hls", duration=info.duration)],
                    engine="http",
                )
            return None
        if path.endswith(".mpd"):
            return ResolveResult(
                url=page_url, final_url=page_url,
                title=os.path.splitext(os.path.basename(path))[0] or "Video",
                referer=page_url, user_agent=self.ua, cookies="",
                variants=[Variant(url=page_url, kind="dash")], engine="http",
            )
        if has_direct_ext(path):
            ext = os.path.splitext(path)[1].lstrip(".").lower() or None
            title = os.path.splitext(os.path.basename(path))[0] or "File"
            return ResolveResult(
                url=page_url, final_url=page_url,
                title=title,
                referer=page_url, user_agent=self.ua, cookies="",
                variants=[Variant(url=page_url, kind="file", ext=ext)],
                engine="http",
            )

        try:
            raw, content_type = _fetch_bytes(
                page_url, referer=page_url, user_agent=self.ua, timeout=self.timeout
            )
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 503):
                server = (exc.headers.get("Server") or "").lower() if exc.headers else ""
                if "cloudflare" in server or (exc.headers and exc.headers.get("cf-mitigated")):
                    self.last_challenge = "cloudflare"
            self._log(f"HTTP {exc.code}: {page_url}")
            return None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            self._log(f"HTTP fetch failed: {exc}")
            return None

        is_binary_type = (
            content_type.startswith(("video/", "audio/", "image/"))
            or content_type.lower() in (
                "application/zip", "application/x-zip-compressed",
                "application/x-rar", "application/x-7z-compressed",
                "application/x-tar", "application/gzip", "application/x-bzip2",
                "application/x-xz", "application/pdf", "application/octet-stream",
                "application/x-iso9660-image", "application/vnd.android.package-archive",
                "application/x-msdos-program", "application/x-msdownload",
                "application/x-debian-package", "application/x-redhat-package-manager",
            )
            or "attachment" in content_type.lower()
        )
        if is_binary_type:
            parsed = urllib.parse.urlparse(page_url)
            ext = os.path.splitext(parsed.path)[1].lstrip(".").lower() or None
            title = os.path.splitext(os.path.basename(parsed.path))[0] or "Download"
            return ResolveResult(
                url=page_url, final_url=page_url, title=title, referer=page_url,
                user_agent=self.ua, cookies="",
                variants=[Variant(url=page_url, kind="file", ext=ext)],
                engine="http",
            )

        text = _decode(raw, content_type)
        title_match = _TITLE_RE.search(text)
        title = _clean_title(title_match.group(1)) if title_match else "Video"
        # JSON/JS often escapes slashes.
        text = text.replace("\\/", "/")
        found = list(_MEDIA_RE.findall(text))
        for relative in _MEDIA_REL_RE.findall(text):
            if relative.startswith(("http://", "https://")):
                continue
            found.append(urllib.parse.urljoin(page_url, relative))
        found = list(dict.fromkeys(found))
        if not found:
            return None

        headers = {"Referer": page_url, "User-Agent": self.ua}
        variants: list[Variant] = []
        for media_url in found[:10]:
            path = urllib.parse.urlparse(media_url).path.lower()
            if path.endswith((".m3u8", ".vl")) or ".m3u8" in media_url.lower():
                try:
                    info = probe_playlist(media_url, headers=headers, timeout=min(10.0, self.timeout))
                except Exception as exc:
                    self._log(f"playlist probe failed: {exc}")
                    continue
                if info.kind == "master" and info.variants:
                    variants.extend(info.variants)
                elif info.kind == "media":
                    variants.append(Variant(url=media_url, kind="hls", duration=info.duration))
                else:
                    variants.append(Variant(url=media_url, kind="hls"))
            elif path.endswith(".mpd"):
                variants.append(Variant(url=media_url, kind="dash"))
            else:
                ext = os.path.splitext(path)[1].lstrip(".").lower() or None
                variants.append(Variant(url=media_url, kind="file", ext=ext))

        if not variants:
            return None
        return ResolveResult(
            url=page_url, final_url=page_url, title=title, referer=page_url,
            user_agent=self.ua, cookies="", variants=variants, engine="http",
        )

    # --------------------------------------------------------------- browser
    def _resolve_browser(self, page_url: str) -> ResolveResult:
        if self.no_browser:
            raise AriaDMError("NO_STREAM", "browser engine disabled by --no-browser")
        with self._browser_lock:
            sniffer = self._get_browser()
            try:
                result: SniffResult = sniffer.sniff(page_url)
            except AriaDMError:
                raise
            except Exception as exc:
                raise AriaDMError("INTERNAL", f"browser sniff failed: {exc}") from exc
        self.last_challenge = result.challenge
        return ResolveResult(
            url=page_url,
            final_url=result.final_url or page_url,
            title=result.title or "Video",
            referer=result.referer or page_url,
            user_agent=result.user_agent or self.ua,
            cookies=result.cookies,
            variants=result.variants,
            engine="browser",
            challenge=result.challenge,
            session_used=result.session_used,
            subtitles=list(getattr(result, "subtitles", []) or []),
        )

    def _get_browser(self) -> BrowserSniffer:
        if self._browser is None:
            self._browser = BrowserSniffer(
                headless=self.headless,
                profile_dir=self.profile_dir,
                timeout=self.timeout,
                headed_ok=self.headed_ok,
                cdp_url=self.cdp_url,
                click=self.click,
                cookies_file=self.cookies_file,
                ephemeral=self.ephemeral,
                no_cache=self.no_cache,
                proxy=self.proxy,
                allow_private=self.allow_private,
                verbose=self.verbose,
                log=self._log,
            )
        return self._browser

    # ------------------------------------------------------------ compat API
    def analyze(self, page_url: str) -> dict[str, Any]:
        """Legacy dict shape kept for older callers/GUI."""
        try:
            result = self.resolve(page_url)
        except AriaDMError as exc:
            return {
                "url": page_url,
                "title": "No stream",
                "formats": [],
                "error": exc.message,
                "error_code": exc.code,
            }
        formats = []
        for index, variant in enumerate(result.variants, 1):
            size = variant.filesize or estimate_size(variant.duration, variant.bandwidth)
            format_arg = None
            if variant.format_id:
                format_arg = f"{variant.format_id}+bestaudio/{variant.format_id}/best"
            formats.append({
                "id": str(index),
                "resolution": f"{variant.height}p" if variant.height else variant.label,
                "height": variant.height or 0,
                "size": format_bytes(size) if size else "--",
                "ext": variant.ext or "mp4",
                "stream_url": variant.url,
                "format_arg": format_arg,
                "type": {
                    "hls": "HLS", "dash": "DASH", "file": "Direct",
                    "ytdlp": "YTDL", "torrent": "BitTorrent",
                }.get(variant.kind, variant.kind.upper()),
                "kind": variant.kind,
            })
        return {
            "url": result.url,
            "title": result.title,
            "engine": result.engine,
            "referer": result.referer,
            "formats": formats,
        }

    def _log(self, message: str) -> None:
        if self.verbose:
            self._log_cb(message)
