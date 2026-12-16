"""Platform helpers to inspect the foreground window and open desktop windows."""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ForegroundWindowInfo:
    """Metadata describing a top-level desktop window."""

    pid: int
    title: str
    process_name: str


def _query_process_name_win32(pid: int) -> str:
    """Return executable basename (e.g. 'ffxiv_dx11.exe') for *pid* on Windows, or ''."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    kernel32 = ctypes.windll.kernel32
    _process_query_limited_info = 0x1000
    handle = kernel32.OpenProcess(_process_query_limited_info, False, int(pid))
    if not handle:
        return ""
    try:
        buf_len = ctypes.c_uint32(512)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return Path(buf.value).name
    except Exception:
        return ""
    finally:
        kernel32.CloseHandle(handle)
    return ""


def get_foreground_window_info() -> ForegroundWindowInfo | None:
    """Return active foreground window details on Windows, or None elsewhere/on failure."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow())
        if not hwnd:
            return None
        title_len = int(user32.GetWindowTextLengthW(hwnd))
        title = ""
        if title_len > 0:
            buf = ctypes.create_unicode_buffer(title_len + 1)
            user32.GetWindowTextW(hwnd, buf, title_len + 1)
            title = buf.value.strip()
        pid_val = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        proc = _query_process_name_win32(pid)
        return ForegroundWindowInfo(pid=pid, title=title, process_name=proc)
    except Exception:
        return None


def list_open_windows() -> list[ForegroundWindowInfo]:
    """Enumerate visible top-level windows (excluding our own PID) on Windows."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    own_pid = os.getpid()
    found: list[ForegroundWindowInfo] = []
    seen: set[tuple[str, str]] = set()

    enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _callback(hwnd: int, _lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            title_len = int(user32.GetWindowTextLengthW(hwnd))
            if title_len <= 0:
                return True
            buf = ctypes.create_unicode_buffer(title_len + 1)
            user32.GetWindowTextW(hwnd, buf, title_len + 1)
            title = buf.value.strip()
            if not title:
                return True
            pid_val = ctypes.c_uint32(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            pid = int(pid_val.value)
            if pid == own_pid:
                return True
            proc = _query_process_name_win32(pid)
            key = (title.casefold(), proc.casefold())
            if key not in seen:
                seen.add(key)
                found.append(ForegroundWindowInfo(pid=pid, title=title, process_name=proc))
        except Exception:
            pass
        return True

    try:
        cb = enum_proc_type(_callback)
        user32.EnumWindows(cb, 0)
    except Exception:
        return []

    found.sort(key=lambda info: info.title.casefold())
    return found
