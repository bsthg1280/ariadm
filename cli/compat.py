# -*- coding: utf-8 -*-
"""Cross-platform helpers (Windows Native & POSIX) shared by CLI and Daemon."""

from __future__ import annotations

import ctypes
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

IS_WINDOWS = sys.platform == "win32"

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None


def configure_stdio_utf8() -> None:
    """Ensure stdout/stderr use UTF-8 on Windows so Vietnamese text and emoji never fail."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


@contextmanager
def file_lock(lock_path: Path | str):
    """Cross-process exclusive advisory lock on `lock_path`."""
    path = Path(lock_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a+b")
    except OSError:
        yield
        return

    try:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                try:
                    fcntl.flock(handle, fcntl.LOCK_UN)
                except OSError:
                    pass
            return

        if msvcrt is not None and IS_WINDOWS:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            locked = False
            deadline = time.monotonic() + 10.0
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.02)
            try:
                yield
            finally:
                if locked:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
            return

        yield
    finally:
        try:
            handle.close()
        except OSError:
            pass


def windows_extra_bin_dirs() -> list[Path]:
    """Return common binary locations on Windows outside minimal service PATHs."""
    if not IS_WINDOWS:
        return []
    dirs: list[Path] = []
    exe_dir = Path(sys.executable).resolve().parent
    dirs.extend([exe_dir, exe_dir / "bin", exe_dir / "Scripts"])
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mp = Path(meipass)
        dirs.extend([mp, mp / "bin"])

    local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    roaming_app = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    prog_data = Path(os.environ.get("ProgramData") or r"C:\ProgramData")
    prog_files = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
    prog_files_x86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")

    dirs.extend([
        local_app / "Microsoft" / "WinGet" / "Links",
        local_app / "Programs",
        local_app / "Programs" / "ffmpeg" / "bin",
        roaming_app / "Python" / "Scripts",
        prog_data / "chocolatey" / "bin",
        Path.home() / "scoop" / "shims",
        prog_files / "aria2",
        prog_files / "ffmpeg" / "bin",
        prog_files / "yt-dlp",
        prog_files / "mpv",
        prog_files / "mpv.net",
        prog_files / "VideoLAN" / "VLC",
        prog_files_x86 / "VideoLAN" / "VLC",
    ])

    # Winget portable packages may live inside WinGet\Packages\<PkgId>\... before PATH refresh.
    winget_pkgs = local_app / "Microsoft" / "WinGet" / "Packages"
    if winget_pkgs.is_dir():
        try:
            for pkg_dir in winget_pkgs.iterdir():
                if not pkg_dir.is_dir():
                    continue
                dirs.append(pkg_dir)
                dirs.append(pkg_dir / "bin")
                for sub in pkg_dir.iterdir():
                    if sub.is_dir():
                        dirs.append(sub)
                        dirs.append(sub / "bin")
        except OSError:
            pass
    return dirs


def find_executable(
    names: Iterable[str],
    *,
    extra_dirs: Iterable[Path] = (),
    extra_paths: Iterable[Path] = (),
) -> str | None:
    """Locate an executable via PATH first, then OS-specific fallback locations."""
    name_list = list(names)
    for name in name_list:
        found = shutil.which(name)
        if found:
            return found

    if IS_WINDOWS:
        for p in extra_paths:
            if p.is_file():
                return str(p)
        search_dirs = list(extra_dirs) + windows_extra_bin_dirs()
        exts = ("", ".exe", ".cmd", ".bat", ".com")
        for directory in search_dirs:
            if not directory.is_dir():
                continue
            for name in name_list:
                base = directory / name
                for ext in exts:
                    cand = base if (not ext or base.suffix.lower() == ext) else directory / f"{name}{ext}"
                    if cand.is_file():
                        return str(cand)
    else:
        for p in extra_paths:
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)
        for directory in extra_dirs:
            if not directory.is_dir():
                continue
            for name in name_list:
                cand = directory / name
                if cand.is_file() and os.access(cand, os.X_OK):
                    return str(cand)
    return None


def popen_detached_kwargs(new_session: bool = True, *, close_fds: bool = False) -> dict[str, Any]:
    """Return platform-safe subprocess.Popen kwargs for detached child processes."""
    if IS_WINDOWS:
        kwargs: dict[str, Any] = {}
        if new_session:
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if flags:
                kwargs["creationflags"] = flags
        return kwargs

    kwargs = {"start_new_session": new_session}
    if close_fds:
        kwargs["close_fds"] = True
    return kwargs


def win_pe_version(binary_path: str) -> str | None:
    """Read ProductVersion / FileVersion from a Windows PE executable without spawning it."""
    if not IS_WINDOWS:
        return None
    try:
        version_dll = ctypes.windll.version
        size = version_dll.GetFileVersionInfoSizeW(str(binary_path), None)
        if size <= 0:
            return None
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(str(binary_path), 0, size, buf):
            return None

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", ctypes.c_uint32),
                ("dwStrucVersion", ctypes.c_uint32),
                ("dwFileVersionMS", ctypes.c_uint32),
                ("dwFileVersionLS", ctypes.c_uint32),
                ("dwProductVersionMS", ctypes.c_uint32),
                ("dwProductVersionLS", ctypes.c_uint32),
                ("dwFileFlagsMask", ctypes.c_uint32),
                ("dwFileFlags", ctypes.c_uint32),
                ("dwFileOS", ctypes.c_uint32),
                ("dwFileType", ctypes.c_uint32),
                ("dwFileSubtype", ctypes.c_uint32),
                ("dwFileDateMS", ctypes.c_uint32),
                ("dwFileDateLS", ctypes.c_uint32),
            ]

        ptr = ctypes.c_void_p()
        length = ctypes.c_uint()
        if not version_dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return None
        info = ctypes.cast(ptr, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        ms, ls = info.dwProductVersionMS, info.dwProductVersionLS
        ver = f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}"
        return None if ver == "0.0.0" else ver
    except Exception:
        return None


def is_pid_alive(pid: int) -> bool:
    """Return True if `pid` is currently running."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if IS_WINDOWS:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _win32_peb_cmdline(pid: int) -> str:
    """Read CommandLine from another 64-bit Windows process PEB in <1 ms via ntdll."""
    if not IS_WINDOWS or sys.maxsize <= 2**32:
        return ""
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_READ = 0x0010
    kernel32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, int(pid))
    if not handle:
        return ""
    try:
        class PROCESS_BASIC_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("Reserved1", ctypes.c_void_p),
                ("PebBaseAddress", ctypes.c_void_p),
                ("Reserved2", ctypes.c_void_p * 2),
                ("UniqueProcessId", ctypes.c_void_p),
                ("Reserved3", ctypes.c_void_p),
            ]

        class UNICODE_STRING(ctypes.Structure):
            _fields_ = [
                ("Length", ctypes.c_ushort),
                ("MaximumLength", ctypes.c_ushort),
                ("Buffer", ctypes.c_void_p),
            ]

        pbi = PROCESS_BASIC_INFORMATION()
        ret_len = ctypes.c_ulong()
        status = ntdll.NtQueryInformationProcess(
            handle, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret_len)
        )
        if status != 0 or not pbi.PebBaseAddress:
            return ""
        params_ptr = ctypes.c_void_p()
        read_sz = ctypes.c_size_t()
        if not kernel32.ReadProcessMemory(
            handle,
            ctypes.c_void_p(pbi.PebBaseAddress + 0x20),
            ctypes.byref(params_ptr),
            ctypes.sizeof(params_ptr),
            ctypes.byref(read_sz),
        ) or not params_ptr.value:
            return ""
        cmd_us = UNICODE_STRING()
        if not kernel32.ReadProcessMemory(
            handle,
            ctypes.c_void_p(params_ptr.value + 0x70),
            ctypes.byref(cmd_us),
            ctypes.sizeof(cmd_us),
            ctypes.byref(read_sz),
        ):
            return ""
        if not cmd_us.Length or not cmd_us.Buffer:
            return ""
        buf = ctypes.create_unicode_buffer(cmd_us.Length // 2 + 1)
        if not kernel32.ReadProcessMemory(
            handle,
            ctypes.c_void_p(cmd_us.Buffer),
            buf,
            cmd_us.Length,
            ctypes.byref(read_sz),
        ):
            return ""
        return buf.value
    except Exception:
        return ""
    finally:
        kernel32.CloseHandle(handle)


def get_process_cmdline(pid: int) -> list[str]:
    """Return argv tokens for `pid`, or [] if unavailable."""
    if not isinstance(pid, int) or pid <= 0:
        return []
    if IS_WINDOWS:
        peb_line = _win32_peb_cmdline(pid)
        if peb_line:
            try:
                return shlex.split(peb_line, posix=False)
            except ValueError:
                return peb_line.split()
        try:
            res = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine",
                ],
                capture_output=True,
                text=True,
                timeout=6.0,
                **popen_detached_kwargs(True),
            )
            line = (res.stdout or "").strip()
            if not line:
                return []
            return shlex.split(line, posix=False)
        except Exception:
            return []

    cmdline_path = Path(f"/proc/{pid}/cmdline")
    try:
        raw = cmdline_path.read_bytes()
        return [part.decode("utf-8", errors="ignore") for part in raw.split(b"\x00") if part]
    except OSError:
        pass

    # macOS / BSD fallback
    try:
        res = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=2.0)
        line = (res.stdout or "").strip()
        return shlex.split(line) if line else []
    except Exception:
        return []


def terminate_process_tree(
    pid: int,
    pgid: int | None = None,
    *,
    proc: Any = None,
    wait_seconds: float = 2.0,
) -> None:
    """Terminate a process (and its children) gracefully, then force-kill if needed."""
    if IS_WINDOWS:
        if proc is not None and hasattr(proc, "poll"):
            if proc.poll() is not None:
                return
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=wait_seconds)
                return
            except Exception:
                pass
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=3.0,
                    **popen_detached_kwargs(True),
                )
            except Exception:
                pass
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
            return

        if not isinstance(pid, int) or pid <= 1 or pid == os.getpid() or not is_pid_alive(pid):
            return
        try:
            subprocess.run(
                ["taskkill", "/T", "/PID", str(pid)],
                capture_output=True,
                timeout=3.0,
                **popen_detached_kwargs(True),
            )
        except Exception:
            pass
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if not is_pid_alive(pid):
                return
            time.sleep(0.05)
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                timeout=3.0,
                **popen_detached_kwargs(True),
            )
        except Exception:
            pass
        return

    # POSIX path
    if proc is not None and hasattr(proc, "poll"):
        if proc.poll() is not None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=wait_seconds)
            return
        except Exception:
            pass
        sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
        try:
            os.killpg(os.getpgid(proc.pid), sigkill)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass
        return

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

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except OSError:
            break
        time.sleep(0.05)

    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    try:
        if target_pgid:
            os.killpg(target_pgid, sigkill)
        else:
            os.kill(pid, sigkill)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def send_desktop_notification(title: str, message: str) -> None:
    """Best-effort non-blocking desktop notification."""
    if IS_WINDOWS:
        safe_title = str(title or "AriaDM").replace("'", "''")
        safe_msg = str(message or "").replace("'", "''")
        ps_script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
            "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
            "$xml.LoadXml(\"<toast><visual><binding template='ToastText02'><text id='1'>\" + "
            f"[System.Security.SecurityElement]::Escape('{safe_title}') + \"</text><text id='2'>\" + "
            f"[System.Security.SecurityElement]::Escape('{safe_msg}') + \"</text></binding></visual></toast>\"); "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('AriaDM').Show($toast)"
        )
        try:
            subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_detached_kwargs(True),
            )
        except Exception:
            pass
        return

    if shutil.which("notify-send"):
        try:
            subprocess.Popen(["notify-send", "-i", "dialog-information", title, message])
        except Exception:
            pass
