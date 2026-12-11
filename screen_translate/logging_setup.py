"""Logging configuration for Screen-Translate."""

from __future__ import annotations

import logging
import sys
from datetime import timedelta
from pathlib import Path
from types import FrameType
from typing import Any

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
LOG_FILE_TEMPLATE = "screen_translate_{time:YYYY-MM-DD}.log"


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
        return None

    path = get_log_path() if log_directory is None else get_log_path(log_directory)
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


def setup_logging(
    level: str = "INFO",
    keep_log: bool = False,
    suppress_third_party: bool = True,
    max_log_rotation: int = 5,
    log_directory: str | None = None,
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
    "get_log_dir",
    "get_log_path",
    "level_filter",
    "logger",
    "reconfigure_file_logging",
    "set_log_level",
    "set_suppress_third_party",
    "setup_logging",
]
