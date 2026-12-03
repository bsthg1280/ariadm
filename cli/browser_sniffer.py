# -*- coding: utf-8 -*-
"""Playwright/CDP media sniffer with session reuse and Cloudflare detection.

The sniffer only discovers URLs and headers. Downloading is delegated to
yt-dlp/aria2c, so this module never re-implements extractors.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from cli import compat, paths
from cli.hls import PlaylistInfo, Variant, probe_playlist
from cli.report import AriaDMError
from cli.util import host_of, sanitize_filename, sha1_hex, validate_url

SKIP_EXTENSIONS = (
    ".ts", ".m4s", ".aac", ".vtt", ".srt", ".key", ".jpg", ".jpeg", ".png",
    ".gif", ".webp", ".svg", ".ico", ".css", ".js", ".woff", ".woff2",
)
FILE_EXTENSIONS = (".mp4", ".webm", ".m4v", ".mov", ".mkv")
BLOCKED_RESOURCE_TYPES = {"image", "font", "stylesheet"}

CACHE_TTL = 30 * 60


@dataclass
class SniffResult:
    page_url: str
    final_url: str = ""
    title: str = ""
    referer: str = ""
    user_agent: str = ""
    cookies: str = ""
    variants: list[Variant] = field(default_factory=list)
    subtitles: list[dict[str, Any]] = field(default_factory=list)
    engine: str = "browser"
    challenge: str | None = None
    session_used: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_url": self.page_url,
            "final_url": self.final_url,
            "title": self.title,
            "referer": self.referer,
            "user_agent": self.user_agent,
            "cookies": self.cookies,
            "variants": [v.to_dict() for v in self.variants],
            "subtitles": list(self.subtitles),
            "engine": self.engine,
            "challenge": self.challenge,
            "session_used": self.session_used,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SniffResult":
        variants = []
        for raw in data.get("variants") or []:
            if not isinstance(raw, dict) or not raw.get("url"):
                continue
            variants.append(
                Variant(
                    url=raw["url"],
                    height=raw.get("height"),
                    width=raw.get("width"),
                    bandwidth=raw.get("bandwidth"),
                    codecs=raw.get("codecs"),
                    kind=raw.get("kind", "hls"),
                    name=raw.get("name"),
                    format_id=raw.get("format_id"),
                    ext=raw.get("ext"),
                    filesize=raw.get("filesize"),
                    duration=raw.get("duration"),
                )
            )
        subtitles = [
            dict(s) for s in (data.get("subtitles") or [])
            if isinstance(s, dict) and s.get("url")
        ]
        return cls(
            page_url=data.get("page_url", ""),
            final_url=data.get("final_url", ""),
            title=data.get("title", ""),
            referer=data.get("referer", ""),
            user_agent=data.get("user_agent", ""),
            cookies=data.get("cookies", ""),
            variants=variants,
            subtitles=subtitles,
            engine=data.get("engine", "browser"),
            challenge=data.get("challenge"),
            session_used=bool(data.get("session_used")),
        )


def find_browser_executable() -> str | None:
    if compat.IS_WINDOWS:
        local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        prog_files = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
        prog_files_x86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
        extra_paths = [
            prog_files / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            prog_files_x86 / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            local_app / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            prog_files / "Google" / "Chrome" / "Application" / "chrome.exe",
            prog_files_x86 / "Google" / "Chrome" / "Application" / "chrome.exe",
            local_app / "Google" / "Chrome" / "Application" / "chrome.exe",
            prog_files_x86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            prog_files / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ]
        return compat.find_executable(
            ("brave", "chrome", "msedge"),
            extra_paths=extra_paths,
        )
    return compat.find_executable((
        "brave", "brave-browser", "brave-browser-stable",
        "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
    ))


def _load_sync_playwright():
    backend = os.environ.get("ARIADM_BROWSER", "playwright").strip().lower()
    try:
        if backend == "patchright":
            from patchright.sync_api import sync_playwright  # type: ignore
        else:
            from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError as exc:
        raise AriaDMError(
            "UNSUPPORTED",
            "Playwright is not installed. Run: pip install 'ariadm[browser]' "
            "or pip install playwright && playwright install brave",
        ) from exc
    return sync_playwright


def load_netscape_cookies(path: str | os.PathLike) -> list[dict[str, Any]]:
    """Read a Netscape cookies.txt file into Playwright cookie dicts."""
    cookies: list[dict[str, Any]] = []
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise AriaDMError("USAGE", f"cannot read cookies file: {exc}") from exc
    for line in text.splitlines():
        line = line.strip()
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        http_only = line.startswith("#HttpOnly_")
        if http_only:
            line = line[len("#HttpOnly_"):]
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, cpath, secure, expires, name, value = parts[:7]
        try:
            expires_int = int(float(expires))
        except ValueError:
            expires_int = 0
        cookie = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": cpath or "/",
            "secure": secure.upper() == "TRUE",
            "httpOnly": http_only,
        }
        if expires_int > 0:
            cookie["expires"] = expires_int
        cookies.append(cookie)
    return cookies


def _normalise_headers(headers: dict[str, str] | None) -> dict[str, str]:
    if not headers:
        return {}
    return {str(k).lower(): v for k, v in headers.items()}


SUBTITLE_EXTENSIONS = (".vtt", ".srt", ".ass", ".ssa", ".ttml", ".dfxp")


def _looks_like_subtitle(url: str, content_type: str) -> str | None:
    parsed = urlparse(url)
    path = parsed.path.lower()
    if path.endswith(SUBTITLE_EXTENSIONS):
        return os.path.splitext(path)[1].lstrip(".")
    if "/api/timedtext" in path or "timedtext" in path:
        return "timedtext"
    if any(tok in content_type for tok in ("text/vtt", "subrip", "text/srt", "ttml+xml", "text/x-ssa")):
        if "vtt" in content_type:
            return "vtt"
        if "subrip" in content_type or "srt" in content_type:
            return "srt"
        return "sub"
    return None


def _looks_like_playlist(url: str, content_type: str) -> str | None:
    parsed = urlparse(url)
    path = parsed.path.lower()
    query = (parsed.query or "").lower()
    if path.endswith(SKIP_EXTENSIONS):
        return None
    if path.endswith(".mpd") or ".mpd" in path or ".mpd" in query or "dash+xml" in content_type:
        return "dash"
    if path.endswith((".m3u8", ".vl")) or ".m3u8" in path or ".m3u8" in query or "mpegurl" in content_type:
        return "hls"
    if "/manifest" in path and "json" not in content_type and "javascript" not in content_type and "html" not in content_type:
        return "hls"
    if path.endswith(FILE_EXTENSIONS):
        return "file"
    if content_type.startswith("video/") and "mp2t" not in content_type:
        return "file"
    return None


def _clean_stale_profile_locks(profile_dir: str) -> None:
    """Remove stale Chromium Singleton* files left by crashed/killed browser runs."""
    p = Path(profile_dir)
    lock_link = p / "SingletonLock"
    if not lock_link.exists() and not lock_link.is_symlink():
        return
    if lock_link.is_symlink():
        try:
            target = os.readlink(lock_link)
            pid_part = target.rsplit("-", 1)[-1]
            pid = int(pid_part)
            if compat.is_pid_alive(pid):
                return
        except (OSError, ValueError):
            pass
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            (p / name).unlink(missing_ok=True)
        except OSError:
            pass


class BrowserSniffer:
    def __init__(
        self,
        *,
        headless: bool | str = "auto",
        profile_dir: str | None = None,
        timeout: float = 30,
        headed_ok: bool = False,
        headed_wait: float | None = None,
        cdp_url: str | None = None,
        storage_state: str | None = None,
        locale: str = "vi-VN",
        timezone: str = "Asia/Ho_Chi_Minh",
        block_assets: bool = True,
        click: str | None = None,
        cookies_file: str | None = None,
        ephemeral: bool = False,
        no_cache: bool = False,
        proxy: str | None = None,
        allow_private: bool = False,
        verbose: bool = False,
        log: Callable[[str], None] | None = None,
    ):
        self.headless = headless
        self.profile_dir = str(Path(profile_dir).expanduser()) if profile_dir else str(paths.default_profile_dir())
        self.timeout = float(timeout)
        self.headed_ok = bool(headed_ok)
        self.headed_wait = float(headed_wait if headed_wait is not None else max(self.timeout, 120))
        self.cdp_url = cdp_url
        self.storage_state = storage_state
        self.locale = locale
        self.timezone = timezone
        self.block_assets = block_assets
        self.click = click
        self.cookies_file = cookies_file
        self.ephemeral = ephemeral
        self.no_cache = no_cache
        self.proxy = proxy
        self.allow_private = allow_private
        self.verbose = verbose
        self._log = log or (lambda _msg: None)

        self._pw = None
        self._browser = None
        self._context = None
        self._owns_context = False
        self._started = False
        self._started_headless: bool | None = None
        # Only block media after a manifest/stream URL is already captured.
        self._block_media = False
        self._challenge: str | None = None
        self._candidates: dict[str, dict[str, Any]] = {}
        self._subtitles: dict[str, dict[str, Any]] = {}
        self._request_headers: dict[str, dict[str, str]] = {}
        self._final_url = ""
        self._session_used = False
        self._current_url = ""

    # ------------------------------------------------------------------ public
    def sniff(self, url: str) -> SniffResult:
        url = validate_url(url, allow_private=self.allow_private)
        self._current_url = url
        cached = self._read_cache(url)
        if cached is not None:
            self._log(f"sniff cache hit: {url}")
            return cached

        headless = self._initial_headless()
        self._start(headless)
        result = self._sniff_once(url)

        if (
            result.challenge
            and headless
            and self.headed_ok
            and not self.cdp_url
        ):
            self._log(f"challenge detected ({result.challenge}); retrying headed")
            self.close()
            self._start(False)
            result = self._sniff_once(url, timeout=self.headed_wait)

        if result.variants and not self.ephemeral:
            self._save_session(result)
            self._write_cache(url, result)
        if not result.variants and result.challenge:
            raise AriaDMError("CLOUDFLARE", f"challenge not solved: {result.challenge}")
        if not result.variants:
            raise AriaDMError("NO_STREAM", "no media stream found in browser")
        return result

    def close(self) -> None:
        try:
            if self._context is not None and self._owns_context:
                self._context.close()
        except Exception:
            pass
        try:
            if self._browser is not None and self.cdp_url is None:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._pw = None
        self._browser = None
        self._context = None
        self._owns_context = False
        self._started = False

    # ------------------------------------------------------------------ browser
    def _initial_headless(self) -> bool:
        if isinstance(self.headless, str):
            if self.headless.lower() == "auto":
                return True
            return self.headless.lower() not in ("false", "0", "no", "headed")
        return bool(self.headless)

    def _apply_storage_state(self, state_path: str) -> None:
        """Apply saved Playwright storage_state JSON to a persistent context.

        launch_persistent_context() does not accept `storage_state=` directly,
        so cookies and origin localStorage are restored after launch.
        """
        try:
            state = json.loads(Path(state_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self._log(f"cannot read session {state_path}: {exc}")
            return
        if not isinstance(state, dict) or self._context is None:
            return

        cookies = state.get("cookies")
        if isinstance(cookies, list) and cookies:
            try:
                self._context.add_cookies(cookies)
                self._session_used = True
                self._log(f"reusing session cookies: {state_path}")
            except Exception as exc:
                self._log(f"cannot restore cookies: {exc}")

        origins = state.get("origins")
        if isinstance(origins, list) and origins:
            storage_map: dict[str, dict[str, str]] = {}
            for entry in origins:
                if not isinstance(entry, dict) or not entry.get("origin"):
                    continue
                items = entry.get("localStorage") or []
                if not items:
                    continue
                kv = {str(it["name"]): str(it["value"]) for it in items if isinstance(it, dict) and "name" in it and "value" in it}
                if kv:
                    storage_map[str(entry["origin"])] = kv
            if storage_map:
                script = (
                    "((entries) => {"
                    "  const items = entries[window.location.origin];"
                    "  if (!items) return;"
                    "  for (const [k, v] of Object.entries(items)) {"
                    "    try { window.localStorage.setItem(k, v); } catch {}"
                    "  }"
                    "})(" + json.dumps(storage_map) + ");"
                )
                try:
                    self._context.add_init_script(script)
                    self._session_used = True
                except Exception:
                    pass

    def _start(self, headless: bool) -> None:
        if self._started:
            return
        sync_playwright = _load_sync_playwright()
        self._pw = sync_playwright().start()
        self._started_headless = headless

        try:
            if self.cdp_url:
                self._log(f"connecting CDP: {self.cdp_url}")
                self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
                if self._browser.contexts:
                    self._context = self._browser.contexts[0]
                    self._owns_context = False
                else:
                    self._context = self._browser.new_context()
                    self._owns_context = True
                self._session_used = True
            else:
                paths.ensure_dir(self.profile_dir)
                _clean_stale_profile_locks(self.profile_dir)
                kwargs: dict[str, Any] = {
                    "user_data_dir": self.profile_dir,
                    "headless": headless,
                    "locale": self.locale,
                    "timezone_id": self.timezone,
                    "viewport": {"width": 1366, "height": 768},
                    "args": ["--disable-blink-features=AutomationControlled"],
                    "extra_http_headers": {
                        "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
                    },
                }
                executable = find_browser_executable()
                if executable:
                    kwargs["executable_path"] = executable
                else:
                    kwargs["channel"] = "chrome"
                if self.proxy:
                    kwargs["proxy"] = {"server": self.proxy}
                self._context = self._pw.chromium.launch_persistent_context(**kwargs)
                self._owns_context = True

                state_path = self._state_path()
                if state_path and os.path.exists(state_path):
                    self._apply_storage_state(state_path)

            if self.cookies_file:
                cookies = load_netscape_cookies(self.cookies_file)
                if cookies:
                    self._context.add_cookies(cookies)
                    self._session_used = True
                    self._log(f"loaded {len(cookies)} cookies from file")

            if self.block_assets:
                self._context.route("**/*", self._route_handler)

            self._started = True
        except Exception:
            self.close()
            raise

    def _route_handler(self, route) -> None:
        try:
            resource_type = route.request.resource_type
            if resource_type in BLOCKED_RESOURCE_TYPES:
                route.abort()
                return
            if resource_type == "media" and self._block_media:
                route.abort()
                return
            route.continue_()
        except Exception:
            try:
                route.continue_()
            except Exception:
                pass

    def _sniff_once(self, url: str, timeout: float | None = None) -> SniffResult:
        timeout = float(timeout or self.timeout)
        self._candidates.clear()
        self._request_headers.clear()
        self._subtitles = {}
        self._challenge = None
        self._block_media = False
        self._final_url = url

        page = self._context.new_page()
        page.on("response", self._on_response)
        page.on("request", self._on_request)
        page.on("framenavigated", self._on_frame_navigated)

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
            if self.click:
                try:
                    page.click(self.click, timeout=min(10, timeout) * 1000)
                except Exception as exc:
                    self._log(f"click failed: {exc}")
            self._wait_for_media(page, timeout)
            self._collect_dom_subtitles(page)
            try:
                title = page.title()
            except Exception:
                title = ""
            final_url = page.url or url
            self._final_url = final_url
            if not self._challenge:
                self._challenge = self._detect_challenge(page, title)
            cookies = self._cookie_header()
            referer, user_agent = self._best_headers(final_url)
            variants = self._probe_candidates(referer, user_agent, cookies)
            return SniffResult(
                page_url=url,
                final_url=final_url,
                title=title,
                referer=referer,
                user_agent=user_agent,
                cookies=cookies,
                variants=variants,
                subtitles=list(self._subtitles.values()),
                engine="browser",
                challenge=self._challenge,
                session_used=self._session_used,
            )
        finally:
            try:
                page.close()
            except Exception:
                pass

    def _wait_for_media(self, page, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        playlist_seen_at = None
        file_seen_at = None
        ticks = 0
        while time.monotonic() < deadline:
            try:
                page.wait_for_timeout(250)
            except Exception:
                break
            ticks += 1
            kinds = {rec["kind"] for rec in self._candidates.values()}
            if "hls" in kinds or "dash" in kinds:
                if not self._started_headless:
                    self._challenge = None
                if playlist_seen_at is None:
                    playlist_seen_at = time.monotonic()
                    self._block_media = True
                if time.monotonic() - playlist_seen_at >= 0.8:
                    break
            elif "file" in kinds:
                if not self._started_headless:
                    self._challenge = None
                if file_seen_at is None:
                    file_seen_at = time.monotonic()
                if time.monotonic() - file_seen_at >= 1.2:
                    break
            if ticks % 4 == 0:
                try:
                    detected = self._detect_challenge(page, page.title())
                except Exception:
                    detected = None
                if detected:
                    self._challenge = detected
                elif not self._started_headless and self._challenge:
                    # User solved the challenge in headed mode.
                    self._challenge = None
            if self._challenge:
                # Headless cannot solve it: fail fast and let sniff() retry headed.
                if not self.headed_ok or self._started_headless:
                    break

    # ----------------------------------------------------------------- listeners
    def _on_response(self, response) -> None:
        try:
            url = response.url
            status = response.status
            headers = _normalise_headers(response.headers)
        except Exception:
            return
        if status in (403, 503):
            if "cloudflare" in headers.get("server", "") or "cf-mitigated" in headers:
                self._challenge = "cloudflare"
        ct = headers.get("content-type", "")
        sub_fmt = _looks_like_subtitle(url, ct)
        if sub_fmt:
            self._remember_subtitle(url, fmt=sub_fmt, source="network")
            return
        kind = _looks_like_playlist(url, ct)
        if not kind:
            return
        self._remember(url, kind, headers, None)

    def _on_request(self, request) -> None:
        try:
            url = request.url
            headers = _normalise_headers(request.headers)
            resource_type = request.resource_type
        except Exception:
            return
        ct = headers.get("content-type", "")
        sub_fmt = _looks_like_subtitle(url, ct)
        if sub_fmt:
            self._remember_subtitle(url, fmt=sub_fmt, source="network")
            return
        kind = _looks_like_playlist(url, ct)
        if not kind:
            if resource_type == "media":
                kind = "file"
            else:
                return
        self._remember(url, kind, headers, headers)

    def _remember_subtitle(
        self,
        url: str,
        *,
        fmt: str = "",
        lang: str = "",
        label: str = "",
        source: str = "network",
    ) -> None:
        if not url or not url.startswith(("http://", "https://")):
            return
        prev = self._subtitles.get(url)
        if prev is None:
            self._subtitles[url] = {
                "url": url,
                "format": fmt or os.path.splitext(urlparse(url).path.lower())[1].lstrip(".") or "sub",
                "lang": lang,
                "label": label,
                "source": source,
            }
        else:
            if lang and not prev.get("lang"):
                prev["lang"] = lang
            if label and not prev.get("label"):
                prev["label"] = label

    def _collect_dom_subtitles(self, page) -> None:
        try:
            frames = page.frames
        except Exception:
            return
        for frame in frames:
            try:
                items = frame.evaluate("""() => {
                    const out = [];
                    for (const t of document.querySelectorAll('track[src]')) {
                        const kind = (t.kind || '').toLowerCase();
                        if (!kind || kind === 'subtitles' || kind === 'captions') {
                            out.push({ url: t.src, lang: t.srclang || '', label: t.label || '' });
                        }
                    }
                    for (const el of document.querySelectorAll('[data-subtitle]')) {
                        const raw = (el.getAttribute('data-subtitle') || '').trim();
                        if (raw) {
                            out.push({ url: raw, lang: el.getAttribute('data-lang') || '', label: el.textContent ? el.textContent.trim().slice(0, 60) : '' });
                        }
                    }
                    return out;
                }""")
                base = frame.url or self._final_url
                for it in items or []:
                    u = urljoin(base, str(it.get("url") or "").strip())
                    if u.startswith(("http://", "https://")):
                        self._remember_subtitle(
                            u,
                            lang=str(it.get("lang") or ""),
                            label=str(it.get("label") or ""),
                            source="dom",
                        )
            except Exception:
                continue

    def _on_frame_navigated(self, frame) -> None:
        try:
            if frame.parent_frame is None:
                self._final_url = frame.url
        except Exception:
            pass

    def _remember(self, url: str, kind: str, headers: dict[str, str],
                  request_headers: dict[str, str] | None) -> None:
        if url in self._candidates:
            return
        priority = {"hls": 0, "dash": 1, "file": 2}.get(kind, 3)
        self._candidates[url] = {
            "url": url,
            "kind": kind,
            "priority": priority,
            "content_type": headers.get("content-type", ""),
        }
        if request_headers:
            self._request_headers[url] = request_headers

    # ------------------------------------------------------------------ parsing
    def _probe_candidates(self, referer: str, user_agent: str, cookies: str) -> list[Variant]:
        variants: list[Variant] = []
        seen: set[str] = set()
        headers = {"Referer": referer, "User-Agent": user_agent, "Cookie": cookies}
        ordered = sorted(self._candidates.values(), key=lambda r: r["priority"])
        for rec in ordered[:12]:
            url = rec["url"]
            if url in seen:
                continue
            seen.add(url)
            if rec["kind"] == "hls":
                info: PlaylistInfo | None = None
                try:
                    info = probe_playlist(url, headers=headers, timeout=min(10.0, self.timeout))
                except Exception as exc:
                    self._log(f"playlist probe failed: {exc}")
                if info and info.subtitles:
                    for sub in info.subtitles:
                        self._remember_subtitle(
                            sub.url,
                            fmt="m3u8" if ".m3u8" in sub.url.lower() else "",
                            lang=sub.lang or "",
                            label=sub.name or "",
                            source="hls",
                        )
                if info and info.kind == "master" and info.variants:
                    variants.extend(info.variants)
                    self._block_media = True
                    break
                if info and info.kind == "media":
                    variants.append(
                        Variant(url=url, kind="hls", height=None, duration=info.duration)
                    )
                else:
                    variants.append(Variant(url=url, kind="hls", height=None))
            elif rec["kind"] == "dash":
                variants.append(Variant(url=url, kind="dash", height=None))
            else:
                parsed = urlparse(url)
                ext = os.path.splitext(parsed.path)[1].lstrip(".").lower() or None
                variants.append(Variant(url=url, kind="file", ext=ext, height=None))
        return variants

    def _best_headers(self, final_url: str) -> tuple[str, str]:
        referer = ""
        user_agent = ""
        for headers in self._request_headers.values():
            referer = referer or headers.get("referer", "")
            user_agent = user_agent or headers.get("user-agent", "")
        return referer or final_url, user_agent

    def _cookie_header(self) -> str:
        urls = [u for u in (self._current_url, self._final_url) if u and u.startswith("http")]
        for cand in list(self._candidates.keys())[:5]:
            if cand.startswith("http") and cand not in urls:
                urls.append(cand)
        try:
            cookies = self._context.cookies(urls) if urls else self._context.cookies()
        except Exception:
            return ""
        seen: set[tuple[str, str]] = set()
        parts: list[str] = []
        for c in cookies:
            name = c.get("name")
            val = c.get("value", "")
            if not name or (name, val) in seen:
                continue
            seen.add((name, val))
            parts.append(f"{name}={val}")
        return "; ".join(parts)

    def _detect_challenge(self, page, title: str) -> str | None:
        title_lower = (title or "").lower()
        markers = (
            "just a moment", "attention required", "checking your browser",
            "verify you are human", "ddos protection", "cf-challenge",
        )
        if any(marker in title_lower for marker in markers):
            return "cloudflare"
        try:
            for frame in page.frames:
                frame_url = (frame.url or "").lower()
                if "challenges.cloudflare.com" in frame_url or "/cdn-cgi/challenge-platform" in frame_url:
                    return "turnstile"
        except Exception:
            pass
        return None

    # ------------------------------------------------------------------- state
    def _state_path(self) -> str | None:
        if self.storage_state:
            return str(Path(self.storage_state).expanduser())
        if self.ephemeral:
            return None
        host = host_of(self._current_url)
        if not host:
            return None
        target = paths.sessions_dir() / f"{sanitize_filename(host, 80)}.json"
        return str(target) if target.exists() else None

    def _save_session(self, result: SniffResult) -> None:
        host = host_of(result.final_url or result.page_url)
        if not host:
            return
        directory = paths.ensure_dir(paths.sessions_dir())
        target = directory / f"{sanitize_filename(host, 80)}.json"
        try:
            self._context.storage_state(path=str(target))
            paths.chmod_private(target)
            self._log(f"saved session: {target}")
        except Exception as exc:
            self._log(f"cannot save session: {exc}")

    def _cache_path(self, url: str) -> Path:
        return paths.sniff_dir() / f"{sha1_hex(url)}.json"

    def _read_cache(self, url: str) -> SniffResult | None:
        if self.no_cache or self.ephemeral:
            return None
        target = self._cache_path(url)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if time.time() - float(data.get("cached_at", 0)) > CACHE_TTL:
            return None
        payload = data.get("result") or {}
        if not payload.get("variants"):
            return None
        return SniffResult.from_dict(payload)

    def _write_cache(self, url: str, result: SniffResult) -> None:
        directory = paths.ensure_dir(paths.sniff_dir())
        target = directory / f"{sha1_hex(url)}.json"
        payload = {"cached_at": time.time(), "result": result.to_dict()}
        try:
            target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            paths.chmod_private(target)
        except OSError:
            pass
