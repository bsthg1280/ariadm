# -*- coding: utf-8 -*-
"""On-disk locations for cache, sessions and job manifests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_IS_WINDOWS = sys.platform == "win32"


def _win_app_dir(env_name: str, fallback_rel: str) -> Path:
    value = os.environ.get(env_name)
    if value:
        return Path(value).expanduser()
    return Path.home() / fallback_rel


def _xdg(env_name: str, fallback: str) -> Path:
    value = os.environ.get(env_name)
    if value:
        return Path(value).expanduser()
    return Path.home() / fallback


def cache_dir() -> Path:
    override = os.environ.get("ARIADM_CACHE_DIR")
    if override:
        return Path(override).expanduser()
    if _IS_WINDOWS:
        return _win_app_dir("LOCALAPPDATA", "AppData/Local") / "ariadm" / "cache"
    return _xdg("XDG_CACHE_HOME", ".cache") / "ariadm"


def data_dir() -> Path:
    override = os.environ.get("ARIADM_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if _IS_WINDOWS:
        return _win_app_dir("LOCALAPPDATA", "AppData/Local") / "ariadm" / "data"
    return _xdg("XDG_DATA_HOME", ".local/share") / "ariadm"


def config_dir() -> Path:
    override = os.environ.get("ARIADM_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    if _IS_WINDOWS:
        return _win_app_dir("APPDATA", "AppData/Roaming") / "ariadm"
    return _xdg("XDG_CONFIG_HOME", ".config") / "ariadm"


def play_log_dir() -> Path:
    return cache_dir() / "play"


def jobs_dir() -> Path:
    return cache_dir() / "jobs"


def sniff_dir() -> Path:
    return cache_dir() / "sniff"


def sessions_dir() -> Path:
    return cache_dir() / "sessions"


def default_profile_dir() -> Path:
    return cache_dir() / "browser-profile"


def ensure_dir(path, mode: int = 0o700) -> Path:
    p = Path(path).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, mode)
    except OSError:
        pass
    return p


def chmod_private(path, mode: int = 0o600) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass
