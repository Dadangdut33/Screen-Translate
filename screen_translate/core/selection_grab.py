"""Cross-OS selected text grabber for QTranslate-style instant translation.

Captures the currently selected text from whichever application has focus
without blocking the Qt event loop, while preserving and restoring the user's
previous clipboard text.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QClipboard
from PyQt6.QtWidgets import QApplication

logger = logging.getLogger(__name__)


def _send_copy_shortcut_sync() -> bool:
    """Release held modifier keys and synthesize Ctrl+C (or Cmd+C on macOS).

    Runs on a worker thread so small key-release sleeps never block the UI.
    Returns True if the synthetic key press succeeded.
    """
    if sys.platform.startswith("linux"):
        session = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
        if session == "wayland":
            # Wayland compositors disallow synthetic global key injection.
            return False
    try:
        from pynput import keyboard as pynput_keyboard

        kb = pynput_keyboard.Controller()

        # Release modifiers that may still be physically held from the global
        # hotkey (e.g. Ctrl+Alt+Q) so the target app receives a clean Ctrl+C.
        for key in (
            pynput_keyboard.Key.alt,
            pynput_keyboard.Key.alt_l,
            pynput_keyboard.Key.alt_r,
            pynput_keyboard.Key.shift,
            pynput_keyboard.Key.shift_l,
            pynput_keyboard.Key.shift_r,
            pynput_keyboard.Key.ctrl,
            pynput_keyboard.Key.ctrl_l,
            pynput_keyboard.Key.ctrl_r,
            pynput_keyboard.Key.cmd,
            pynput_keyboard.Key.cmd_l,
            pynput_keyboard.Key.cmd_r,
        ):
            try:
                kb.release(key)
            except Exception:
                pass

        time.sleep(0.03)
        modifier = (
            pynput_keyboard.Key.cmd
            if sys.platform == "darwin"
            else pynput_keyboard.Key.ctrl
        )
        with kb.pressed(modifier):
            kb.press("c")
            kb.release("c")
        return True
    except Exception as exc:
        logger.debug("Could not synthesize copy shortcut: %s", exc)
        return False


class _CopyShortcutSignals(QObject):
    done = pyqtSignal(bool)


class _CopyShortcutWorker(QRunnable):
    """Run synthetic Ctrl+C / Cmd+C off the GUI thread."""

    def __init__(self) -> None:
        super().__init__()
        self.signals = _CopyShortcutSignals()
        self.setAutoDelete(True)

    def run(self) -> None:
        ok = _send_copy_shortcut_sync()
        self.signals.done.emit(ok)


class SelectionGrabber(QObject):
    """Non-blocking cross-OS helper that captures selected text from the active app."""

    captured = pyqtSignal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        copy_trigger: Callable[[], None] | None = None,
        poll_interval_ms: int = 25,
        timeout_ms: int = 260,
        initial_previous_clipboard: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._copy_trigger = copy_trigger
        self._poll_interval_ms = max(10, int(poll_interval_ms))
        self._timeout_ms = max(50, int(timeout_ms))
        self._initial_previous_clipboard = initial_previous_clipboard
        self._previous_clipboard: str | None = None
        self._elapsed_ms = 0
        self._active = False
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self._poll_interval_ms)
        self._poll_timer.timeout.connect(self._on_poll)

    def cancel(self) -> str | None:
        """Abort an active selection grab without emitting ``captured`` and return saved clipboard."""
        self._poll_timer.stop()
        self._active = False
        prev = self._previous_clipboard
        self._previous_clipboard = None
        if prev is None:
            prev = self._initial_previous_clipboard
        self._initial_previous_clipboard = None
        return prev

    def grab(self) -> None:
        """Start capturing selected text and emit ``captured(text)`` when done."""
        if self._active:
            return

        clipboard = QApplication.clipboard()
        if clipboard is None:
            self.captured.emit("")
            return

        # On Linux X11, check the primary X11 selection buffer first (instant & non-intrusive).
        if (
            self._copy_trigger is None
            and sys.platform.startswith("linux")
            and clipboard.supportsSelection()
        ):
            primary = clipboard.text(QClipboard.Mode.Selection).strip()
            if primary:
                self.captured.emit(primary)
                return

        self._active = True
        self._elapsed_ms = 0
        if self._initial_previous_clipboard is not None:
            self._previous_clipboard = self._initial_previous_clipboard
            self._initial_previous_clipboard = None
        else:
            self._previous_clipboard = clipboard.text(QClipboard.Mode.Clipboard)
        clipboard.clear(QClipboard.Mode.Clipboard)

        if self._copy_trigger is not None:
            self._copy_trigger()
            self._poll_timer.start()
            return

        worker = _CopyShortcutWorker()
        worker.signals.done.connect(self._on_copy_dispatched)
        QThreadPool.globalInstance().start(worker)

    def _on_copy_dispatched(self, ok: bool) -> None:
        if not self._active:
            return
        if not ok:
            self._finish("")
            return
        self._poll_timer.start()

    def _on_poll(self) -> None:
        if not self._active:
            self._poll_timer.stop()
            return

        clipboard = QApplication.clipboard()
        text = clipboard.text(QClipboard.Mode.Clipboard) if clipboard is not None else ""
        if text.strip():
            self._finish(text.strip())
            return

        self._elapsed_ms += self._poll_interval_ms
        if self._elapsed_ms >= self._timeout_ms:
            self._finish("")

    def _finish(self, captured_text: str) -> None:
        self._poll_timer.stop()
        self._active = False

        clipboard = QApplication.clipboard()
        prev = self._previous_clipboard
        self._previous_clipboard = None
        self._initial_previous_clipboard = None
        if clipboard is not None and prev is not None:
            try:
                if prev != "":
                    clipboard.setText(prev, QClipboard.Mode.Clipboard)
                else:
                    clipboard.clear(QClipboard.Mode.Clipboard)
            except Exception:
                logger.debug("Could not restore previous clipboard text", exc_info=True)

        self.captured.emit(captured_text)
