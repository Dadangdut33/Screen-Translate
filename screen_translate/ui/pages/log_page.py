"""Live terminal-style log viewer and detachable log window."""

from __future__ import annotations

import html
import logging
from collections import deque
from typing import TYPE_CHECKING, Any

from loguru import logger
from PyQt6.QtCore import QObject, QSignalBlocker, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFont, QFontDatabase, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QFontComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, ComboBox, PushButton, isDarkTheme, qconfig

from screen_translate.logging_setup import level_filter, set_log_level
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.icons import load_qta_icon
from screen_translate.ui.widgets.smooth_scroll import attach_wheel_scroller

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

_LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
_MAX_LOG_ENTRIES = 5000
_PREFERRED_MONO_FONTS = (
    "Cascadia Mono",
    "JetBrains Mono",
    "Consolas",
    "Fira Code",
    "DejaVu Sans Mono",
    "Courier New",
)
_FIELD_SEP = "\x1f"
_std_logger = logging.getLogger(__name__)

_DARK_TERMINAL_PALETTE: dict[str, Any] = {
    "bg": "#0d1117",
    "border": "rgba(255, 255, 255, 0.10)",
    "fg": "#e6edf3",
    "sel_fg": "#ffffff",
    "sel_bg": "#264f78",
    "ts": "#3fb950",
    "logger": "#bc8cff",
    "levels": {
        "DEBUG": ("#8b949e", "#9da7b3", ""),
        "INFO": ("#58a6ff", "#e6edf3", ""),
        "WARNING": ("#d29922", "#f2cc60", ""),
        "ERROR": ("#f85149", "#ffa198", ""),
        "CRITICAL": ("#ff7b72", "#ffa198", "#3d1719"),
    },
}

_LIGHT_TERMINAL_PALETTE: dict[str, Any] = {
    "bg": "#f6f8fa",
    "border": "rgba(0, 0, 0, 0.12)",
    "fg": "#1f2328",
    "sel_fg": "#1f2328",
    "sel_bg": "#b6e3ff",
    "ts": "#1a7f37",
    "logger": "#8250df",
    "levels": {
        "DEBUG": ("#57606a", "#57606a", ""),
        "INFO": ("#0969da", "#1f2328", ""),
        "WARNING": ("#9a6700", "#7d4e00", ""),
        "ERROR": ("#cf222e", "#a40e26", ""),
        "CRITICAL": ("#a40e26", "#a40e26", "#ffebe9"),
    },
}


def _resolve_terminal_font(preferred_family: str) -> QFont:
    """Return a crisp monospace QFont for terminal log rendering."""
    cleaned = str(preferred_family or "").strip()
    families = set(QFontDatabase.families())
    chosen = ""
    if cleaned and cleaned in families:
        chosen = cleaned
    else:
        for candidate in _PREFERRED_MONO_FONTS:
            if candidate in families:
                chosen = candidate
                break
    font = QFont(chosen) if chosen else QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSize(10)
    return font


def _apply_terminal_style(view: QPlainTextEdit, *, dark: bool) -> None:
    """Apply dark or light terminal canvas colors and borders to *view*."""
    palette = _DARK_TERMINAL_PALETTE if dark else _LIGHT_TERMINAL_PALETTE
    view.setStyleSheet(
        "QPlainTextEdit#LogTerminalView {"
        f"  background-color: {palette['bg']};"
        f"  color: {palette['fg']};"
        f"  border: 1px solid {palette['border']};"
        "  border-radius: 8px;"
        "  padding: 10px 12px;"
        f"  selection-color: {palette['sel_fg']};"
        f"  selection-background-color: {palette['sel_bg']};"
        "}"
    )


def format_log_entry_html(
    timestamp: str,
    level: str,
    logger_name: str,
    message: str,
    *,
    dark: bool,
) -> str:
    """Render one structured log record as terminal color-coded HTML."""
    palette = _DARK_TERMINAL_PALETTE if dark else _LIGHT_TERMINAL_PALETTE
    norm_level = (level or "INFO").strip().upper()
    levels: dict[str, tuple[str, str, str]] = palette["levels"]
    lvl_fg, msg_fg, lvl_bg = levels.get(norm_level, levels["INFO"])

    escaped_ts = html.escape(timestamp)
    escaped_lvl = html.escape(f"[{norm_level:<5}]" if len(norm_level) < 5 else f"[{norm_level}]")
    escaped_logger = html.escape(logger_name)
    escaped_msg = html.escape(message).replace("\n", "<br/>")

    lvl_style = f"color:{lvl_fg}; font-weight:700;"
    if lvl_bg:
        lvl_style += f" background-color:{lvl_bg};"

    parts: list[str] = []
    if escaped_ts:
        parts.append(f"<span style='color:{palette['ts']};'>{escaped_ts}</span> ")
    parts.append(f"<span style='{lvl_style}'>{escaped_lvl}</span> ")
    if escaped_logger:
        parts.append(f"<span style='color:{palette['logger']};'>{escaped_logger}</span>: ")
    parts.append(f"<span style='color:{msg_fg}; white-space: pre-wrap;'>{escaped_msg}</span>")
    return "".join(parts)


def _append_formatted_entry(
    view: QPlainTextEdit,
    timestamp: str,
    level: str,
    logger_name: str,
    message: str,
    *,
    dark: bool,
    auto_scroll: bool,
) -> None:
    """Append one color-coded entry to *view* and optionally scroll to bottom."""
    view.appendHtml(
        format_log_entry_html(timestamp, level, logger_name, message, dark=dark)
    )
    if auto_scroll:
        scrollbar = view.verticalScrollBar()
        if scrollbar is not None:
            scrollbar.setValue(scrollbar.maximum())


def _rebuild_terminal_view(
    view: QPlainTextEdit,
    entries: deque[tuple[str, str, str, str]],
    *,
    dark: bool,
    auto_scroll: bool,
) -> None:
    """Re-render buffered log entries into *view* using the active palette."""
    _apply_terminal_style(view, dark=dark)
    was_updates_enabled = view.updatesEnabled()
    if was_updates_enabled:
        view.setUpdatesEnabled(False)
    try:
        view.clear()
        for ts, lvl, name, msg in entries:
            view.appendHtml(format_log_entry_html(ts, lvl, name, msg, dark=dark))
    finally:
        if was_updates_enabled:
            view.setUpdatesEnabled(True)
    if auto_scroll:
        view.moveCursor(QTextCursor.MoveOperation.End)
        scrollbar = view.verticalScrollBar()
        if scrollbar is not None:
            scrollbar.setValue(scrollbar.maximum())


def _configure_terminal_controls(
    parent: QWidget,
    *,
    level_name: str,
    font: QFont,
    word_wrap: bool = True,
) -> tuple[
    QHBoxLayout,
    ComboBox,
    QFontComboBox,
    CheckBox,
    CheckBox,
    PushButton,
    PushButton,
    QPlainTextEdit,
]:
    """Build the shared terminal toolbar controls and read-only view."""
    hl = QHBoxLayout()
    hl.setContentsMargins(0, 0, 0, 0)
    hl.setSpacing(8)

    hl.addWidget(QLabel("Level:", parent))
    cb_level = ComboBox(parent)
    cb_level.addItems(_LOG_LEVELS)
    idx = cb_level.findText(level_name)
    cb_level.setCurrentIndex(max(0, idx))
    hl.addWidget(cb_level)

    hl.addWidget(QLabel("Font:", parent))
    cb_font = QFontComboBox(parent)
    cb_font.setObjectName("LogFontCombo")
    cb_font.setFontFilters(QFontComboBox.FontFilter.MonospacedFonts)
    cb_font.setCurrentFont(font)
    hl.addWidget(cb_font)

    chk_scroll = CheckBox("Auto-scroll", parent)
    chk_scroll.setChecked(True)
    hl.addWidget(chk_scroll)

    chk_wrap = CheckBox("Wrap text", parent)
    chk_wrap.setChecked(word_wrap)
    hl.addWidget(chk_wrap)

    btn_copy = PushButton("Copy", parent)
    btn_copy.setToolTip("Copy all visible log lines to clipboard")
    hl.addWidget(btn_copy)

    btn_clear = PushButton("Clear", parent)
    btn_clear.setToolTip("Clear terminal log buffer")
    hl.addWidget(btn_clear)

    log_view = QPlainTextEdit(parent)
    log_view.setObjectName("LogTerminalView")
    log_view.setReadOnly(True)
    log_view.setMaximumBlockCount(_MAX_LOG_ENTRIES)
    log_view.setLineWrapMode(
        QPlainTextEdit.LineWrapMode.WidgetWidth if word_wrap else QPlainTextEdit.LineWrapMode.NoWrap
    )
    log_view.setFont(font)
    attach_wheel_scroller(log_view)
    _apply_terminal_style(log_view, dark=isDarkTheme())

    return hl, cb_level, cb_font, chk_scroll, chk_wrap, btn_copy, btn_clear, log_view


class _LogEmitter(QObject):
    """Qt bridge for structured log records coming from loguru sinks."""

    entry_ready = pyqtSignal(str, str, str, str)


class _QtLogSink:
    """Loguru sink that forwards structured fields into the UI thread."""

    def __init__(self, emitter: _LogEmitter) -> None:
        self._emitter = emitter

    def write(self, message: str) -> None:
        text = message.rstrip("\r\n")
        if not text:
            return
        parts = text.split(_FIELD_SEP, 3)
        if len(parts) == 4:
            timestamp, level, logger_name, body = parts
        else:
            timestamp, level, logger_name, body = "", "INFO", "screen_translate", text
        self._emitter.entry_ready.emit(timestamp, level, logger_name, body)


class DetachedLogWindow(QWidget):
    """Standalone detached terminal log window synchronized with :class:`LogPage`."""

    def __init__(self, owner: LogPage) -> None:
        super().__init__(None)
        self._owner = owner
        self.setObjectName("DetachedLogWindow")
        self.setWindowTitle("Screen Translate — Terminal Log")
        self.setWindowIcon(load_icon())
        self.resize(940, 540)
        self.setMinimumSize(640, 360)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        vl = QVBoxLayout(self)
        vl.setContentsMargins(14, 12, 14, 12)
        vl.setSpacing(10)

        saved_font = _resolve_terminal_font(
            str(owner.controller.settings.get("log_font_family", "Cascadia Mono"))
        )
        level_name = str(owner.controller.settings.get("log_level", "INFO")).upper()
        (
            hl,
            self._cb_level,
            self._cb_font,
            self._chk_scroll,
            self._chk_wrap,
            self._btn_copy,
            self._btn_clear,
            self._log_view,
        ) = _configure_terminal_controls(
            self,
            level_name=level_name,
            font=saved_font,
            word_wrap=owner._chk_wrap.isChecked(),
        )

        self._btn_close = PushButton("Close", self)
        self._btn_close.clicked.connect(self.close)
        hl.addStretch()
        hl.addWidget(self._btn_close)

        vl.addLayout(hl)
        vl.addWidget(self._log_view, 1)

        self._cb_level.currentTextChanged.connect(owner._on_level_changed)
        self._cb_font.currentFontChanged.connect(owner._on_font_changed)
        self._chk_wrap.toggled.connect(owner._on_word_wrap_changed)
        self._btn_copy.clicked.connect(owner.copy_logs)
        self._btn_clear.clicked.connect(owner.clear_logs)
        self._chk_scroll.setChecked(owner._chk_scroll.isChecked())

        self._refresh_icons()

    def _refresh_icons(self) -> None:
        self._btn_copy.setIcon(load_qta_icon("mdi6.content-copy"))
        self._btn_clear.setIcon(load_qta_icon("mdi6.trash-can-outline"))
        self._btn_close.setIcon(load_qta_icon("mdi6.close"))

    def sync_from_owner(self) -> None:
        """Backfill current buffer, font, level, and theme from the owner page."""
        self.sync_level(self._owner._cb_level.currentText())
        self.sync_font(self._owner._log_view.font())
        self.sync_word_wrap(self._owner._chk_wrap.isChecked())
        _rebuild_terminal_view(
            self._log_view,
            self._owner._entries,
            dark=isDarkTheme(),
            auto_scroll=self._chk_scroll.isChecked(),
        )
        self._refresh_icons()

    @pyqtSlot(str, str, str, str)
    def append_entry(self, timestamp: str, level: str, logger_name: str, message: str) -> None:
        _append_formatted_entry(
            self._log_view,
            timestamp,
            level,
            logger_name,
            message,
            dark=isDarkTheme(),
            auto_scroll=self._chk_scroll.isChecked(),
        )

    def clear_view(self) -> None:
        self._log_view.clear()

    def sync_level(self, level_name: str) -> None:
        idx = self._cb_level.findText(level_name)
        if idx >= 0 and self._cb_level.currentIndex() != idx:
            with QSignalBlocker(self._cb_level):
                self._cb_level.setCurrentIndex(idx)

    def sync_font(self, font: QFont) -> None:
        updated = QFont(font)
        updated.setPointSize(10)
        self._log_view.setFont(updated)
        with QSignalBlocker(self._cb_font):
            self._cb_font.setCurrentFont(updated)

    def sync_word_wrap(self, enabled: bool) -> None:
        self._log_view.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth if enabled else QPlainTextEdit.LineWrapMode.NoWrap
        )
        with QSignalBlocker(self._chk_wrap):
            self._chk_wrap.setChecked(enabled)


class LogPage(QWidget):
    """Embedded live terminal log viewer backed by loguru."""

    def __init__(self, controller: AppController) -> None:
        """Create the log page.

        Args:
            controller: Application controller.
        """
        super().__init__()
        self.controller = controller
        self.setObjectName("LogPage")
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        self._sink_id: int | None = None
        self._emitter = _LogEmitter()
        self._entries: deque[tuple[str, str, str, str]] = deque(maxlen=_MAX_LOG_ENTRIES)
        self._detached_window: DetachedLogWindow | None = None
        self._build_ui()
        self._install_handler()

        qconfig.themeChanged.connect(self._on_theme_changed)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.close_detached)

    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        vl = QVBoxLayout(self)
        vl.setContentsMargins(14, 12, 14, 12)
        vl.setSpacing(10)

        saved_font = _resolve_terminal_font(
            str(self.controller.settings.get("log_font_family", "Cascadia Mono"))
        )
        level_name = str(self.controller.settings.get("log_level", "INFO")).upper()
        word_wrap = bool(self.controller.settings.get("log_word_wrap", True))
        (
            hl,
            self._cb_level,
            self._cb_font,
            self._chk_scroll,
            self._chk_wrap,
            self._btn_copy,
            self._btn_clear,
            self._log_view,
        ) = _configure_terminal_controls(
            self, level_name=level_name, font=saved_font, word_wrap=word_wrap
        )

        self._btn_detach = PushButton("Detach", self)
        self._btn_detach.setToolTip("Open terminal log in a separate window")
        self._btn_detach.clicked.connect(self.open_detached_window)

        hl.addStretch()
        hl.addWidget(self._btn_detach)
        vl.addLayout(hl)
        vl.addWidget(self._log_view, 1)

        self._cb_level.currentTextChanged.connect(self._on_level_changed)
        self._cb_font.currentFontChanged.connect(self._on_font_changed)
        self._chk_wrap.toggled.connect(self._on_word_wrap_changed)
        self._btn_copy.clicked.connect(self.copy_logs)
        self._btn_clear.clicked.connect(self.clear_logs)
        self._refresh_icons()

    def _refresh_icons(self) -> None:
        self._btn_copy.setIcon(load_qta_icon("mdi6.content-copy"))
        self._btn_clear.setIcon(load_qta_icon("mdi6.trash-can-outline"))
        self._btn_detach.setIcon(load_qta_icon("mdi6.open-in-new"))

    def _install_handler(self) -> None:
        """Attach a loguru sink that appends structured entries into the view."""
        self._emitter.entry_ready.connect(self._append_log_entry)
        self._sink_id = logger.add(
            _QtLogSink(self._emitter),
            format=(
                f"{{time:HH:mm:ss}}{_FIELD_SEP}"
                f"{{level.name}}{_FIELD_SEP}"
                f"{{extra[logger_name]}}{_FIELD_SEP}"
                "{message}"
            ),
            level="DEBUG",
            filter=level_filter,
            enqueue=True,
            backtrace=False,
            diagnose=False,
        )

    def sync_level_from_settings(self) -> None:
        """Keep the level selectors synchronized with persisted settings."""
        level_name = str(self.controller.settings.get("log_level", "INFO")).upper()
        idx = self._cb_level.findText(level_name)
        if idx >= 0 and self._cb_level.currentIndex() != idx:
            with QSignalBlocker(self._cb_level):
                self._cb_level.setCurrentIndex(idx)
        if self._detached_window is not None:
            self._detached_window.sync_level(level_name)

    def showEvent(self, event: object) -> None:  # type: ignore[override]
        super().showEvent(event)  # type: ignore[arg-type]
        self.sync_level_from_settings()

    @pyqtSlot()
    def open_detached_window(self) -> None:
        """Open or focus the standalone detached terminal log window."""
        if self._detached_window is None:
            self._detached_window = DetachedLogWindow(self)
        self._detached_window.sync_from_owner()
        self._detached_window.show()
        self._detached_window.raise_()
        self._detached_window.activateWindow()

    @pyqtSlot()
    def close_detached(self) -> None:
        """Close the detached terminal window if it exists."""
        if self._detached_window is not None:
            self._detached_window.close()

    @pyqtSlot()
    def clear_logs(self) -> None:
        """Clear both embedded and detached terminal views."""
        self._entries.clear()
        self._log_view.clear()
        if self._detached_window is not None:
            self._detached_window.clear_view()

    @pyqtSlot()
    def copy_logs(self) -> None:
        """Copy current plain-text log contents to the system clipboard."""
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._log_view.toPlainText())

    @pyqtSlot(str, str, str, str)
    def _append_log_entry(
        self,
        timestamp: str,
        level: str,
        logger_name: str,
        message: str,
    ) -> None:
        """Store and render one color-coded log entry in active terminal views."""
        self._entries.append((timestamp, level, logger_name, message))
        dark = isDarkTheme()
        _append_formatted_entry(
            self._log_view,
            timestamp,
            level,
            logger_name,
            message,
            dark=dark,
            auto_scroll=self._chk_scroll.isChecked(),
        )
        if self._detached_window is not None and self._detached_window.isVisible():
            self._detached_window.append_entry(timestamp, level, logger_name, message)

    @pyqtSlot()
    def _on_theme_changed(self) -> None:
        """Re-apply terminal canvas colors, icons, and re-colorize buffered entries."""
        dark = isDarkTheme()
        _rebuild_terminal_view(
            self._log_view,
            self._entries,
            dark=dark,
            auto_scroll=self._chk_scroll.isChecked(),
        )
        self._refresh_icons()
        if self._detached_window is not None:
            _rebuild_terminal_view(
                self._detached_window._log_view,
                self._entries,
                dark=dark,
                auto_scroll=self._detached_window._chk_scroll.isChecked(),
            )
            self._detached_window._refresh_icons()

    @pyqtSlot(str)
    def _on_level_changed(self, level_name: str) -> None:
        """Update the effective application log level."""
        set_log_level(level_name)
        self.controller.settings.set("log_level", level_name)
        idx = self._cb_level.findText(level_name)
        if idx >= 0 and self._cb_level.currentIndex() != idx:
            with QSignalBlocker(self._cb_level):
                self._cb_level.setCurrentIndex(idx)
        if self._detached_window is not None:
            self._detached_window.sync_level(level_name)
        _std_logger.info("Log level changed to %s", level_name)

    @pyqtSlot(QFont)
    def _on_font_changed(self, font: QFont) -> None:
        """Update the terminal font family across embedded and detached windows."""
        current = self._log_view.font()
        current.setFamily(font.family())
        current.setPointSize(10)
        self._log_view.setFont(current)
        with QSignalBlocker(self._cb_font):
            self._cb_font.setCurrentFont(current)
        if self._detached_window is not None:
            self._detached_window.sync_font(current)
        self.controller.settings.set("log_font_family", font.family())

    @pyqtSlot(bool)
    def _on_word_wrap_changed(self, enabled: bool) -> None:
        """Toggle line wrapping across embedded and detached terminal views."""
        flag = bool(enabled)
        self._log_view.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth if flag else QPlainTextEdit.LineWrapMode.NoWrap
        )
        with QSignalBlocker(self._chk_wrap):
            self._chk_wrap.setChecked(flag)
        if self._detached_window is not None:
            self._detached_window.sync_word_wrap(flag)
        self.controller.settings.set("log_word_wrap", flag)

    def __del__(self) -> None:
        """Remove loguru handler and theme signal connection on garbage collection."""
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):
            pass
        if self._sink_id is not None:
            try:
                logger.remove(self._sink_id)
            except ValueError:
                pass


LogWindow = LogPage
