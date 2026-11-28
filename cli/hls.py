# -*- coding: utf-8 -*-
"""HLS/DASH playlist parsing and quality selection.

No network guessing: variants come from the real master playlist, so we never
invent a "1080p" that the site does not serve.
"""

from __future__ import annotations

import re
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import urljoin

from cli.util import format_bytes

_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_RES_RE = re.compile(r"(\d+)x(\d+)", re.I)
_BANDWIDTH_RE = re.compile(r"BANDWIDTH=(\d+)", re.I)


@dataclass
class Variant:
    url: str
    height: int | None = None
    width: int | None = None
    bandwidth: int | None = None
    codecs: str | None = None
    kind: str = "hls"  # "hls" | "dash" | "file" | "torrent"
    name: str | None = None
    # Extra fields used by the yt-dlp resolver.
    format_id: str | None = None
    ext: str | None = None
    filesize: int | None = None
    duration: float | None = None

    @property
    def label(self) -> str:
        if self.height:
            return f"{self.height}p"
        if self.name:
            return self.name
        return self.kind.upper()

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "url": self.url,
            "height": self.height,
            "width": self.width,
            "bandwidth": self.bandwidth,
            "codecs": self.codecs,
            "kind": self.kind,
        }
        if self.name:
            data["name"] = self.name
        if self.format_id:
            data["format_id"] = self.format_id
        if self.ext:
            data["ext"] = self.ext
        if self.filesize:
            data["filesize"] = self.filesize
        if self.duration:
            data["duration"] = self.duration
        return data

    def public_dict(self) -> dict[str, Any]:
        """Compact shape used in the `resolved` NDJSON event."""
        data = {"height": self.height, "kind": self.kind}
        if self.bandwidth:
            data["bandwidth"] = self.bandwidth
        if self.codecs:
            data["codecs"] = self.codecs
        return data


@dataclass
class SubtitleTrack:
    url: str
    lang: str | None = None
    name: str | None = None
    default: bool = False
    autoselect: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "lang": self.lang,
            "name": self.name,
            "default": self.default,
            "autoselect": self.autoselect,
        }


@dataclass
class PlaylistInfo:
    kind: str  # "master" | "media" | "unknown"
    variants: list[Variant] = field(default_factory=list)
    subtitles: list[SubtitleTrack] = field(default_factory=list)
    duration: float | None = None
    segments: int | None = None
    live: bool = False
    text: str = ""


def _parse_attrs(raw: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for key, value in _ATTR_RE.findall(raw or ""):
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1]
        attrs[key.upper()] = value
    return attrs


def is_master_playlist(text: str) -> bool:
    return "#EXT-X-STREAM-INF" in (text or "")


def is_media_playlist(text: str) -> bool:
    return "#EXTINF" in (text or "") or "#EXT-X-TARGETDURATION" in (text or "")


def parse_master(text: str, base_url: str) -> list[Variant]:
    """Parse a master playlist into variants. Relative URIs are resolved."""
    variants: list[Variant] = []
    pending: dict[str, str] | None = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-STREAM-INF:"):
            pending = _parse_attrs(line.split(":", 1)[1])
            continue
        if line.startswith("#"):
            continue
        if pending is None:
            continue
        url = urljoin(base_url, line)
        width = height = None
        match = _RES_RE.search(pending.get("RESOLUTION", ""))
        if match:
            width, height = int(match.group(1)), int(match.group(2))
        bandwidth = None
        try:
            bandwidth = int(pending.get("BANDWIDTH", ""))
        except ValueError:
            pass
        variants.append(
            Variant(
                url=url,
                width=width,
                height=height,
                bandwidth=bandwidth,
                codecs=pending.get("CODECS") or None,
                kind="hls",
                name=pending.get("NAME") or None,
            )
        )
        pending = None
    return variants


def parse_master_subtitles(text: str, base_url: str) -> list[SubtitleTrack]:
    """Extract #EXT-X-MEDIA TYPE=SUBTITLES entries with URIs from an HLS master playlist."""
    tracks: list[SubtitleTrack] = []
    seen: set[str] = set()
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("#EXT-X-MEDIA:"):
            continue
        attrs = _parse_attrs(line.split(":", 1)[1])
        if attrs.get("TYPE", "").upper() != "SUBTITLES":
            continue
        uri = (attrs.get("URI") or "").strip()
        if not uri:
            continue
        full_url = urljoin(base_url, uri)
        if full_url in seen:
            continue
        seen.add(full_url)
        tracks.append(
            SubtitleTrack(
                url=full_url,
                lang=(attrs.get("LANGUAGE") or "").strip() or None,
                name=(attrs.get("NAME") or "").strip() or None,
                default=attrs.get("DEFAULT", "").upper() == "YES",
                autoselect=attrs.get("AUTOSELECT", "").upper() == "YES",
            )
        )
    return tracks


def parse_media_playlist(text: str) -> tuple[float | None, int, bool]:
    """Return (duration seconds, segment count, is_live)."""
    text = text or ""
    duration = 0.0
    count = 0
    for value in re.findall(r"#EXTINF:\s*([\d.]+)", text):
        try:
            duration += float(value)
        except ValueError:
            continue
        count += 1
    live = "#EXT-X-ENDLIST" not in text
    return (duration if count else None), count, live


def fetch_text(url: str, headers: dict[str, str] | None = None, timeout: float = 10.0) -> str:
    request_headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    if headers:
        request_headers.update({k: v for k, v in headers.items() if v})
    req = urllib.request.Request(url, headers=request_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")


def probe_playlist(url: str, headers: dict[str, str] | None = None,
                   timeout: float = 10.0) -> PlaylistInfo:
    """Fetch a playlist URL and classify it as master/media."""
    text = fetch_text(url, headers=headers, timeout=timeout)
    if is_master_playlist(text):
        return PlaylistInfo(
            kind="master",
            variants=parse_master(text, url),
            subtitles=parse_master_subtitles(text, url),
            text=text,
        )
    if is_media_playlist(text):
        duration, segments, live = parse_media_playlist(text)
        return PlaylistInfo(kind="media", duration=duration, segments=segments, live=live, text=text)
    return PlaylistInfo(kind="unknown", text=text)


def parse_quality(quality: str | None) -> tuple[str, int | None]:
    """Return ("best", None) or ("max", height) / ("exact", height)."""
    if not quality:
        return "best", None
    q = str(quality).strip().lower().replace(" ", "")
    if q in ("best", "max", "highest", "auto"):
        return "best", None
    at_most = q.startswith("≤") or q.startswith("<=") or q.startswith("<")
    q = q.lstrip("≤<>=")
    if q.endswith("p"):
        q = q[:-1]
    try:
        height = int(q)
    except ValueError:
        return "best", None
    return ("max" if at_most else "exact"), height


def select_variant(variants: Iterable[Variant], quality: str | None = "best") -> Variant | None:
    items = list(variants or [])
    if not items:
        return None
    mode, target = parse_quality(quality)
    if mode == "best" or target is None:
        return max(items, key=lambda v: (v.height or 0, v.bandwidth or 0))

    with_height = [v for v in items if v.height]
    if not with_height:
        return items[0]

    if mode == "max":
        eligible = [v for v in with_height if v.height <= target]
        if eligible:
            return max(eligible, key=lambda v: (v.height, v.bandwidth or 0))
        return min(with_height, key=lambda v: v.height)

    exact = [v for v in with_height if v.height == target]
    if exact:
        return max(exact, key=lambda v: v.bandwidth or 0)
    lower = [v for v in with_height if v.height < target]
    if lower:
        return max(lower, key=lambda v: (v.height, v.bandwidth or 0))
    return min(with_height, key=lambda v: v.height)


def estimate_size(duration: float | None, bandwidth: int | None) -> int | None:
    if not duration or not bandwidth:
        return None
    return int(float(duration) * float(bandwidth) / 8.0)


def variant_size_label(variant: Variant) -> str:
    size = estimate_size(variant.duration, variant.bandwidth)
    return format_bytes(size) if size else "--"
