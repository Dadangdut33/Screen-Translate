"""Exercise terminal shutdown in a separate Qt event loop without affecting pytest's signal handlers."""

import os
import subprocess
import sys
from pathlib import Path


def test_terminal_interrupt_quits_idle_app_once():
    subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_signals"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        timeout=20,
        check=True,
    )


if __name__ == "__main__":
    import signal
    import threading
    from unittest.mock import Mock

    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication

    from screen_translate.__main__ import _terminal_signals
    from screen_translate.ui.pages.main_window import MainWindow

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    window = Mock(_is_quitting=False)
    window._quit_app = lambda: MainWindow._quit_app(window)
    app.aboutToQuit.connect(window.controller.shutdown)
    previous = signal.getsignal(signal.SIGINT)

    def interrupt():
        signal.raise_signal(signal.SIGINT)
        signal.raise_signal(signal.SIGINT)

    with _terminal_signals(app):
        app._main_window = window
        threading.Timer(0.1, interrupt).start()
        QTimer.singleShot(4000, lambda: app.exit(1))
        assert app.exec() == 0

    window._tray.hide.assert_called_once()
    window._close_auxiliary_windows_for_quit.assert_called_once()
    window.close.assert_called_once()
    window.controller.shutdown.assert_called_once()
    assert signal.getsignal(signal.SIGINT) == previous
