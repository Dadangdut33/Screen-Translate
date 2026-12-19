"""Built-in process performance monitor and idle worker auto-unload manager."""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QObject, QProcess, QRunnable, QThreadPool, QTimer, pyqtSignal

from screen_translate.config.settings import DEFAULT_IDLE_TIMEOUT_MINUTES

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

_CATEGORY_COLORS: dict[str, str] = {
    "main": "#2563EB",
    "ocr": "#7C3AED",
    "translation": "#0D9488",
    "tts": "#D97706",
}


def format_duration(seconds: float) -> str:
    """Format an elapsed duration in seconds into a compact human-readable string."""
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem:02d}s" if rem else f"{mins}m"
    hours, rem_m = divmod(mins, 60)
    return f"{hours}h {rem_m:02d}m"


@dataclass(frozen=True)
class ProcessSample:
    """Point-in-time memory and CPU sample for a single OS process."""

    pid: int
    rss_bytes: int
    cpu_time_seconds: float


@dataclass(frozen=True)
class WorkerSnapshot:
    """Snapshot of one resident managed worker (or the main application process)."""

    key: str
    category: str  # "main" | "ocr" | "translation" | "tts"
    name: str
    detail: str
    pid: int | None
    running: bool
    busy: bool
    rss_bytes: int
    cpu_percent: float
    idle_seconds: float
    uptime_seconds: float
    can_stop: bool
    color: str


@dataclass(frozen=True)
class TelemetryPoint:
    """Single point in the rolling live telemetry sparkline history."""

    timestamp: float
    total_rss_bytes: int
    main_rss_bytes: int
    workers_rss_bytes: int
    total_cpu_percent: float


@dataclass(frozen=True)
class PerformanceSnapshot:
    """Full point-in-time resource snapshot across the main app and all managed workers."""

    timestamp: float
    main_rss_bytes: int
    main_cpu_percent: float
    workers_rss_bytes: int
    workers_cpu_percent: float
    total_rss_bytes: int
    total_cpu_percent: float
    system_total_ram_bytes: int
    system_available_ram_bytes: int
    active_worker_count: int
    workers: tuple[WorkerSnapshot, ...]


# ---------------------------------------------------------------------------
# Cross-platform zero-dependency OS memory & CPU sampling
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    from ctypes import wintypes

    class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _PROCESS_VM_READ = 0x0010

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _psapi = ctypes.WinDLL("psapi", use_last_error=True)

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
    _kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL

    _psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESS_MEMORY_COUNTERS_EX),
        wintypes.DWORD,
    ]
    _psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    _psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
    _psapi.EmptyWorkingSet.restype = wintypes.BOOL


def _sample_system_ram() -> tuple[int, int]:
    """Return ``(total_bytes, available_bytes)`` of physical system memory."""
    if sys.platform == "win32":
        try:
            st = _MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if _kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return (int(st.ullTotalPhys), int(st.ullAvailPhys))
        except Exception:
            return (0, 0)
    elif sys.platform.startswith("linux"):
        try:
            total_kb = 0
            avail_kb = 0
            with open("/proc/meminfo", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        total_kb = int(line.split()[1])
                    elif line.startswith("MemAvailable:"):
                        avail_kb = int(line.split()[1])
                    if total_kb and avail_kb:
                        break
            return (total_kb * 1024, avail_kb * 1024)
        except OSError:
            return (0, 0)
    elif sys.platform == "darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=1.0).strip()
            total = int(out)
            return (total, 0)
        except Exception:
            return (0, 0)
    return (0, 0)


def _filetime_to_seconds(ft: Any) -> float:
    val = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
    return val / 10_000_000.0


def _parse_ps_cputime(text: str) -> float:
    """Parse BSD/macOS ``ps -o time=`` strings (``MM:SS.cc``, ``HH:MM:SS``, ``D-HH:MM:SS``) into seconds."""
    raw = text.strip()
    if not raw:
        return 0.0
    days = 0
    if "-" in raw:
        day_part, raw = raw.split("-", 1)
        try:
            days = int(day_part)
        except ValueError:
            return 0.0
    parts = raw.split(":")
    try:
        if len(parts) == 2:
            mins, secs = int(parts[0]), float(parts[1])
            return days * 86400.0 + mins * 60.0 + secs
        if len(parts) == 3:
            hours, mins, secs = int(parts[0]), int(parts[1]), float(parts[2])
            return days * 86400.0 + hours * 3600.0 + mins * 60.0 + secs
    except ValueError:
        return 0.0
    return 0.0


def sample_process_metrics(pid: int) -> ProcessSample | None:
    """Sample Working Set / RSS bytes and cumulative CPU time for *pid*."""
    if pid <= 0:
        return None
    if sys.platform == "win32":
        handle = _kernel32.OpenProcess(
            _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_VM_READ,
            False,
            int(pid),
        )
        if not handle:
            handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            counters = _PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS_EX)
            rss = 0
            if _psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                rss = int(counters.WorkingSetSize or counters.PrivateUsage)
            c_time = wintypes.FILETIME()
            e_time = wintypes.FILETIME()
            k_time = wintypes.FILETIME()
            u_time = wintypes.FILETIME()
            cpu_s = 0.0
            if _kernel32.GetProcessTimes(
                handle,
                ctypes.byref(c_time),
                ctypes.byref(e_time),
                ctypes.byref(k_time),
                ctypes.byref(u_time),
            ):
                cpu_s = _filetime_to_seconds(k_time) + _filetime_to_seconds(u_time)
            return ProcessSample(pid=pid, rss_bytes=rss, cpu_time_seconds=cpu_s)
        except Exception:
            return None
        finally:
            _kernel32.CloseHandle(handle)

    if sys.platform.startswith("linux"):
        try:
            rss = 0
            with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        rss = int(line.split()[1]) * 1024
                        break
            cpu_s = 0.0
            with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
                raw = fh.read()
                rparen = raw.rfind(")")
                if rparen >= 0:
                    fields = raw[rparen + 2 :].split()
                    if len(fields) > 13:
                        ticks = int(fields[11]) + int(fields[12])
                        hz = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
                        cpu_s = ticks / float(hz or 100)
            return ProcessSample(pid=pid, rss_bytes=rss, cpu_time_seconds=cpu_s)
        except OSError:
            return None

    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(
                ["ps", "-o", "rss=,time=", "-p", str(pid)],
                text=True,
                timeout=1.0,
            ).strip()
            if not out:
                return None
            tokens = out.split()
            rss = int(tokens[0]) * 1024 if tokens else 0
            cpu_s = _parse_ps_cputime(tokens[1]) if len(tokens) >= 2 else 0.0
            return ProcessSample(pid=pid, rss_bytes=rss, cpu_time_seconds=cpu_s)
        except Exception:
            return None

    return None


def trim_process_memory() -> int:
    """Run Python GC, clear temporary lookup caches, and trim OS working set.

    Returns estimated bytes reclaimed (may be 0 if OS does not report working-set deltas).
    """
    before = sample_process_metrics(os.getpid())
    try:
        from screen_translate.core import dictionary as dict_mod

        cache = getattr(dict_mod, "_CACHE", None)
        if isinstance(cache, dict):
            cache.clear()
    except Exception:
        pass
    gc.collect()
    if sys.platform == "win32":
        try:
            hproc = _kernel32.GetCurrentProcess()
            _psapi.EmptyWorkingSet(hproc)
        except Exception:
            pass
    after = sample_process_metrics(os.getpid())
    if before is not None and after is not None:
        return max(0, before.rss_bytes - after.rss_bytes)
    return 0


class _StopWorkerJob(QRunnable):
    """Stop a blocking subprocess worker off the GUI thread."""

    def __init__(self, fn: Any, on_done: Any | None = None) -> None:
        super().__init__()
        self._fn = fn
        self._on_done = on_done

    def run(self) -> None:
        try:
            self._fn()
        except Exception:
            logger.debug("Background worker stop failed", exc_info=True)
        if callable(self._on_done):
            try:
                self._on_done()
            except Exception:
                pass


class PerformanceManager(QObject):
    """Monitors app + child worker resource usage and auto-unloads idle workers."""

    snapshot_updated = pyqtSignal(object)  # PerformanceSnapshot
    worker_unloaded = pyqtSignal(str, int)  # worker_name, estimated_freed_bytes

    _BG_INTERVAL_MS = 15_000
    _LIVE_INTERVAL_MS = 2_000

    def __init__(self, controller: AppController, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._app_started_at: float = time.monotonic()
        self._prev_cpu: dict[int, tuple[float, float]] = {}  # pid -> (wall_s, cpu_s)
        self._cpu_count: int = max(1, os.cpu_count() or 1)
        self._history: deque[TelemetryPoint] = deque(maxlen=60)
        self._last_snapshot: PerformanceSnapshot | None = None
        self._live_mode: bool = False
        self._unloading_keys: set[str] = set()

        self._timer = QTimer(self)
        self._timer.setInterval(self._BG_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    @property
    def history(self) -> tuple[TelemetryPoint, ...]:
        return tuple(self._history)

    @property
    def last_snapshot(self) -> PerformanceSnapshot | None:
        return self._last_snapshot

    def set_live_monitoring(self, enabled: bool) -> None:
        """Switch between 2s live telemetry (Performance page open) and 15s idle monitoring."""
        self._live_mode = bool(enabled)
        self._timer.setInterval(self._LIVE_INTERVAL_MS if self._live_mode else self._BG_INTERVAL_MS)
        if self._live_mode:
            self.refresh_now()

    def shutdown(self) -> None:
        self._timer.stop()

    def _compute_cpu_percent(self, sample: ProcessSample | None, now: float) -> float:
        if sample is None:
            return 0.0
        prev = self._prev_cpu.get(sample.pid)
        self._prev_cpu[sample.pid] = (now, sample.cpu_time_seconds)
        if prev is None:
            return 0.0
        dt = now - prev[0]
        if dt <= 0.05:
            return 0.0
        dcpu = max(0.0, sample.cpu_time_seconds - prev[1])
        pct = (dcpu / dt) * 100.0 / self._cpu_count
        return max(0.0, min(100.0, pct))

    def _inspect_workers(self, now: float) -> list[dict[str, Any]]:
        """Collect raw metadata for all currently running managed worker subprocesses."""
        entries: list[dict[str, Any]] = []
        ctrl = self.controller

        # 1. Neural OCR worker (PaddleOCR / EasyOCR / RapidOCR)
        ocr_ctrl = getattr(ctrl, "ocr", None)
        if ocr_ctrl is not None:
            backend = getattr(ocr_ctrl, "_backend", None)
            child = getattr(backend, "_child", None) if backend is not None else None
            proc = getattr(child, "process", None) if child is not None else None
            if proc is not None and proc.poll() is None:
                cfg = getattr(backend, "config", None)
                dev = str(getattr(cfg, "device", "") or "").upper()
                eng = str(getattr(backend, "name", "Neural OCR"))
                label = f"{eng} ({dev})" if dev else eng
                entries.append(
                    {
                        "key": "ocr_neural",
                        "category": "ocr",
                        "name": label,
                        "pid": int(proc.pid),
                        "busy": bool(getattr(ocr_ctrl, "busy", False)),
                        "started_at": float(getattr(child, "started_at", now)),
                        "last_used_at": float(getattr(child, "last_used_at", now)),
                    }
                )

        # 2. Unlimited OCR local worker
        try:
            from screen_translate.core.ocr import unlimited_ocr as uocr_mod

            uworker = getattr(uocr_mod, "_LOCAL_WORKER", None)
            uproc = getattr(uworker, "_proc", None) if uworker is not None else None
            if uproc is not None and uproc.poll() is None:
                using_cuda = bool(getattr(uworker, "_using_cuda", False))
                entries.append(
                    {
                        "key": "ocr_unlimited",
                        "category": "ocr",
                        "name": f"Unlimited OCR ({'GPU' if using_cuda else 'CPU'})",
                        "pid": int(uproc.pid),
                        "busy": bool(getattr(uworker, "in_use", False))
                        or bool(getattr(ocr_ctrl, "busy", False)),
                        "started_at": float(getattr(uworker, "started_at", now) or now),
                        "last_used_at": float(getattr(uworker, "last_used_at", now) or now),
                    }
                )
        except Exception:
            pass

        # 3. Argos Translate isolated workers
        backends = getattr(ctrl, "_backends", {})
        if isinstance(backends, dict):
            seen_pids: set[int] = set()
            for bname, backend in backends.items():
                child = getattr(backend, "_child", None)
                proc = getattr(child, "process", None) if child is not None else None
                if proc is not None and proc.poll() is None and int(proc.pid) not in seen_pids:
                    seen_pids.add(int(proc.pid))
                    entries.append(
                        {
                            "key": f"argos:{bname}",
                            "category": "translation",
                            "name": str(bname or "Argos Translate"),
                            "pid": int(proc.pid),
                            "busy": False,
                            "started_at": float(getattr(child, "started_at", now)),
                            "last_used_at": float(getattr(child, "last_used_at", now)),
                        }
                    )

        # 4. Managed Local LibreTranslate server (QProcess)
        lt_proc = getattr(ctrl, "_libre_server_process", None)
        if lt_proc is not None and lt_proc.state() != QProcess.ProcessState.NotRunning:
            pid = int(lt_proc.processId())
            if pid > 0:
                entries.append(
                    {
                        "key": "libretranslate_local",
                        "category": "translation",
                        "name": "Local LibreTranslate",
                        "pid": pid,
                        "busy": False,
                        "started_at": float(getattr(ctrl, "_libre_server_started_at", now) or now),
                        "last_used_at": float(getattr(ctrl, "_libre_server_last_used_at", now) or now),
                    }
                )

        # 5. Neural TTS workers (Kokoro-ONNX, Piper-TTS)
        tts_svc = getattr(ctrl, "tts", None)
        procs_map = getattr(tts_svc, "_procs", None) if tts_svc is not None else None
        if isinstance(procs_map, dict):
            active_cancel = getattr(tts_svc, "_active_cancel", None)
            tts_busy = active_cancel is not None and not active_cancel.is_set()
            for (eng_key, _rt_dir), child in list(procs_map.items()):
                proc = getattr(child, "process", None)
                if proc is not None and proc.poll() is None:
                    entries.append(
                        {
                            "key": f"tts:{eng_key}",
                            "category": "tts",
                            "name": str(getattr(child, "label", eng_key)),
                            "pid": int(proc.pid),
                            "busy": tts_busy,
                            "started_at": float(getattr(child, "started_at", now)),
                            "last_used_at": float(getattr(child, "last_used_at", now)),
                        }
                    )

        return entries

    def sample_snapshot(self) -> PerformanceSnapshot:
        """Capture a fresh memory & CPU snapshot for main app and all active workers."""
        now = time.monotonic()
        main_pid = os.getpid()
        main_sample = sample_process_metrics(main_pid)
        main_rss = main_sample.rss_bytes if main_sample is not None else 0
        main_cpu = self._compute_cpu_percent(main_sample, now)

        raw_workers = self._inspect_workers(now)
        active_pids: set[int] = {main_pid}
        worker_snaps: list[WorkerSnapshot] = [
            WorkerSnapshot(
                key="main_app",
                category="main",
                name="Screen Translate (Main App)",
                detail=f"PID {main_pid} · Uptime {format_duration(now - self._app_started_at)}",
                pid=main_pid,
                running=True,
                busy=False,
                rss_bytes=main_rss,
                cpu_percent=main_cpu,
                idle_seconds=0.0,
                uptime_seconds=max(0.0, now - self._app_started_at),
                can_stop=False,
                color=_CATEGORY_COLORS["main"],
            )
        ]

        workers_rss = 0
        workers_cpu = 0.0
        for item in raw_workers:
            pid = int(item["pid"])
            active_pids.add(pid)
            sample = sample_process_metrics(pid)
            rss = sample.rss_bytes if sample is not None else 0
            cpu = self._compute_cpu_percent(sample, now)
            idle_s = max(0.0, now - float(item["last_used_at"]))
            uptime_s = max(0.0, now - float(item["started_at"]))
            workers_rss += rss
            workers_cpu += cpu
            cat = str(item["category"])
            status = "Busy" if item["busy"] else f"Idle {format_duration(idle_s)}"
            worker_snaps.append(
                WorkerSnapshot(
                    key=str(item["key"]),
                    category=cat,
                    name=str(item["name"]),
                    detail=f"PID {pid} · {status}",
                    pid=pid,
                    running=True,
                    busy=bool(item["busy"]),
                    rss_bytes=rss,
                    cpu_percent=cpu,
                    idle_seconds=idle_s,
                    uptime_seconds=uptime_s,
                    can_stop=True,
                    color=_CATEGORY_COLORS.get(cat, "#64748B"),
                )
            )

        # Prune stale PIDs from CPU delta cache
        for dead_pid in [p for p in self._prev_cpu if p not in active_pids]:
            self._prev_cpu.pop(dead_pid, None)

        sys_total, sys_avail = _sample_system_ram()
        total_rss = main_rss + workers_rss
        total_cpu = min(100.0, main_cpu + workers_cpu)

        snap = PerformanceSnapshot(
            timestamp=now,
            main_rss_bytes=main_rss,
            main_cpu_percent=main_cpu,
            workers_rss_bytes=workers_rss,
            workers_cpu_percent=workers_cpu,
            total_rss_bytes=total_rss,
            total_cpu_percent=total_cpu,
            system_total_ram_bytes=sys_total,
            system_available_ram_bytes=sys_avail,
            active_worker_count=len(raw_workers),
            workers=tuple(worker_snaps),
        )
        self._last_snapshot = snap
        self._history.append(
            TelemetryPoint(
                timestamp=now,
                total_rss_bytes=total_rss,
                main_rss_bytes=main_rss,
                workers_rss_bytes=workers_rss,
                total_cpu_percent=total_cpu,
            )
        )
        return snap

    def refresh_now(self) -> PerformanceSnapshot:
        """Take a fresh snapshot and notify listeners immediately."""
        snap = self.sample_snapshot()
        self.snapshot_updated.emit(snap)
        return snap

    def _category_auto_unload_enabled(self, category: str) -> bool:
        settings = self.controller.settings
        if not bool(settings.get("perf_auto_unload_enabled", True)):
            return False
        if category == "ocr":
            return bool(settings.get("perf_auto_unload_ocr", True))
        if category == "translation":
            return bool(settings.get("perf_auto_unload_translation", True))
        if category == "tts":
            return bool(settings.get("perf_auto_unload_tts", True))
        return False

    def idle_timeout_seconds(self) -> float:
        mins = int(self.controller.settings.get("perf_idle_timeout_minutes") or DEFAULT_IDLE_TIMEOUT_MINUTES)
        return float(max(1, min(240, mins)) * 60)

    def _stop_worker_sync(self, key: str) -> bool:
        """Stop a single worker by *key* synchronously (caller chooses thread)."""
        ctrl = self.controller
        if key == "ocr_neural":
            if hasattr(ctrl, "ocr"):
                ctrl.ocr.close_worker()
                return True
            return False
        if key == "ocr_unlimited":
            from screen_translate.core.ocr.unlimited_ocr import close_unlimited_ocr_worker

            close_unlimited_ocr_worker()
            return True
        if key.startswith("argos:"):
            bname = key.split(":", 1)[1]
            backend = getattr(ctrl, "_backends", {}).get(bname)
            if backend is not None and callable(getattr(backend, "close", None)):
                backend.close()
                ctrl._translation_warmup_key = None
                return True
            return False
        if key == "libretranslate_local":
            ctrl.stop_local_libretranslate_server()
            return True
        if key.startswith("tts:"):
            eng_key = key.split(":", 1)[1]
            if hasattr(ctrl, "tts"):
                ctrl.tts.stop_engine(eng_key)
                return True
            return False
        return False

    def stop_worker(self, key: str, *, async_stop: bool = True) -> tuple[bool, int]:
        """Unload a specific worker by key and emit ``worker_unloaded``."""
        if key in self._unloading_keys or key == "main_app":
            return (False, 0)
        snap = self._last_snapshot or self.sample_snapshot()
        target = next((w for w in snap.workers if w.key == key and w.can_stop), None)
        if target is None:
            return (False, 0)
        est_bytes = target.rss_bytes
        worker_name = target.name

        # QProcess (LibreTranslate) must be stopped on the GUI thread
        if not async_stop or key == "libretranslate_local":
            self._unloading_keys.add(key)
            try:
                stopped = self._stop_worker_sync(key)
            finally:
                self._unloading_keys.discard(key)
            if stopped:
                logger.info("Unloaded worker '%s' (est. %.1f MB freed)", worker_name, est_bytes / (1024 * 1024))
                self.worker_unloaded.emit(worker_name, est_bytes)
                self.refresh_now()
            return (stopped, est_bytes if stopped else 0)

        self._unloading_keys.add(key)

        def _work() -> None:
            try:
                self._stop_worker_sync(key)
            finally:
                self._unloading_keys.discard(key)

        def _after() -> None:
            logger.info("Unloaded worker '%s' (est. %.1f MB freed)", worker_name, est_bytes / (1024 * 1024))
            QTimer.singleShot(0, lambda: self._on_async_unload_done(worker_name, est_bytes))

        QThreadPool.globalInstance().start(_StopWorkerJob(_work, _after))
        return (True, est_bytes)

    def _on_async_unload_done(self, worker_name: str, est_bytes: int) -> None:
        self.worker_unloaded.emit(worker_name, est_bytes)
        if bool(self.controller.settings.get("perf_trim_memory_on_idle", False)):
            trim_process_memory()
        self.refresh_now()

    def unload_all_workers(self) -> tuple[int, int]:
        """Stop all currently running background workers and return ``(count, est_freed_bytes)``."""
        snap = self.sample_snapshot()
        targets = [w for w in snap.workers if w.can_stop and w.running]
        if not targets:
            return (0, 0)
        count = 0
        freed = 0
        for w in targets:
            ok, b = self.stop_worker(w.key, async_stop=True)
            if ok:
                count += 1
                freed += b
        return (count, freed)

    def _on_tick(self) -> None:
        snap = self.sample_snapshot()
        self.snapshot_updated.emit(snap)
        if not bool(self.controller.settings.get("perf_auto_unload_enabled", True)):
            return
        timeout_s = self.idle_timeout_seconds()
        for w in snap.workers:
            if not w.can_stop or not w.running or w.busy:
                continue
            if w.key in self._unloading_keys:
                continue
            if not self._category_auto_unload_enabled(w.category):
                continue
            if w.idle_seconds >= timeout_s:
                logger.info(
                    "Auto-unloading idle worker '%s' after %s idle (timeout=%s)",
                    w.name,
                    format_duration(w.idle_seconds),
                    format_duration(timeout_s),
                )
                self.stop_worker(w.key, async_stop=True)


__all__ = [
    "PerformanceManager",
    "PerformanceSnapshot",
    "ProcessSample",
    "TelemetryPoint",
    "WorkerSnapshot",
    "format_duration",
    "sample_process_metrics",
    "trim_process_memory",
]
