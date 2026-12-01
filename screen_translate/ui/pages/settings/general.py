"""General settings page."""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import PushButton

from screen_translate.ui.widgets import (
    SettingsCardGroup,
    WidgetSettingCard,
    load_qta_icon,
    make_row_widget,
    make_switch_setting_card,
)

from .common import bind_combo, bind_line, bind_spin, confirm_reset_defaults


def build_general_page(dialog: Any) -> QWidget:
    """Build the General settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(12)

    grp_app = SettingsCardGroup("App Behavior", w)
    grp_app.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.update"),
            title="Check for updates on startup",
            content="Look for newer app releases when Screen Translate launches.",
            checked=bool(dialog.s.get("checkUpdateOnStart", False)),
            on_changed=lambda value: dialog.s.set("checkUpdateOnStart", value),
            parent=grp_app,
        )
    )
    redo_onboarding = PushButton("Redo onboarding…")
    redo_onboarding.setObjectName("btn_redo_onboarding_general")
    redo_onboarding.setIcon(load_qta_icon("mdi6.rocket-launch-outline"))
    redo_onboarding.clicked.connect(
        lambda: dialog.controller.reopen_onboarding(reset_completed=True)
    )
    grp_app.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.rocket-launch-outline"),
            "Setup & onboarding wizard",
            "Reopen the guided setup wizard to pick an OCR engine and configure keybinds.",
            redo_onboarding,
            grp_app,
        )
    )
    reset_size = PushButton("Use initial size now")

    def apply_initial_size() -> None:
        if not confirm_reset_defaults(
            w,
            "Reset Remembered Window Size?",
            "Clear the saved window size and apply your configured initial width and height?",
        ):
            return
        window = dialog.controller.main_window
        if window is not None:
            window.showNormal()
        dialog.s.set("main_window_size", "")
        if window is not None:
            window._apply_initial_size()

    reset_size.clicked.connect(apply_initial_size)
    grp_app.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.resize"),
            "Reset remembered size",
            "Clear the saved size and apply your initial width and height.",
            reset_size,
            grp_app,
        )
    )
    grp_app.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.aspect-ratio"),
            "Initial main window size",
            "Choose the default width and height used when no saved size is restored.",
            make_row_widget(
                bind_spin("main_window_initial_width", dialog.s, 700, 4000),
                bind_spin("main_window_initial_height", dialog.s, 300, 3000),
                stretch_first=False,
            ),
            grp_app,
            stretch=1,
        )
    )
    grp_app.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.content-save-cog-outline"),
            title="Save main window size",
            content="Remember the last main window size and restore it on next launch.",
            checked=bool(dialog.s.get("save_main_window_size", True)),
            on_changed=lambda value: dialog.s.set("save_main_window_size", value),
            parent=grp_app,
        )
    )
    grp_app.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.identifier"),
            title="Show source language codes",
            content="Prefix the source-language list with codes like [EN] or [JA].",
            checked=bool(dialog.s.get("show_source_language_codes", False)),
            on_changed=lambda value: (
                dialog.s.set("show_source_language_codes", value),
                dialog.controller.main_window._refresh_lang_combos()
                if getattr(dialog.controller, "main_window", None) is not None
                else None
            ),
            parent=grp_app,
        )
    )
    vl.addWidget(grp_app)

    grp_clipboard = SettingsCardGroup("Clipboard and History", w)
    grp_clipboard.addSettingCards(
        [
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.content-copy"),
                title="Auto-copy captured text",
                content="Copy OCR text to the clipboard right after capture.",
                checked=bool(dialog.s.get("auto_copy_captured", False)),
                on_changed=lambda value: dialog.s.set("auto_copy_captured", value),
                parent=grp_clipboard,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.translate"),
                title="Auto-copy translated text",
                content="Copy the translation result to the clipboard automatically.",
                checked=bool(dialog.s.get("auto_copy_translated", False)),
                on_changed=lambda value: dialog.s.set("auto_copy_translated", value),
                parent=grp_clipboard,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.history"),
                title="Save translation history",
                content="Keep past OCR and translation results for later review.",
                checked=bool(dialog.s.get("save_history", False)),
                on_changed=lambda value: dialog.s.set("save_history", value),
                parent=grp_clipboard,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.bell-off-outline"),
                title="Suppress no-text alert",
                content="Hide the warning when OCR does not detect any text.",
                checked=bool(dialog.s.get("supress_no_text_alert", False)),
                on_changed=lambda value: dialog.s.set("supress_no_text_alert", value),
                parent=grp_clipboard,
            ),
        ]
    )
    vl.addWidget(grp_clipboard)

    grp_text = SettingsCardGroup("Text Processing", w)
    grp_text.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.wrap"),
            title="Enable newline replacement",
            content="Replace line breaks in OCR text before translation.",
            checked=bool(dialog.s.get("replaceNewLine", False)),
            on_changed=lambda value: dialog.s.set("replaceNewLine", value),
            parent=grp_text,
        )
    )
    grp_text.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.format-line-spacing"),
            "Replace newlines with",
            "Choose the text inserted where line breaks are removed.",
            bind_line("replaceNewLineWith", dialog.s, "e.g.  (space)"),
            grp_text,
        )
    )
    vl.addWidget(grp_text)

    grp_logging = SettingsCardGroup("Logging", w)
    grp_logging.addSettingCards(
        [
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.file-document-outline"),
                title="Write log file to disk",
                content="Store runtime logs so issues are easier to inspect later.",
                checked=bool(dialog.s.get("keep_log", False)),
                on_changed=lambda value: dialog.s.set("keep_log", value),
                parent=grp_logging,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.filter-minus-outline"),
                title="Suppress third-party loggers",
                content="Reduce noisy logs from external libraries.",
                checked=bool(dialog.s.get("suppress_third_party_loggers", False)),
                on_changed=lambda value: dialog.s.set(
                    "suppress_third_party_loggers", value
                ),
                parent=grp_logging,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.math-log"),
                "Log level",
                "Choose how verbose the app log should be.",
                bind_combo(
                    "log_level", ["DEBUG", "INFO", "WARNING", "ERROR"], dialog.s
                ),
                grp_logging,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.calendar-clock"),
                "Log rotation days",
                "Automatically remove old log files after this many days.",
                bind_spin("max_log_rotation_days", dialog.s, 1, 365),
                grp_logging,
            ),
        ]
    )
    vl.addWidget(grp_logging)
    vl.addStretch()
    return w
