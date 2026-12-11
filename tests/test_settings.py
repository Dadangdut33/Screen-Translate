"""Tests for SettingsManager - get/set/restore and type coercion."""

from __future__ import annotations

import os
import tempfile

import pytest

from screen_translate.config.settings import SettingsManager


@pytest.fixture()
def tmp_settings(monkeypatch: pytest.MonkeyPatch) -> SettingsManager:
    """Return a SettingsManager pointing at a temporary INI file."""
    from screen_translate.config import settings as _settings_mod

    with tempfile.NamedTemporaryFile(suffix=".ini", delete=False) as f:
        tmp_path = f.name

    monkeypatch.setattr(_settings_mod, "SETTINGS_PATH", tmp_path)

    from screen_translate.config.settings import SettingsManager

    mgr = SettingsManager()
    yield mgr
    os.unlink(tmp_path)


def test_window_size_defaults_override_generic_widget_fallback(tmp_settings: SettingsManager) -> None:
    """General settings must not present minimum/zero dimensions on a fresh install."""
    assert tmp_settings.get("main_window_initial_width", 0) == 950
    assert tmp_settings.get("main_window_initial_height", 0) == 600
    tmp_settings.set("main_window_initial_width", "bad value")
    assert tmp_settings.get("main_window_initial_width", 0) == 950


def test_get_default(tmp_settings: SettingsManager) -> None:
    """A fresh store returns the DEFAULTS value for known keys."""
    from screen_translate.config.settings import DEFAULTS

    for key, expected in DEFAULTS.items():
        result = tmp_settings.get(key)
        # Type must match (bool preserved as bool, not string)
        if isinstance(expected, bool):
            assert isinstance(result, bool), f"{key}: expected bool, got {type(result)}"
        elif isinstance(expected, int):
            assert isinstance(result, int), f"{key}: expected int, got {type(result)}"


def test_set_and_get(tmp_settings: SettingsManager) -> None:
    """Values written with set() are retrievable with get()."""
    tmp_settings.set("sourceLang", "French")
    assert tmp_settings.get("sourceLang") == "French"


def test_bool_coercion(tmp_settings: SettingsManager) -> None:
    """Boolean values survive a round-trip through QSettings string storage."""
    tmp_settings.set("keep_image", True)
    assert tmp_settings.get("keep_image") is True

    tmp_settings.set("keep_image", False)
    assert tmp_settings.get("keep_image") is False


def test_restore_defaults(tmp_settings: SettingsManager) -> None:
    """restore_defaults() resets all keys to their default values."""
    tmp_settings.set("sourceLang", "Klingon")
    tmp_settings.restore_defaults()
    assert tmp_settings.get("sourceLang") == "auto"


def test_setup_logging_handles_windowed_none_streams(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """PyInstaller --windowed builds set sys.stdout/stderr to None; setup_logging must not crash."""
    import sys

    from screen_translate import logging_setup

    log_file = tmp_path / "screen_translate.log"
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(logging_setup, "get_log_path", lambda: log_file)

    try:
        logging_setup.setup_logging(keep_log=False)
        logging_setup.setup_logging(keep_log=True)
        logging_setup.logger.info("windowed log check")
        logging_setup.logger.complete()
        assert log_file.is_file()
    finally:
        logging_setup.logger.remove()


def test_logging_live_level_filtering_and_third_party_toggle(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing runtime log level filters active sinks dynamically without KeyError."""
    import logging

    from screen_translate import logging_setup

    log_file = tmp_path / "live_filter.log"
    monkeypatch.setattr(logging_setup, "get_log_path", lambda: log_file)
    stdlib_logger = logging.getLogger("screen_translate.test.live_filter")

    try:
        logging_setup.setup_logging(level="INFO", keep_log=True, suppress_third_party=True)
        stdlib_logger.debug("debug hidden at info")
        stdlib_logger.info("stdlib info visible")
        logging_setup.logger.info("loguru info visible")
        logging_setup.logger.complete()

        content = log_file.read_text(encoding="utf-8")
        assert "debug hidden at info" not in content
        assert "stdlib info visible" in content
        assert "screen_translate: loguru info visible" in content

        logging_setup.set_log_level("DEBUG")
        stdlib_logger.debug("debug visible after switch")
        logging_setup.logger.complete()
        content = log_file.read_text(encoding="utf-8")
        assert "debug visible after switch" in content

        logging_setup.set_log_level("WARNING")
        stdlib_logger.info("info hidden at warning")
        stdlib_logger.warning("warning visible")
        logging_setup.logger.complete()
        content = log_file.read_text(encoding="utf-8")
        assert "info hidden at warning" not in content
        assert "warning visible" in content

        assert logging.getLogger("urllib3").level == logging.WARNING
        logging_setup.set_suppress_third_party(False)
        assert logging.getLogger("urllib3").level == logging.NOTSET
    finally:
        logging_setup.set_log_level("INFO")
        logging_setup.logger.remove()


def test_default_log_level_is_info_and_terminal_log_page_detach_sync(
    tmp_settings: SettingsManager, app
) -> None:
    """Default log level is INFO and LogPage renders color HTML and syncs DetachedLogWindow."""
    from types import SimpleNamespace

    from qfluentwidgets import Theme, setTheme

    from screen_translate.config.settings import DEFAULTS
    from screen_translate.ui.pages.log_page import LogPage, format_log_entry_html

    assert DEFAULTS["log_level"] == "INFO"
    assert tmp_settings.get("log_level") == "INFO"

    dark_html = format_log_entry_html("12:00:00", "ERROR", "ocr", "bad <tag>\nline2", dark=True)
    light_html = format_log_entry_html("12:00:00", "INFO", "ocr", "ok", dark=False)
    assert "#f85149" in dark_html
    assert "bad &lt;tag&gt;<br/>line2" in dark_html
    assert "#0969da" in light_html

    page = LogPage(SimpleNamespace(settings=tmp_settings))
    try:
        assert page._cb_level.currentText() == "INFO"
        page._append_log_entry("12:01:02", "WARNING", "app", "sample warning")
        assert "sample warning" in page._log_view.toPlainText()

        page.open_detached_window()
        detached = page._detached_window
        assert detached is not None
        assert detached.isVisible()
        assert "sample warning" in detached._log_view.toPlainText()

        page._append_log_entry("12:01:03", "ERROR", "app", "live error")
        assert "live error" in detached._log_view.toPlainText()

        setTheme(Theme.LIGHT)
        page._on_theme_changed()
        assert "#f6f8fa" in page._log_view.styleSheet()
        assert "#f6f8fa" in detached._log_view.styleSheet()

        page.clear_logs()
        assert page._log_view.toPlainText() == ""
        assert detached._log_view.toPlainText() == ""
    finally:
        setTheme(Theme.DARK)
        page.close_detached()
        page.close()
        page.deleteLater()
        app.processEvents()


def test_language_code_formatting_default_and_name_sorting(
    tmp_settings: SettingsManager, app
) -> None:
    """Language lists default to showing [CODE] prefixes while sorting by language name."""
    from screen_translate.config.settings import DEFAULTS
    from screen_translate.ui.pages.main_window import (
        format_language_label,
        sort_language_codes,
    )

    assert DEFAULTS["show_source_language_codes"] is True
    assert tmp_settings.get("show_source_language_codes") is True

    assert format_language_label("de", prefix_code=True) == "[DE] German"
    assert format_language_label("zh-CN", prefix_code=True) == "[ZH-CN] Chinese (Simplified)"
    assert format_language_label("de", prefix_code=False) == "German"

    ordered = sort_language_codes(["de", "es", "auto", "ja", "fr"])
    # Must sort by language name (French, German, Japanese, Spanish), not by code (de, es, fr, ja)
    assert ordered == ["auto", "fr", "de", "ja", "es"]


def test_custom_log_directory_and_open_button(
    tmp_settings: SettingsManager, tmp_path, app
) -> None:
    """Custom log_directory resolves and reconfigures file logging without dropping UI sinks."""
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QLineEdit, QPushButton

    from screen_translate import logging_setup
    from screen_translate.config.settings import resolve_log_directory, resolve_settings_directory
    from screen_translate.ui.pages.settings.general import build_general_page

    # Default follows settings directory / logs
    assert resolve_log_directory() == resolve_settings_directory() / "logs"

    custom_dir = tmp_path / "custom_logs"
    captured_ui: list[str] = []
    ui_sink_id = logging_setup.logger.add(lambda msg: captured_ui.append(str(msg)), level="INFO")
    try:
        tmp_settings.set("log_directory", str(custom_dir))
        assert resolve_log_directory() == custom_dir

        log_path = logging_setup.reconfigure_file_logging(
            keep_log=True,
            max_log_rotation=3,
            log_directory=str(custom_dir),
        )
        assert log_path == custom_dir / logging_setup.LOG_FILE_TEMPLATE
        logging_setup.logger.info("custom log folder check")
        logging_setup.logger.complete()

        dated_logs = list(custom_dir.glob("screen_translate_*.log"))
        assert len(dated_logs) == 1
        assert "custom log folder check" in dated_logs[0].read_text(encoding="utf-8")
        assert any("custom log folder check" in line for line in captured_ui)

        # General settings exposes Log directory editor + Open button
        dialog = SimpleNamespace(s=tmp_settings, controller=None)
        general_page = build_general_page(dialog)
        try:
            ed_log = general_page.findChild(QLineEdit, "log_directory_edit")
            btn_open = general_page.findChild(QPushButton, "btn_open_log_folder")
            assert ed_log is not None and ed_log.text() == str(custom_dir)
            assert btn_open is not None and btn_open.isEnabled()
        finally:
            general_page.close()
            general_page.deleteLater()
            app.processEvents()
    finally:
        tmp_settings.set("log_directory", "")
        logging_setup.reconfigure_file_logging(keep_log=False)
        try:
            logging_setup.logger.remove(ui_sink_id)
        except ValueError:
            pass


def test_show_language_flags_default_and_renderer(app) -> None:
    """Language flags default to True and render valid crisp QIcons across scripts/regions."""
    from screen_translate.config.settings import DEFAULTS
    from screen_translate.ui.widgets.language_flags import language_country_code, language_flag_icon

    assert DEFAULTS["show_language_flags"] is True
    assert language_country_code("auto") == "AUTO"
    assert language_country_code("en-GB") == "GB"
    assert language_country_code("zh-TW") == "TW"

    for code in ("auto", "ja", "en-GB", "de", "ace"):
        icon = language_flag_icon(code)
        assert not icon.isNull()


def test_suggestion_combo_searches_by_code_even_without_code_prefix(app) -> None:
    """Typing a language code still filters and commits when [CODE] prefixes are hidden."""
    from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox

    cb = SuggestionComboBox()
    try:
        cb.addItem("German", userData="de")
        cb.addItem("Spanish", userData="es")
        cb.addItem("Chinese (Simplified)", userData="zh-CN")
        cb.addItem("Japanese", userData="ja")
        cb.refresh_completer()

        comp = cb.completer()
        assert comp is not None

        comp.setCompletionPrefix("de")
        matches_de = [comp.completionModel().index(r, 0).data() for r in range(comp.completionModel().rowCount())]
        assert matches_de == ["German"]

        comp.setCompletionPrefix("zh-cn")
        matches_zh = [comp.completionModel().index(r, 0).data() for r in range(comp.completionModel().rowCount())]
        assert matches_zh == ["Chinese (Simplified)"]

        # Exact code matches Spanish on Return even though "es" also appears in "Chinese"
        cb.setText("es")
        cb._onReturnPressed()
        assert cb.currentData() == "es"
        assert cb.currentText() == "Spanish"
    finally:
        cb.close()
        cb.deleteLater()
        app.processEvents()


def test_suggestion_combo_compact_mode_displays_code_flag_and_searches_full_labels(app) -> None:
    """Compact mode renders short uppercase codes + flag while preserving full-label dropdown & search."""
    from screen_translate.ui.widgets.language_flags import language_flag_icon
    from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox

    cb = SuggestionComboBox()
    try:
        cb.addItem("[EN] English", icon=language_flag_icon("en"), userData="en")
        cb.addItem("[JA] Japanese", icon=language_flag_icon("ja"), userData="ja")
        cb.addItem("[ZH-CN] Chinese (Simplified)", icon=language_flag_icon("zh-CN"), userData="zh-CN")
        cb.refresh_completer()

        cb.set_compact_mode(True)
        cb.setCurrentIndex(1)
        cb.show()
        app.processEvents()

        assert cb.is_compact_mode() is True
        assert cb.text() == "JA"
        assert cb.currentData() == "ja"
        assert cb.itemText(1) == "[JA] Japanese"
        assert cb._leading_icon_label.isVisible() is True

        # Searching by full language name or code resolves cleanly and snaps back to uppercase code
        comp = cb.completer()
        assert comp is not None
        comp.setCompletionPrefix("english")
        assert [comp.completionModel().index(r, 0).data() for r in range(comp.completionModel().rowCount())] == [
            "[EN] English"
        ]

        cb.setText("english")
        cb._onReturnPressed()
        assert cb.currentData() == "en"
        assert cb.text() == "EN"

        cb.setText("zh-cn")
        cb._onReturnPressed()
        assert cb.currentData() == "zh-CN"
        assert cb.text() == "ZH-CN"

        # Disabling compact mode restores full formatted label and hides the leading flag overlay
        cb.set_compact_mode(False)
        app.processEvents()
        assert cb.is_compact_mode() is False
        assert cb.text() == "[ZH-CN] Chinese (Simplified)"
        assert cb._leading_icon_label.isVisible() is False
    finally:
        cb.close()
        cb.deleteLater()
        app.processEvents()
