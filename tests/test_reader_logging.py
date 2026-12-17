"""Tests for structured Reader logging, privacy sanitization, rate limiting, and crash diagnostics."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pymupdf
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme

from screen_translate import logging_setup
from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.reader import ReaderLogger, sanitize_error
from screen_translate.logging_setup import logger
from screen_translate.ui.controller import AppController
from screen_translate.ui.pages.reader_page import ReaderPage


def _sample_pdf(path: Path, text: str = "Sample paragraph line.") -> Path:
    doc = pymupdf.open()
    for page_idx in range(2):
        page = doc.new_page()
        page.insert_text((72, 90), f"Page {page_idx + 1}\n{text}", fontsize=12)
    doc.save(str(path))
    doc.close()
    return path


def _capture_loguru(records: list[str]) -> int:
    def sink(msg: object) -> None:
        records.append(str(msg))

    return logger.add(sink, level="DEBUG", format="{level.name} {extra[logger_name]} {message}")


def test_reader_logger_rate_limiting_and_sanitization() -> None:
    records: list[str] = []
    sink_id = _capture_loguru(records)
    try:
        rlog = ReaderLogger("ab12")
        emitted = 0
        for _ in range(50):
            if rlog.log_throttled("scroll", 60.0, "DEBUG", "Reader", "scroll unit=1"):
                emitted += 1
        assert emitted == 1
        # Next call after resetting timestamp should include suppressed=49
        rlog._throttle_state["scroll"] = (rlog._throttle_state["scroll"][0] - 61.0, 49)
        assert rlog.log_throttled("scroll", 60.0, "DEBUG", "Reader", "scroll unit=2")
        assert any("suppressed=49" in line for line in records)

        assert sanitize_error(ValueError("secret user query inside exception")) == "ValueError"
        assert "secret" not in sanitize_error("secret string")
    finally:
        logger.remove(sink_id)


def test_reader_window_logging_render_failure_cancelled_search_multi_book_and_privacy(
    app: QApplication, monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    old_theme = Theme.DARK
    setTheme(Theme.DARK, save=False)

    s = SettingsManager()
    ctrl = AppController(s)
    mock_backend = Mock()
    mock_backend.name = "MockTranslator"
    mock_backend.translate.side_effect = lambda txt, _s, _d: "\n".join(
        ln if ln.startswith("[[[ST_BLK_") else ("SECRET_TRANSLATION_664" if ln else "")
        for ln in txt.splitlines()
    )
    ctrl._backends = {"MockTranslator": mock_backend}
    ctrl._active_backend_name = "MockTranslator"

    records: list[str] = []
    sink_id = _capture_loguru(records)

    page = ReaderPage(ctrl)
    pdf1 = _sample_pdf(tmp_path / "SECRET_BOOK_TITLE_991.pdf", text="SECRET_BODY_TEXT_882")
    pdf2 = _sample_pdf(tmp_path / "SECOND_BOOK.pdf", text="Another sample body text.")
    book1, book2 = page.import_paths([pdf1, pdf2], storage_mode="copy")

    win1 = page.open_book(book1.id)
    win2 = page.open_book(book2.id)
    assert win1 is not None and win2 is not None
    assert win1._rlog.session_id != win2._rlog.session_id

    try:
        win1.show()
        win2.show()
        app.processEvents()

        # 1. Mocked render failure in _VirtualPdfView
        def boom_worker(*_args: object) -> None:
            raise RuntimeError("SECRET_EXC_MSG_333")

        win1.pdf_canvas_scroll._render_worker_fn = boom_worker
        win1.pdf_canvas_scroll._schedule_page_render(0, 420)
        from PyQt6.QtCore import QThreadPool

        assert QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()

        # 2. Rapid superseded/cancelled search
        win1.search_edit.setText("SECRET_SEARCH_QUERY_773_A")
        win1._run_search()
        win1.search_edit.setText("SECRET_SEARCH_QUERY_773_B")
        win1._run_search()
        assert QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()

        # 3. Trigger translation, highlight, note, diagnostics
        win1._apply_view_mode("side_by_side")
        win1.translate_page_btn.click()
        assert QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()

        win1._on_highlight_requested("yellow", 0, 0, 0, 10, "SECRET_HIGHLIGHT_444")
        win1._add_note_with_quote("SECRET_NOTE_555", 0)
        diag = win1.copy_diagnostics_to_clipboard()
        app.processEvents()

        # Verify correlation & boundedness
        s1 = f"session={win1._rlog.session_id}"
        s2 = f"session={win2._rlog.session_id}"
        s1_lines = [line for line in records if s1 in line]
        s2_lines = [line for line in records if s2 in line]
        assert s1_lines and s2_lines
        assert any("ERROR Reader.Render" in line and "RuntimeError" in line for line in s1_lines)
        assert any("Reader.Search" in line and "cancelled" in line for line in s1_lines)
        assert any("Reader.Search" in line and "complete" in line for line in s1_lines)

        # Verify sensitive sentinels never appear in logs or diagnostics
        joined_logs = "\n".join(records)
        sentinels = (
            "SECRET_BOOK_TITLE_991",
            "SECRET_BODY_TEXT_882",
            "SECRET_SEARCH_QUERY_773",
            "SECRET_TRANSLATION_664",
            "SECRET_NOTE_555",
            "SECRET_HIGHLIGHT_444",
            "SECRET_EXC_MSG_333",
        )
        for secret in sentinels:
            assert secret not in joined_logs
            assert secret not in diag
        assert str(tmp_path) not in joined_logs
        assert str(tmp_path) not in diag
        assert "Screen Translate Reader Diagnostics" in diag
    finally:
        logger.remove(sink_id)
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


def test_crash_handler_subprocess_survives_log_rotation(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    script = "\n".join(
        [
            "import ctypes, os, signal, sys",
            "from screen_translate import logging_setup",
            "if sys.platform == 'win32':",
            "    ctypes.windll.kernel32.SetErrorMode(0x0003)",
            f"log_dir = {str(log_dir)!r}",
            "logging_setup.setup_logging(level='DEBUG', keep_log=True, log_directory=log_dir, enable_faulthandler=True)",
            "logging_setup.reconfigure_file_logging(keep_log=True, log_directory=log_dir)",
            "signal.raise_signal(signal.SIGABRT)",
        ]
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
    assert proc.returncode != 0
    crash_file = log_dir / logging_setup.CRASH_LOG_NAME
    assert crash_file.is_file()
    content = crash_file.read_text(encoding="utf-8", errors="replace")
    assert "Fatal Python error" in content or "Current thread" in content


def test_exception_hook_logs_sanitized_traceback(monkeypatch, tmp_path: Path) -> None:
    records: list[str] = []
    sink_id = _capture_loguru(records)
    orig_hook = sys.excepthook
    try:
        monkeypatch.setattr(logging_setup, "_hooks_installed", False)
        monkeypatch.setattr(sys, "excepthook", lambda *_args: None)
        logging_setup.install_exception_hooks()
        try:
            raise ValueError("SECRET_HOOK_PAYLOAD_123")
        except ValueError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)
        joined = "\n".join(records)
        assert "Uncaught exception: ValueError" in joined
        assert "SECRET_HOOK_PAYLOAD_123" not in joined
    finally:
        sys.excepthook = orig_hook
        monkeypatch.setattr(logging_setup, "_hooks_installed", False)
        logger.remove(sink_id)
