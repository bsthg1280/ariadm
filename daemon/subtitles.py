# -*- coding: utf-8 -*-
"""Subtitle downloading and conversion to clean UTF-8 .srt for desktop players."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from cli import compat, paths
from cli.engine_router import clean_header_value, find_ffmpeg, sanitize_user_agent
from cli.util import sanitize_filename

_DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_VTT_TIME_RE = re.compile(
    r"^\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})(?:\s+.*)?$"
)
_SRT_FIRST_CUE_RE = re.compile(
    r"^\s*\d+\s*\r?\n\s*\d{2}:\d{2}:\d{2},\d{3}\s*-->\s*\d{2}:\d{2}:\d{2},\d{3}",
    re.M,
)
_VTT_TAG_RE = re.compile(r"</?(?:c(?:\.[^>\s]*)?|v(?:\s+[^>]*)?|lang(?:\s+[^>]*)?|ruby|rt)>|<\d{2}:\d{2}(?::\d{2})?\.\d{3}>")


class SubtitleError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def subtitles_cache_dir() -> Path:
    return paths.cache_dir() / "subtitles"


def _validate_subtitle_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean or clean.startswith("-"):
        raise SubtitleError(400, "INVALID_SUBTITLE_URL", "URL phụ đề không hợp lệ")
    try:
        parsed = urlparse(clean)
    except ValueError as exc:
        raise SubtitleError(400, "INVALID_SUBTITLE_URL", "URL phụ đề không hợp lệ") from exc
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise SubtitleError(400, "INVALID_SUBTITLE_URL", "Chỉ hỗ trợ URL phụ đề http:// hoặc https://")
    return clean


def _norm_ts(ts: str) -> str:
    clean = ts.strip().replace(".", ",")
    if clean.count(":") == 1:
        clean = "00:" + clean
    hh, mm, rest = clean.split(":", 2)
    return f"{int(hh):02d}:{int(mm):02d}:{rest}"


def _clean_cue_text(lines: list[str]) -> str:
    cleaned: list[str] = []
    for ln in lines:
        txt = _VTT_TAG_RE.sub("", ln).strip()
        if txt:
            cleaned.append(txt)
    return "\n".join(cleaned).strip()


def vtt_to_srt(vtt_text: str) -> str:
    """Convert WebVTT text into standard numbered UTF-8 SRT cues."""
    raw = (vtt_text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", raw)
    cues: list[tuple[str, str, str]] = []

    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip() != ""]
        if not lines:
            continue
        head = lines[0].strip()
        if head.startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        ts_idx = None
        for idx, ln in enumerate(lines[:2]):
            if "-->" in ln and _VTT_TIME_RE.match(ln):
                ts_idx = idx
                break
        if ts_idx is None:
            continue
        m = _VTT_TIME_RE.match(lines[ts_idx])
        if not m:
            continue
        start_ts = _norm_ts(m.group(1))
        end_ts = _norm_ts(m.group(2))
        body = _clean_cue_text(lines[ts_idx + 1 :])
        if not body:
            continue
        if cues and cues[-1] == (start_ts, end_ts, body):
            continue
        cues.append((start_ts, end_ts, body))

    out_blocks = [f"{i}\n{st} --> {en}\n{txt}" for i, (st, en, txt) in enumerate(cues, 1)]
    return ("\n\n".join(out_blocks) + "\n") if out_blocks else ""


def _xml_timedtext_to_srt(xml_text: str) -> str:
    """Best-effort converter for YouTube timedtext / TTML XML subtitles."""
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff"))
    except ET.ParseError:
        return ""

    def fmt_ms(sec: float) -> str:
        ms_total = max(0, int(round(sec * 1000)))
        hh, rem = divmod(ms_total, 3600000)
        mm, rem = divmod(rem, 60000)
        ss, ms = divmod(rem, 1000)
        return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"

    def parse_clock(val: str) -> float | None:
        s = (val or "").strip()
        if not s:
            return None
        if s.endswith("s") and ":" not in s:
            try:
                return float(s[:-1])
            except ValueError:
                return None
        parts = s.split(":")
        try:
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2].replace(",", "."))
            if len(parts) == 2:
                return int(parts[0]) * 60 + float(parts[1].replace(",", "."))
            return float(s)
        except ValueError:
            return None

    cues: list[tuple[str, str, str]] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        txt = "".join(elem.itertext()).strip()
        if not txt:
            continue
        if tag == "text" and "start" in elem.attrib:
            start = parse_clock(elem.attrib.get("start", ""))
            dur = parse_clock(elem.attrib.get("dur", "2")) or 2.0
            if start is not None:
                cues.append((fmt_ms(start), fmt_ms(start + dur), txt))
        elif tag == "p" and "begin" in elem.attrib:
            start = parse_clock(elem.attrib.get("begin", ""))
            end = parse_clock(elem.attrib.get("end", ""))
            dur = parse_clock(elem.attrib.get("dur", ""))
            if start is not None:
                if end is None:
                    end = start + (dur if dur is not None else 2.0)
                cues.append((fmt_ms(start), fmt_ms(end), txt))

    out_blocks = [f"{i}\n{st} --> {en}\n{txt}" for i, (st, en, txt) in enumerate(cues, 1)]
    return ("\n\n".join(out_blocks) + "\n") if out_blocks else ""


def _http_fetch(url: str, *, referer: str = "", ua: str = "", cookies: str = "", timeout: float = 12.0) -> tuple[bytes, str]:
    headers = {
        "User-Agent": sanitize_user_agent(ua) or _DEFAULT_UA,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    clean_ref = clean_header_value(referer)
    clean_ck = clean_header_value(cookies)
    if clean_ref:
        headers["Referer"] = clean_ref
    if clean_ck:
        headers["Cookie"] = clean_ck

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(20 * 1024 * 1024)  # 20 MB cap for subtitle payloads
            ct = (resp.headers.get("Content-Type") or "").lower()
            return raw, ct
    except urllib.error.HTTPError as exc:
        raise SubtitleError(502, "SUBTITLE_FETCH_FAILED", f"Tải phụ đề thất bại (HTTP {exc.code})") from exc
    except Exception as exc:
        raise SubtitleError(502, "SUBTITLE_FETCH_FAILED", f"Không thể tải phụ đề: {exc}") from exc


def _ffmpeg_to_srt(raw: bytes, ext_hint: str) -> str:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return ""
    tmp_dir = tempfile.mkdtemp(prefix="ariadm-sub-")
    try:
        in_path = os.path.join(tmp_dir, f"input{ext_hint or '.sub'}")
        out_path = os.path.join(tmp_dir, "output.srt")
        with open(in_path, "wb") as f:
            f.write(raw)
        res = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", in_path, "-c:s", "srt", out_path],
            capture_output=True,
            timeout=15.0,
            **compat.popen_detached_kwargs(True),
        )
        if res.returncode == 0 and os.path.isfile(out_path):
            return Path(out_path).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return ""


def fetch_srt_text(
    url: str,
    *,
    referer: str = "",
    ua: str = "",
    cookies: str = "",
    timeout: float = 12.0,
) -> str:
    """Download a subtitle URL (SRT/VTT/ASS/TTML/HLS-VTT playlist) and return clean SRT text."""
    clean_url = _validate_subtitle_url(url)
    raw, ct = _http_fetch(clean_url, referer=referer, ua=ua, cookies=cookies, timeout=timeout)
    text = raw.decode("utf-8", errors="replace").lstrip("\ufeff")

    # HLS subtitle playlist (.m3u8 pointing to .vtt segments)
    if text.lstrip().startswith("#EXTM3U") and ("#EXTINF" in text or "#EXT-X-" in text):
        seg_urls = [
            urljoin(clean_url, ln.strip())
            for ln in text.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        if not seg_urls:
            raise SubtitleError(422, "SUBTITLE_EMPTY", "Playlist phụ đề không có phân đoạn")
        parts: list[str] = []
        for seg_u in seg_urls[:1000]:
            seg_raw, _ = _http_fetch(seg_u, referer=referer, ua=ua, cookies=cookies, timeout=timeout)
            parts.append(seg_raw.decode("utf-8", errors="replace").lstrip("\ufeff"))
        converted = vtt_to_srt("\n\n".join(parts))
        if not converted.strip():
            raise SubtitleError(422, "SUBTITLE_EMPTY", "Không trích xuất được phụ đề từ playlist")
        return converted

    # Already valid SRT
    if _SRT_FIRST_CUE_RE.search(text):
        return text.replace("\r\n", "\n").rstrip() + "\n"

    # WebVTT or VTT-style cues
    path_ext = os.path.splitext(urlparse(clean_url).path.lower())[1]
    if text.lstrip().startswith("WEBVTT") or path_ext == ".vtt" or "vtt" in ct or "-->" in text:
        converted = vtt_to_srt(text)
        if converted.strip():
            return converted

    # XML timedtext / TTML
    if text.lstrip().startswith("<"):
        xml_srt = _xml_timedtext_to_srt(text)
        if xml_srt.strip():
            return xml_srt

    # Fallback through ffmpeg for .ass / .ssa / .ttml / binary subs
    ff_srt = _ffmpeg_to_srt(raw, path_ext or ".txt")
    if ff_srt.strip():
        return ff_srt.replace("\r\n", "\n").rstrip() + "\n"

    raise SubtitleError(422, "SUBTITLE_UNSUPPORTED", "Không chuyển đổi được nội dung phụ đề sang .srt")


def _atomic_write_text(target: Path, content: str, *, mode: int = 0o600) -> Path:
    paths.ensure_dir(target.parent, mode=0o700)
    tmp = target.with_suffix(target.suffix + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    os.replace(tmp, target)
    paths.chmod_private(target, mode)
    return target


def prepare_play_subtitle(
    url: str,
    *,
    referer: str = "",
    ua: str = "",
    cookies: str = "",
) -> str:
    """Pre-download and convert subtitle URL to a local .srt file in AriaDM cache."""
    clean_url = _validate_subtitle_url(url)
    srt_text = fetch_srt_text(clean_url, referer=referer, ua=ua, cookies=cookies)
    digest = hashlib.sha256(clean_url.encode("utf-8")).hexdigest()[:16]
    target = subtitles_cache_dir() / f"sub-{digest}.srt"
    _atomic_write_text(target, srt_text, mode=0o600)
    return str(target)


def download_subtitle_to_dir(
    url: str,
    *,
    dest_dir: str,
    filename: str = "",
    title: str = "",
    lang: str = "",
    referer: str = "",
    ua: str = "",
    cookies: str = "",
) -> dict[str, Any]:
    """Download subtitle URL and save as clean .srt in the target directory."""
    srt_text = fetch_srt_text(url, referer=referer, ua=ua, cookies=cookies)
    os.makedirs(dest_dir, exist_ok=True)
    base_name = sanitize_filename(filename or title or "subtitle") or "subtitle"
    base_stem, _ = os.path.splitext(base_name)
    clean_lang = re.sub(r"[^a-zA-Z0-9_-]", "", lang or "").strip()
    if clean_lang and not base_stem.lower().endswith(f".{clean_lang.lower()}"):
        final_name = f"{base_stem}.{clean_lang}.srt"
    else:
        final_name = f"{base_stem}.srt"
    target = Path(dest_dir) / final_name
    _atomic_write_text(target, srt_text, mode=0o644)
    return {
        "status": "ok",
        "file_path": str(target),
        "format": "srt",
        "bytes": target.stat().st_size,
    }
