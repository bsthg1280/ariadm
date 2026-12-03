# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller multi-EXE spec for AriaDM Windows Native distribution."""

import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve()
BUILD_DIR = ROOT / "build"
BUILD_DIR.mkdir(exist_ok=True)

ytdlp_entry = BUILD_DIR / "_ytdlp_entry.py"
ytdlp_entry.write_text(
    "# -*- coding: utf-8 -*-\nimport sys\nimport yt_dlp\nsys.exit(yt_dlp.main())\n",
    encoding="utf-8",
)

include_pw = os.environ.get("ARIADM_INCLUDE_PLAYWRIGHT", "").strip() == "1"

base_excludes = [
    "tkinter",
    "_tkinter",
    "pytest",
    "setuptools",
    "wheel",
    "build",
    "pip",
    "imageio_ffmpeg",
    "PyInstaller",
]
if not include_pw:
    base_excludes.extend(["playwright", "greenlet"])

shared_hidden = [
    "cli",
    "cli.ariadm",
    "cli.ariadm_gui_stub",
    "cli.browser_sniffer",
    "cli.compat",
    "cli.daemon_ctl",
    "cli.engine_router",
    "cli.hls",
    "cli.paths",
    "cli.report",
    "cli.sniffer_engine",
    "cli.task_store",
    "cli.util",
    "daemon",
    "daemon.native_host",
    "daemon.play",
    "daemon.server",
    "daemon.settings",
    "daemon.subtitles",
]

pw_datas = []
pw_bins = []
if include_pw:
    pw_datas, pw_bins, pw_hidden = collect_all("playwright")
    shared_hidden.extend(pw_hidden)

ytdlp_hidden = collect_submodules("yt_dlp")

a_cli = Analysis(
    [str(ROOT / "cli" / "ariadm.py")],
    pathex=[str(ROOT)],
    binaries=pw_bins,
    datas=pw_datas,
    hiddenimports=shared_hidden,
    excludes=base_excludes,
    noarchive=False,
)

a_daemon = Analysis(
    [str(ROOT / "daemon" / "server.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=shared_hidden,
    excludes=base_excludes,
    noarchive=False,
)

a_host = Analysis(
    [str(ROOT / "daemon" / "native_host.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=shared_hidden,
    excludes=base_excludes,
    noarchive=False,
)

a_ytdlp = Analysis(
    [str(ytdlp_entry)],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=ytdlp_hidden,
    excludes=base_excludes,
    noarchive=False,
)

pyz_cli = PYZ(a_cli.pure)
pyz_daemon = PYZ(a_daemon.pure)
pyz_host = PYZ(a_host.pure)
pyz_ytdlp = PYZ(a_ytdlp.pure)

exe_cli = EXE(
    pyz_cli,
    a_cli.scripts,
    [],
    exclude_binaries=True,
    name="ariadm",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

exe_daemon = EXE(
    pyz_daemon,
    a_daemon.scripts,
    [],
    exclude_binaries=True,
    name="ariadm-daemon",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

exe_daemon_bg = EXE(
    pyz_daemon,
    a_daemon.scripts,
    [],
    exclude_binaries=True,
    name="ariadm-daemon-bg",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

exe_host = EXE(
    pyz_host,
    a_host.scripts,
    [],
    exclude_binaries=True,
    name="ariadm-native-host",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

exe_ytdlp = EXE(
    pyz_ytdlp,
    a_ytdlp.scripts,
    [],
    exclude_binaries=True,
    name="yt-dlp",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe_cli,
    a_cli.binaries,
    a_cli.datas,
    exe_daemon,
    exe_daemon_bg,
    a_daemon.binaries,
    a_daemon.datas,
    exe_host,
    a_host.binaries,
    a_host.datas,
    exe_ytdlp,
    a_ytdlp.binaries,
    a_ytdlp.datas,
    strip=False,
    upx=False,
    name="AriaDM",
)
