"""Logging configuration for Screen-Translate."""

from __future__ import annotations

import faulthandler
import logging
import sys
import threading
import traceback
from datetime import timedelta
from pathlib import Path
from types import FrameType, TracebackType
from typing import Any, TextIO

from loguru import logger

_THIRD_PARTY_LOGGERS = (
    "urllib3",
    "urllib3.connectionpool",
    "deepl",
    "httpx",
    "httpcore",
    "hpack",
    "h2",
    "h11",
    "aioquic",
    "quic",
)

_current_level_no: int = logging.INFO
_file_sink_id: int | None = None
_crash_file_handle: TextIO | None = None
_crash_file_path: Path | None = None
_hooks_installed: bool = False
_prev_sys_excepthook: Any = None
_prev_threading_excepthook: Any = None
LOG_FILE_TEMPLATE = "screen_translate_{time:YYYY-MM-DD}.log"
CRASH_LOG_NAME = "crash_dump.log"
_MAX_CRASH_LOG_BYTES = 256 * 1024


class _InterceptHandler(logging.Handler):
    """Forward standard-library logging records into loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame: FrameType | None = logging.currentframe()
        depth = 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.bind(logger_name=record.name).opt(
            depth=depth,
            exception=record.exc_info,
        ).log(level, record.getMessage())


def get_log_dir(custom_directory: str | None = None) -> Path:
    """Return the directory containing application log files."""
    from screen_translate.config.settings import resolve_log_directory

    log_dir = resolve_log_directory(custom_directory)
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def get_log_path(custom_directory: str | None = None) -> Path:
    """Return the dated log-file path template for Screen Translate."""
    return get_log_dir(custom_directory) / LOG_FILE_TEMPLATE


def level_filter(record: Any) -> bool:
    """Return True when *record* meets the active runtime log-level threshold."""
    return int(record["level"].no) >= _current_level_no


def set_suppress_third_party(enabled: bool) -> None:
    """Enable or disable throttling of noisy external library loggers."""
    target_level = logging.WARNING if enabled else logging.NOTSET
    for logger_name in _THIRD_PARTY_LOGGERS:
        logging.getLogger(logger_name).setLevel(target_level)


def reconfigure_file_logging(
    *,
    keep_log: bool,
    max_log_rotation: int = 5,
    log_directory: str | None = None,
) -> Path | None:
    """Update the rotating file sink without touching console or UI log sinks."""
    global _file_sink_id
    if _file_sink_id is not None:
        try:
            logger.remove(_file_sink_id)
        except ValueError:
            pass
        _file_sink_id = None

    if not keep_log:
        if _crash_file_handle is not None:
            disable_crash_handler()
        return None

    path = get_log_path() if log_directory is None else get_log_path(log_directory)
    if _crash_file_handle is not None:
        target_crash = get_log_dir(log_directory) / CRASH_LOG_NAME
        if target_crash != _crash_file_path:
            enable_crash_handler(log_directory)
    _file_sink_id = logger.add(
        str(path),
        level="DEBUG",
        filter=level_filter,
        format=_loguru_format(),
        rotation="00:00",
        retention=timedelta(days=max(1, max_log_rotation)),
        encoding="utf-8",
        enqueue=True,
        backtrace=False,
        diagnose=False,
    )
    return path


def enable_crash_handler(log_directory: str | None = None) -> Path | None:
    """Enable ``faulthandler`` against a dedicated file that stays open across log rotation."""
    global _crash_file_handle, _crash_file_path
    disable_crash_handler()
    handle: TextIO | None = None
    try:
        crash_path = get_log_dir(log_directory) / CRASH_LOG_NAME
        if crash_path.is_file() and crash_path.stat().st_size > _MAX_CRASH_LOG_BYTES:
            data = crash_path.read_bytes()[-65536:]
            crash_path.write_bytes(data)
        handle = crash_path.open("a", encoding="utf-8")
        faulthandler.enable(file=handle, all_threads=True)
    except (OSError, RuntimeError, ValueError, AttributeError):
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        return None
    _crash_file_handle = handle
    _crash_file_path = crash_path
    return crash_path


def disable_crash_handler() -> None:
    """Disable ``faulthandler`` and close any dedicated crash-dump file handle."""
    global _crash_file_handle, _crash_file_path
    try:
        if faulthandler.is_enabled():
            faulthandler.disable()
    except (RuntimeError, ValueError, OSError):
        pass
    if _crash_file_handle is not None:
        try:
            _crash_file_handle.close()
        except OSError:
            pass
        _crash_file_handle = None
    _crash_file_path = None


def _format_hook_trace(exc_type: type[BaseException], tb: TracebackType | None) -> str:
    frames = traceback.extract_tb(tb)[-15:] if tb is not None else []
    locs = " -> ".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in frames)
    return f"{exc_type.__name__} ({locs})" if locs else exc_type.__name__


def install_exception_hooks() -> None:
    """Install sanitized global uncaught-exception hooks without losing previous handlers."""
    global _hooks_installed, _prev_sys_excepthook, _prev_threading_excepthook
    if _hooks_installed:
        return
    _hooks_installed = True
    _prev_sys_excepthook = sys.excepthook
    _prev_threading_excepthook = threading.excepthook

    def _sys_hook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: TracebackType | None,
    ) -> None:
        if not issubclass(exc_type, KeyboardInterrupt):
            logger.bind(logger_name="Crash").error(
                "Uncaught exception: {}",
                _format_hook_trace(exc_type, exc_tb),
            )
        if _prev_sys_excepthook is not None:
            _prev_sys_excepthook(exc_type, exc_value, exc_tb)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        thread_name = args.thread.name if args.thread is not None else "unknown"
        logger.bind(logger_name="Crash").error(
            "Uncaught thread exception (thread={}): {}",
            thread_name,
            _format_hook_trace(args.exc_type, args.exc_traceback),
        )
        if _prev_threading_excepthook is not None:
            _prev_threading_excepthook(args)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def setup_logging(
    level: str = "INFO",
    keep_log: bool = False,
    suppress_third_party: bool = True,
    max_log_rotation: int = 5,
    log_directory: str | None = None,
    *,
    enable_faulthandler: bool = False,
) -> None:
    """Initialise application logging through loguru."""
    global _file_sink_id
    logger.configure(extra={"logger_name": "screen_translate"})
    _configure_stdlib_intercept()
    set_log_level(level)
    logger.remove()
    _file_sink_id = None
    stream = sys.stdout if sys.stdout is not None else sys.stderr
    if stream is not None:
        logger.add(
            stream,
            level="DEBUG",
            filter=level_filter,
            format=_loguru_format(),
            enqueue=True,
            backtrace=False,
            diagnose=False,
        )

    reconfigure_file_logging(
        keep_log=keep_log,
        max_log_rotation=max_log_rotation,
        log_directory=log_directory,
    )

    if enable_faulthandler and keep_log:
        enable_crash_handler(log_directory)
    else:
        disable_crash_handler()

    set_suppress_third_party(suppress_third_party)


def set_log_level(level: str) -> None:
    """Update stdlib and loguru runtime thresholds immediately."""
    global _current_level_no
    normalized = level.strip().upper() or "INFO"
    resolved = getattr(logging, normalized, logging.INFO)
    if not isinstance(resolved, int):
        resolved = logging.INFO
    _current_level_no = resolved
    logging.getLogger().setLevel(resolved)


def _configure_stdlib_intercept() -> None:
    """Route standard logging into loguru."""
    root_logger = logging.getLogger()
    root_logger.handlers = [_InterceptHandler()]
    root_logger.setLevel(logging.DEBUG)

    for name in list(logging.root.manager.loggerDict):
        std_logger = logging.getLogger(name)
        std_logger.handlers = []
        std_logger.propagate = True


def _loguru_format() -> str:
    """Return the shared loguru format string."""
    return (
        "<green>{time:YYYY-MM-DD HH:mm:ss,SSS}</green> "
        "[<level>{level}</level>] "
        "{extra[logger_name]}: {message}"
    )


def _quiet_third_party_loggers() -> None:
    """Reduce noisy dependency logs while keeping app logs at the chosen level."""
    set_suppress_third_party(True)


__all__ = [
    "CRASH_LOG_NAME",
    "disable_crash_handler",
    "enable_crash_handler",
    "get_log_dir",
    "get_log_path",
    "install_exception_hooks",
    "level_filter",
    "logger",
    "reconfigure_file_logging",
    "set_log_level",
    "set_suppress_third_party",
    "setup_logging",
]
