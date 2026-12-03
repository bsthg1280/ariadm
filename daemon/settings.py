# -*- coding: utf-8 -*-
"""Daemon settings storage and filesystem allowlist validation (FR-13)."""

from __future__ import annotations

import getpass
import json
import os
import string
import sys
import threading
from pathlib import Path
from typing import Any

from cli import paths

CAPABILITIES = ["settings", "system", "open_path", "category_dirs", "play"]
CATEGORY_KEYS = ("video", "audio", "archive", "document", "package", "disc", "other")
VALID_PLAYERS = ("auto", "mpv", "celluloid", "vlc")

_settings_lock = threading.RLock()


def default_download_dir() -> str:
    return os.path.abspath(os.path.expanduser("~/Downloads"))


def default_settings() -> dict[str, Any]:
    return {
        "download_dir": default_download_dir(),
        "category_dirs": None,
        "connections": 16,
        "max_concurrent": 2,
        "notify": True,
        "player": "auto",
        "max_players": 3,
    }


def settings_file() -> Path:
    return paths.config_dir() / "settings.json"


def _current_user() -> str:
    return os.environ.get("USER") or getpass.getuser() or ""


def allowed_roots() -> list[str]:
    """Return realpaths of allowed filesystem roots."""
    roots = [os.path.realpath(os.path.expanduser("~"))]
    if sys.platform == "win32":
        sys_drive = os.environ.get("SystemDrive", "C:").rstrip("\\/").upper()
        for letter in string.ascii_uppercase:
            drive_prefix = f"{letter}:"
            if drive_prefix == sys_drive:
                continue
            drive_root = f"{drive_prefix}\\"
            if os.path.exists(drive_root):
                roots.append(os.path.realpath(drive_root))
    else:
        roots.append(os.path.realpath("/mnt"))
        user = _current_user()
        if user:
            roots.append(os.path.realpath(f"/media/{user}"))
            roots.append(os.path.realpath(f"/run/media/{user}"))
    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for r in roots:
        if r not in seen:
            seen.add(r)
            unique.append(r)
    return unique


def has_dotdot_segment(raw_path: str) -> bool:
    norm = str(raw_path or "").replace("\\", "/")
    return ".." in norm.split("/")


def validate_allowed_path(raw_path: str, *, require_absolute: bool = True) -> tuple[bool, str, str]:
    """Validate path against traversal and allowlist.

    Returns (ok, real_path, error_message).
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False, "", "Đường dẫn không hợp lệ"
    raw = raw_path.strip()
    if "\x00" in raw:
        return False, "", "Đường dẫn chứa ký tự không hợp lệ"
    if has_dotdot_segment(raw):
        return False, "", "Đường dẫn không được chứa '..'"
    expanded = os.path.expanduser(raw)
    if require_absolute and not os.path.isabs(expanded):
        return False, "", "Đường dẫn phải là đường dẫn tuyệt đối"

    real = os.path.realpath(expanded)
    if os.environ.get("ARIADM_ALLOW_ANY_DIR") == "1":
        return True, real, ""

    for root in allowed_roots():
        try:
            if os.path.commonpath([root, real]) == root:
                return True, real, ""
        except ValueError:
            continue
    return False, real, f"Đường dẫn nằm ngoài danh sách cho phép: {real}"


def is_path_allowed(raw_path: str) -> bool:
    ok, _, _ = validate_allowed_path(raw_path, require_absolute=True)
    return ok


class SettingsValidationError(ValueError):
    """Raised when a settings payload fails validation."""


def _validate_dir(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise SettingsValidationError(f"{field_name} phải là đường dẫn chuỗi hợp lệ")
    ok, real, err = validate_allowed_path(raw, require_absolute=True)
    if not ok:
        raise SettingsValidationError(err)
    return real


def _validate_int(raw: Any, field_name: str, lo: int, hi: int) -> int:
    if isinstance(raw, bool):
        raise SettingsValidationError(f"{field_name} phải là số nguyên ({lo}–{hi})")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise SettingsValidationError(f"{field_name} phải là số nguyên ({lo}–{hi})") from exc
    if val < lo or val > hi:
        raise SettingsValidationError(f"{field_name} phải nằm trong khoảng {lo}–{hi}")
    return val


def load_settings() -> dict[str, Any]:
    """Load persisted settings merged with defaults; never fails on missing/corrupt file."""
    with _settings_lock:
        base = default_settings()
        path = settings_file()
        if not path.exists():
            return base
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return base
        if not isinstance(raw, dict):
            return base

        # Validate persisted values defensively against defaults
        if "download_dir" in raw and isinstance(raw["download_dir"], str):
            ok, real, _ = validate_allowed_path(raw["download_dir"], require_absolute=True)
            if ok:
                base["download_dir"] = real
        if "category_dirs" in raw:
            cat = raw["category_dirs"]
            if cat is None:
                base["category_dirs"] = None
            elif isinstance(cat, dict):
                cleaned_cat: dict[str, str] = {}
                for k, v in cat.items():
                    if k in CATEGORY_KEYS and isinstance(v, str) and v.strip():
                        ok, real, _ = validate_allowed_path(v, require_absolute=True)
                        if ok:
                            cleaned_cat[k] = real
                base["category_dirs"] = cleaned_cat or None
        if "connections" in raw:
            try:
                base["connections"] = _validate_int(raw["connections"], "connections", 1, 32)
            except SettingsValidationError:
                pass
        if "max_concurrent" in raw:
            try:
                base["max_concurrent"] = _validate_int(raw["max_concurrent"], "max_concurrent", 1, 8)
            except SettingsValidationError:
                pass
        if isinstance(raw.get("notify"), bool):
            base["notify"] = raw["notify"]
        if raw.get("player") in VALID_PLAYERS:
            base["player"] = raw["player"]
        if "max_players" in raw:
            try:
                base["max_players"] = _validate_int(raw["max_players"], "max_players", 1, 5)
            except SettingsValidationError:
                pass
        return base


def save_settings_atomic(settings: dict[str, Any]) -> None:
    """Persist settings atomically with 0600 permissions."""
    target = settings_file()
    paths.ensure_dir(target.parent, mode=0o700)
    tmp = target.with_suffix(".tmp")
    payload = json.dumps(settings, ensure_ascii=False, indent=2)
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        paths.chmod_private(tmp, 0o600)
        os.replace(tmp, target)
        paths.chmod_private(target, 0o600)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def update_settings(partial: dict[str, Any]) -> dict[str, Any]:
    """Validate partial settings update, create approved directories, and persist atomically."""
    if not isinstance(partial, dict):
        raise SettingsValidationError("Payload cài đặt phải là JSON object")

    with _settings_lock:
        current = load_settings()
        updated = dict(current)
        dirs_to_create: list[str] = []

        if "download_dir" in partial:
            real_dir = _validate_dir(partial["download_dir"], "download_dir")
            updated["download_dir"] = real_dir
            dirs_to_create.append(real_dir)

        if "category_dirs" in partial:
            cat = partial["category_dirs"]
            if cat is None:
                updated["category_dirs"] = None
            elif isinstance(cat, dict):
                cleaned_cat: dict[str, str] = {}
                for k, v in cat.items():
                    if k not in CATEGORY_KEYS:
                        raise SettingsValidationError(f"Danh mục không hợp lệ: {k}")
                    if v is None or (isinstance(v, str) and not v.strip()):
                        continue
                    real_cat = _validate_dir(v, f"category_dirs.{k}")
                    cleaned_cat[k] = real_cat
                    dirs_to_create.append(real_cat)
                updated["category_dirs"] = cleaned_cat if cleaned_cat else None
            else:
                raise SettingsValidationError("category_dirs phải là object hoặc null")

        if "connections" in partial:
            updated["connections"] = _validate_int(partial["connections"], "connections", 1, 32)

        if "max_concurrent" in partial:
            updated["max_concurrent"] = _validate_int(partial["max_concurrent"], "max_concurrent", 1, 8)

        if "notify" in partial:
            if not isinstance(partial["notify"], bool):
                raise SettingsValidationError("notify phải là boolean")
            updated["notify"] = partial["notify"]

        if "player" in partial:
            val = partial["player"]
            if val not in VALID_PLAYERS:
                raise SettingsValidationError("player phải là auto, mpv, celluloid hoặc vlc")
            updated["player"] = val

        if "max_players" in partial:
            updated["max_players"] = _validate_int(partial["max_players"], "max_players", 1, 5)

        for d in dirs_to_create:
            os.makedirs(d, mode=0o755, exist_ok=True)

        save_settings_atomic(updated)
        return updated


def settings_response(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    data = dict(load_settings() if settings is None else settings)
    data["capabilities"] = list(CAPABILITIES)
    return data


def resolve_dest_dir(kind: str, settings: dict[str, Any] | None = None) -> str:
    cfg = load_settings() if settings is None else settings
    cat_dirs = cfg.get("category_dirs")
    if isinstance(cat_dirs, dict) and kind in cat_dirs and cat_dirs[kind]:
        return cat_dirs[kind]
    return cfg.get("download_dir") or default_download_dir()
