"""Sanitized structured logging and crash diagnostics for the Reader."""

from __future__ import annotations

import itertools
import platform
import re
import threading
import time
import traceback
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from loguru import logger

_SAFE_EXC_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Warning|Interrupt|Exit)$")


def sanitize_error(exc: BaseException | str) -> str:
    """Return a non-sensitive error identifier without raw messages, paths, or content."""
    if isinstance(exc, BaseException):
        name = type(exc).__name__
        if isinstance(exc, OSError) and exc.errno is not None:
            return f"{name}(errno={exc.errno})"
        return name
    if isinstance(exc, str):
        stripped = exc.strip()
        if _SAFE_EXC_NAME_RE.match(stripped):
            return stripped
    return "Error"


def format_sanitized_traceback(exc: BaseException, *, max_frames: int = 12) -> str:
    """Format a compact traceback using basenames and line numbers only (no paths or message text)."""
    frames = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ is not None else []
    prefix = ""
    if len(frames) > max_frames:
        frames = frames[-max_frames:]
        prefix = "... -> "
    locs = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}" for frame in frames)
    err_name = sanitize_error(exc)
    if locs:
        return f"{prefix}{locs} | {err_name}"
    return err_name


class ReaderLogger:
    """Session-scoped structured logger with job correlation, rate limiting, and ring buffer."""

    def __init__(self, session_id: str | None = None) -> None:
        self.session_id = (session_id or uuid.uuid4().hex[:4]).strip()[:8]
        self._lock = threading.Lock()
        self._job_counter = itertools.count(1)
        self._active_ops: dict[int, tuple[str, str, float]] = {}
        self._recent_events: deque[str] = deque(maxlen=30)
        self._recent_failures: deque[str] = deque(maxlen=15)
        self._throttle_state: dict[str, tuple[float, int]] = {}

    def next_job_id(self) -> int:
        with self._lock:
            return next(self._job_counter)

    def log(self, level: str, channel: str, message: str, *, exc: BaseException | None = None) -> None:
        lvl = level.strip().upper() or "DEBUG"
        body = f"session={self.session_id} {message}".strip()
        if exc is not None:
            body = f"{body} tb={format_sanitized_traceback(exc)}"
        entry = f"[{lvl}] [{channel}] {body}"
        with self._lock:
            self._recent_events.append(entry)
            if lvl in {"ERROR", "CRITICAL"}:
                self._recent_failures.append(entry)
        logger.bind(logger_name=channel).log(lvl, body)

    def debug(self, channel: str, message: str) -> None:
        self.log("DEBUG", channel, message)

    def info(self, channel: str, message: str) -> None:
        self.log("INFO", channel, message)

    def warning(self, channel: str, message: str) -> None:
        self.log("WARNING", channel, message)

    def error(self, channel: str, message: str, *, exc: BaseException | None = None) -> None:
        self.log("ERROR", channel, message, exc=exc)

    def log_throttled(
        self,
        key: str,
        interval_sec: float,
        level: str,
        channel: str,
        message: str,
    ) -> bool:
        """Emit *message* at most once per *interval_sec* for *key*, reporting suppressed counts."""
        now = time.monotonic()
        with self._lock:
            prev = self._throttle_state.get(key)
            if prev is not None and (now - prev[0]) < interval_sec:
                self._throttle_state[key] = (prev[0], prev[1] + 1)
                return False
            suppressed = prev[1] if prev is not None else 0
            self._throttle_state[key] = (now, 0)
        full_msg = f"{message} suppressed={suppressed}" if suppressed > 0 else message
        self.log(level, channel, full_msg)
        return True

    def start_op(self, channel: str, desc: str = "", *, job_id: int | None = None) -> int:
        with self._lock:
            jid = job_id if job_id is not None else next(self._job_counter)
            self._active_ops[jid] = (channel, desc, time.monotonic())
        msg = f"job={jid} start {desc}".strip()
        self.debug(channel, msg)
        return jid

    def _pop_op(self, job_id: int) -> tuple[str, int]:
        now = time.monotonic()
        with self._lock:
            entry = self._active_ops.pop(job_id, None)
        if entry is None:
            return ("", 0)
        _chan, desc, started = entry
        elapsed_ms = max(0, round((now - started) * 1000))
        return (desc, elapsed_ms)

    def complete_op(self, channel: str, job_id: int, desc: str = "", *, slow_ms: int = 1500) -> int:
        stored_desc, elapsed_ms = self._pop_op(job_id)
        final_desc = desc or stored_desc
        parts = [f"job={job_id}", "complete"]
        if final_desc:
            parts.append(final_desc)
        parts.append(f"elapsed_ms={elapsed_ms}")
        self.debug(channel, " ".join(parts))
        if elapsed_ms >= slow_ms:
            slow_parts = [f"job={job_id}", "slow"]
            if final_desc:
                slow_parts.append(final_desc)
            slow_parts.append(f"elapsed_ms={elapsed_ms}")
            self.warning(channel, " ".join(slow_parts))
        return elapsed_ms

    def cancel_op(self, channel: str, job_id: int, desc: str = "") -> int:
        stored_desc, elapsed_ms = self._pop_op(job_id)
        final_desc = desc or stored_desc
        parts = [f"job={job_id}", "cancelled"]
        if final_desc:
            parts.append(final_desc)
        parts.append(f"elapsed_ms={elapsed_ms}")
        self.debug(channel, " ".join(parts))
        return elapsed_ms

    def fail_op(
        self,
        channel: str,
        job_id: int,
        exc: BaseException | str,
        desc: str = "",
    ) -> int:
        stored_desc, elapsed_ms = self._pop_op(job_id)
        final_desc = desc or stored_desc
        err_name = sanitize_error(exc)
        parts = [f"job={job_id}", "failed"]
        if final_desc:
            parts.append(final_desc)
        parts.append(f"elapsed_ms={elapsed_ms}")
        parts.append(f"error={err_name}")
        self.error(channel, " ".join(parts), exc=exc if isinstance(exc, BaseException) else None)
        return elapsed_ms

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            active = [
                {
                    "job_id": jid,
                    "channel": chan,
                    "desc": desc,
                    "elapsed_ms": max(0, round((now - started) * 1000)),
                }
                for jid, (chan, desc, started) in self._active_ops.items()
            ]
            failures = list(self._recent_failures)
            events = list(self._recent_events)
        return {
            "active_ops": active,
            "recent_failures": failures,
            "recent_events": events,
        }


def format_diagnostics_summary(
    *,
    session_id: str,
    book_format: str,
    unit_count: int,
    current_unit: int,
    view_mode: str,
    pdf_page_view: bool,
    zoom: float,
    font_size: int,
    paper_theme: str,
    target_lang: str,
    left_open: bool,
    active_tool: str,
    pdf_cache_size: int,
    logger_snapshot: dict[str, Any],
    qt_platform: str = "",
    theme_name: str = "",
) -> str:
    """Build a sanitized Reader diagnostics summary free of user content and paths."""
    from PyQt6.QtCore import QT_VERSION_STR

    from screen_translate import __version__

    lines = [
        "Screen Translate Reader Diagnostics (Sanitized)",
        f"App Version: {__version__}",
        f"OS: {platform.system()} {platform.release()} ({platform.machine()})",
        f"Python: {platform.python_version()}",
        f"Qt: {QT_VERSION_STR} (platform={qt_platform or 'unknown'})",
        f"App Theme: {theme_name or 'unknown'}",
        "",
        "Reader State:",
        f"  session_id: {session_id}",
        f"  format: {book_format}",
        f"  units: {unit_count}",
        f"  current_unit: {current_unit + 1} / {max(1, unit_count)}",
        f"  view_mode: {view_mode}",
        f"  pdf_page_view: {pdf_page_view}",
        f"  zoom: {round(zoom * 100)}%",
        f"  font_size: {font_size}pt",
        f"  paper_theme: {paper_theme}",
        f"  target_lang: {target_lang or 'none'}",
        f"  left_sidebar_open: {left_open}",
        f"  active_tool: {active_tool or 'none'}",
        f"  pdf_cache_entries: {pdf_cache_size}",
        "",
        "Active Operations:",
    ]
    active_ops = logger_snapshot.get("active_ops") or []
    if active_ops:
        for op in active_ops:
            lines.append(
                f"  - [{op['channel']}] job={op['job_id']} {op['desc']} elapsed_ms={op['elapsed_ms']}".strip()
            )
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append("Recent Failures:")
    failures = logger_snapshot.get("recent_failures") or []
    if failures:
        lines.extend(f"  - {item}" for item in failures)
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append("Recent Reader Events:")
    events = logger_snapshot.get("recent_events") or []
    if events:
        lines.extend(f"  - {item}" for item in events[-15:])
    else:
        lines.append("  (none)")

    return "\n".join(lines)
