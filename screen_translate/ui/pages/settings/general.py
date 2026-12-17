"""General settings page."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, Qt, QThreadPool, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QVBoxLayout, QWidget
from qfluentwidgets import InfoBar, InfoBarPosition, LineEdit, PushButton

from screen_translate.config.settings import (
    DEFAULT_SETTINGS_DIR,
    resolve_log_directory,
    resolve_saved_images_directory,
    resolve_settings_directory,
)
from screen_translate.core.os_integration import (
    desktop_entry_path,
    desktop_shortcut_path,
    install_desktop_entry,
    is_cli_install,
    is_desktop_entry_installed,
    is_desktop_shortcut_installed,
    is_run_at_startup_enabled,
    remove_desktop_entry,
    set_run_at_startup,
)
from screen_translate.core.windows_admin import is_running_as_admin, launch_as_admin
from screen_translate.logging_setup import (
    reconfigure_file_logging,
    set_log_level,
    set_suppress_third_party,
)
from screen_translate.ui.pages.settings.translation_sections.shared import (
    confirm_directory_move,
    directory_has_content,
    move_directory_contents,
    paths_equivalent,
)
from screen_translate.ui.widgets import (
    ChangelogDialog,
    SettingsCardGroup,
    WidgetSettingCard,
    load_qta_icon,
    make_row_widget,
    make_switch_setting_card,
)

from .common import Debouncer, bind_combo_with_callback, bind_line, bind_spin, confirm_reset_defaults


class _StartupResult(QObject):
    completed = pyqtSignal(str)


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
    grp_app.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.bell-ring-outline"),
            title="Notify when minimized to tray",
            content="Show a tray notification when closing the window keeps Screen Translate running in the background.",
            checked=bool(dialog.s.get("notify_on_minimize_to_tray", True)),
            on_changed=lambda value: dialog.s.set("notify_on_minimize_to_tray", value),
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
    view_changelog = PushButton("View Changelog…")
    view_changelog.setObjectName("btn_view_changelog_general")
    view_changelog.setIcon(load_qta_icon("mdi6.text-box-outline"))
    view_changelog.clicked.connect(
        lambda: ChangelogDialog(w.window(), updated_mode=False).exec()
    )
    grp_app.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.text-box-outline"),
            "Changelog",
            "View recent release notes and version history from Changelog.txt.",
            view_changelog,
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
        dialog.s.set("main_window_state", "normal")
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
            content="Restore the main window size and its maximized or full-screen state on launch.",
            checked=bool(dialog.s.get("save_main_window_size", True)),
            on_changed=lambda value: dialog.s.set("save_main_window_size", value),
            parent=grp_app,
        )
    )
    def _refresh_all_language_dropdowns() -> None:
        mw = getattr(dialog.controller, "main_window", None)
        if mw is not None and hasattr(mw, "_refresh_lang_combos"):
            mw._refresh_lang_combos()
        if mw is not None and hasattr(mw, "refresh_reader_languages"):
            mw.refresh_reader_languages()
        cap_win = getattr(dialog.controller, "capture_window", None)
        if cap_win is not None and hasattr(cap_win, "_populate_languages_for_current_engine"):
            cap_win._populate_languages_for_current_engine()
        qt_popup = getattr(dialog.controller, "quick_translate_popup", None)
        if qt_popup is not None and hasattr(qt_popup, "_refresh_engines_and_languages"):
            qt_popup._refresh_engines_and_languages()
        dict_popup = getattr(dialog.controller, "dictionary_popup", None)
        if dict_popup is not None:
            if hasattr(dict_popup, "_populate_lookup_languages"):
                dict_popup._populate_lookup_languages(
                    str(getattr(dict_popup, "_current_lang", "auto") or "auto")
                )
            if hasattr(dict_popup, "_populate_translate_languages"):
                dict_popup._populate_translate_languages()

    def _on_show_source_codes_changed(value: bool) -> None:
        dialog.s.set("show_source_language_codes", value)
        _refresh_all_language_dropdowns()

    def _on_show_language_flags_changed(value: bool) -> None:
        dialog.s.set("show_language_flags", value)
        _refresh_all_language_dropdowns()

    grp_app.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.identifier"),
            title="Show language codes",
            content="Prefix language lists with codes like [EN] or [JA].",
            checked=bool(dialog.s.get("show_source_language_codes", True)),
            on_changed=_on_show_source_codes_changed,
            parent=grp_app,
        )
    )
    grp_app.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.flag-outline"),
            title="Show language flags",
            content="Display country/region flag icons beside language entries.",
            checked=bool(dialog.s.get("show_language_flags", True)),
            on_changed=_on_show_language_flags_changed,
            parent=grp_app,
        )
    )
    vl.addWidget(grp_app)

    windows = sys.platform == "win32"
    elevated = windows and is_running_as_admin()
    if windows:
        admin = SettingsCardGroup("Administrator mode", w)
        restart = PushButton("Restart as administrator", admin)
        restart.setEnabled(not elevated)

        def restart_elevated() -> None:
            window = dialog.controller.main_window
            if window is not None and launch_as_admin(wait_for_pid=os.getpid()):
                window._quit_app()
            else:
                InfoBar.warning("Restart cancelled", "Screen Translate is still running.", parent=w.window())

        restart.clicked.connect(restart_elevated)
        admin.addSettingCard(WidgetSettingCard(
            load_qta_icon("mdi6.shield-account-outline"),
            "Running as administrator" if elevated else "Running as standard user",
            "Administrator mode can help shortcuts work while an elevated Windows app has focus.",
            restart,
            parent=admin,
        ))
        always = make_switch_setting_card(
            icon=load_qta_icon("mdi6.shield-key-outline"),
            title="Always request administrator mode",
            content="Windows asks for permission at launch. Change this setting while running as administrator.",
            checked=bool(dialog.s.get("windows_always_run_as_admin", False)),
            on_changed=lambda enabled: dialog.s.set("windows_always_run_as_admin", enabled),
            parent=admin,
        )
        always.setEnabled(elevated)
        admin.addSettingCard(always)
        admin.addSettingCard(make_switch_setting_card(
            icon=load_qta_icon("mdi6.bell-outline"),
            title="Warn when an elevated app is active",
            content="Show a tray notification when Windows may block your shortcuts.",
            checked=bool(dialog.s.get("windows_warn_elevated_apps", True)),
            on_changed=lambda enabled: dialog.s.set("windows_warn_elevated_apps", enabled),
            parent=admin,
        ))
        vl.addWidget(admin)

    # ── System Integration (Startup, Background Launch, Desktop Entry) ──
    grp_sys = SettingsCardGroup("System Integration", w)

    startup_admin = bool(windows and dialog.s.get("windows_elevated_startup", False))
    startup_enabled = startup_admin or bool(dialog.s.get("run_at_startup", False)) or is_run_at_startup_enabled()
    startup_background = bool(dialog.s.get("start_in_background", False))
    startup_result = _StartupResult(w)

    def sync_startup_cards(*, busy: bool = False) -> None:
        editable = not busy and (elevated or not startup_admin)
        for card, checked, enabled in (
            (startup_card, startup_enabled, editable),
            (start_bg_card, startup_background, editable and startup_enabled),
            (admin_startup_card, startup_admin, not busy and elevated and startup_enabled),
        ):
            if card is not None:
                card.blockSignals(True)
                card.setChecked(checked)
                card.setEnabled(enabled)
                card.blockSignals(False)

    def update_startup(enabled: bool, background: bool, admin_mode: bool) -> None:
        nonlocal startup_enabled, startup_background, startup_admin
        update_task = startup_admin or admin_mode
        was_elevated = startup_admin
        startup_changed = startup_enabled != enabled or startup_admin != admin_mode

        def register() -> str:
            try:
                if update_task:
                    set_run_at_startup(enabled, start_in_background=background, elevated=admin_mode, was_elevated=was_elevated)
                else:
                    set_run_at_startup(enabled, start_in_background=background)
            except (OSError, subprocess.SubprocessError) as exc:
                return str(exc)
            return ""

        def finish(error: str) -> None:
            nonlocal startup_enabled, startup_background, startup_admin
            if not error:
                startup_enabled, startup_background, startup_admin = enabled, background, enabled and admin_mode
                dialog.s.set("run_at_startup", startup_enabled)
                dialog.s.set("start_in_background", startup_background)
                if windows:
                    dialog.s.set("windows_elevated_startup", startup_admin)
            sync_startup_cards()
            if error:
                InfoBar.error("Startup update failed", error, parent=w.window(), position=InfoBarPosition.TOP_RIGHT, duration=5000)
            elif startup_changed:
                if not enabled:
                    message = "Removed from OS startup."
                elif admin_mode:
                    message = "Screen Translate will launch as administrator at Windows sign-in."
                else:
                    message = "Screen Translate will launch at OS login."
                InfoBar.success("Startup updated", message, parent=w.window(), position=InfoBarPosition.TOP_RIGHT, duration=2500)

        if update_task:
            sync_startup_cards(busy=True)

            def done(error: str) -> None:
                startup_result.completed.disconnect(done)
                finish(error)

            startup_result.completed.connect(done, Qt.ConnectionType.QueuedConnection)
            pool = QThreadPool.globalInstance()
            assert pool is not None
            pool.start(lambda: startup_result.completed.emit(register()))
        else:
            finish(register())

    startup_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.power"),
        title="Run at system startup",
        content="Automatically launch Screen Translate when you log into your computer.",
        checked=startup_enabled,
        on_changed=lambda enabled: update_startup(enabled, startup_background, startup_admin and enabled),
        parent=grp_sys,
    )
    grp_sys.addSettingCard(startup_card)
    start_bg_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.tray-arrow-down"),
        title="Start in background on system startup",
        content=(
            "When 'Run at system startup' is enabled, launch silently in the system tray "
            "at OS login without opening the main window."
        ),
        checked=startup_background,
        on_changed=lambda background: update_startup(startup_enabled, background, startup_admin),
        parent=grp_sys,
    )
    grp_sys.addSettingCard(start_bg_card)
    admin_startup_card = None
    if windows:
        admin_startup_card = make_switch_setting_card(
            icon=load_qta_icon("mdi6.shield-account-outline"),
            title="Run as administrator at system startup",
            content="Launch elevated at Windows sign-in. Change this setting while running as administrator.",
            checked=startup_admin,
            on_changed=lambda enabled: update_startup(startup_enabled, startup_background, enabled),
            parent=grp_sys,
        )
        grp_sys.addSettingCard(admin_startup_card)
    sync_startup_cards()

    if is_cli_install():
        entry_installed = is_desktop_entry_installed()
        desktop_icon_card = None

        def _entry_description(installed: bool) -> str:
            if installed:
                return f"Enabled — app launcher installed at: {desktop_entry_path()}"
            return (
                "Add Screen Translate to your OS Start Menu / Applications launcher "
                "(available for CLI installs such as pipx, uv tool, or pip)."
            )

        def _on_desktop_integration_toggled(enabled: bool) -> None:
            try:
                if enabled:
                    want_icon = desktop_icon_card is not None and desktop_icon_card.isChecked()
                    path = install_desktop_entry(also_create_desktop_icon=want_icon)
                    desktop_entry_card.setContent(_entry_description(True))
                    if desktop_icon_card is not None:
                        desktop_icon_card.setEnabled(True)
                    InfoBar.success(
                        "Desktop integration enabled",
                        f"Created app launcher at:\n{path}",
                        parent=w.window(),
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=3000,
                    )
                else:
                    remove_desktop_entry()
                    desktop_entry_card.setContent(_entry_description(False))
                    if desktop_icon_card is not None:
                        desktop_icon_card.setChecked(False)
                        desktop_icon_card.setEnabled(False)
                    InfoBar.success(
                        "Desktop integration disabled",
                        "Removed the user-level application launcher.",
                        parent=w.window(),
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=2500,
                    )
            except Exception as exc:
                InfoBar.error(
                    "Desktop integration failed",
                    str(exc),
                    parent=w.window(),
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=4000,
                )

        desktop_entry_card = make_switch_setting_card(
            icon=load_qta_icon("mdi6.application-export"),
            title="Enable desktop integration",
            content=_entry_description(entry_installed),
            checked=entry_installed,
            on_changed=_on_desktop_integration_toggled,
            parent=grp_sys,
        )
        desktop_entry_card.setObjectName("card_desktop_integration")
        grp_sys.addSettingCard(desktop_entry_card)

        if desktop_shortcut_path() is not None:
            def _on_desktop_icon_toggled(enabled: bool) -> None:
                try:
                    if enabled:
                        install_desktop_entry(also_create_desktop_icon=True)
                    else:
                        shortcut = desktop_shortcut_path()
                        if shortcut is not None and shortcut.is_file():
                            shortcut.unlink(missing_ok=True)
                except Exception as exc:
                    InfoBar.error(
                        "Desktop shortcut failed",
                        str(exc),
                        parent=w.window(),
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=4000,
                    )

            desktop_icon_card = make_switch_setting_card(
                icon=load_qta_icon("mdi6.monitor-star"),
                title="Create Desktop shortcut icon",
                content="Also place a Screen Translate shortcut on your Desktop.",
                checked=is_desktop_shortcut_installed(),
                on_changed=_on_desktop_icon_toggled,
                parent=grp_sys,
            )
            desktop_icon_card.setEnabled(entry_installed)
            grp_sys.addSettingCard(desktop_icon_card)

    vl.addWidget(grp_sys)

    # ── Storage Locations (Settings Directory & Saved Images Directory) ──
    grp_storage = SettingsCardGroup("Storage Locations", w)

    ed_settings_dir = LineEdit(grp_storage)
    ed_settings_dir.setObjectName("settings_directory_edit")
    ed_settings_dir.setMinimumWidth(220)
    ed_settings_dir.setPlaceholderText(f"Default ({DEFAULT_SETTINGS_DIR})")
    btn_browse_settings = PushButton("Browse…", grp_storage)
    btn_open_settings = PushButton("Open", grp_storage)
    btn_reset_settings = PushButton("Reset", grp_storage)

    ed_images_dir = LineEdit(grp_storage)
    ed_images_dir.setObjectName("saved_images_directory_edit")
    ed_images_dir.setMinimumWidth(220)
    btn_browse_images = PushButton("Browse…", grp_storage)
    btn_open_images = PushButton("Open", grp_storage)
    btn_reset_images = PushButton("Reset", grp_storage)

    settings_dir_card = WidgetSettingCard(
        load_qta_icon("mdi6.folder-cog-outline"),
        "Settings directory",
        "",
        make_row_widget(ed_settings_dir, btn_browse_settings, btn_open_settings, btn_reset_settings),
        grp_storage,
    )
    images_dir_card = WidgetSettingCard(
        load_qta_icon("mdi6.folder-image"),
        "Saved images directory",
        "",
        make_row_widget(ed_images_dir, btn_browse_images, btn_open_images, btn_reset_images),
        grp_storage,
    )

    _storage_refresh_hooks: list[Any] = []

    def _refresh_storage_ui() -> None:
        cur_settings_dir = resolve_settings_directory()
        is_default_settings = paths_equivalent(cur_settings_dir, DEFAULT_SETTINGS_DIR)
        ed_settings_dir.blockSignals(True)
        ed_settings_dir.setText("" if is_default_settings else str(cur_settings_dir))
        ed_settings_dir.blockSignals(False)
        settings_dir_card.setContent(f"Current: {cur_settings_dir}")
        btn_reset_settings.setEnabled(not is_default_settings)

        custom_img_dir = str(dialog.s.get("saved_images_directory", "") or "").strip()
        resolved_img_dir = resolve_saved_images_directory(custom_img_dir)
        ed_images_dir.blockSignals(True)
        ed_images_dir.setText(custom_img_dir)
        ed_images_dir.setPlaceholderText(f"Follows settings directory ({cur_settings_dir / 'captured'})")
        ed_images_dir.blockSignals(False)
        images_dir_card.setContent(
            f"Current: {resolved_img_dir}"
            + ("" if custom_img_dir else " (follows settings directory)")
        )
        btn_reset_images.setEnabled(bool(custom_img_dir))

        about = getattr(dialog.controller, "about_page", None)
        if about is not None and hasattr(about, "refresh_info"):
            about.refresh_info()
        gallery = getattr(dialog.controller, "ocr_images_page", None)
        if gallery is not None and hasattr(gallery, "refresh_gallery"):
            gallery.refresh_gallery()
        for hook in _storage_refresh_hooks:
            hook()

    def _apply_settings_dir_change(raw_value: str) -> None:
        cleaned = raw_value.strip()
        old_dir = resolve_settings_directory()
        new_dir = Path(cleaned).expanduser() if cleaned else DEFAULT_SETTINGS_DIR
        if paths_equivalent(old_dir, new_dir):
            _refresh_storage_ui()
            return

        custom_img_dir = str(dialog.s.get("saved_images_directory", "") or "").strip()
        old_captured = old_dir / "captured"
        new_captured = new_dir / "captured"
        move_existing = True
        if (old_dir / "settings.ini").is_file():
            if not confirm_directory_move(
                w,
                title="Change Settings Directory",
                subject="Screen Translate settings (settings.ini)",
                source=old_dir,
                destination=new_dir,
            ):
                _refresh_storage_ui()
                return

        try:
            dialog.s.relocate_settings_directory(cleaned or None, move_existing=move_existing)
            if not custom_img_dir and directory_has_content(old_captured):
                move_directory_contents(old_captured, new_captured)
            _refresh_storage_ui()
            InfoBar.success(
                "Settings directory updated",
                f"Settings are now stored in:\n{resolve_settings_directory()}",
                parent=w.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
            )
        except Exception as exc:
            _refresh_storage_ui()
            InfoBar.error(
                "Could not change settings directory",
                str(exc),
                parent=w.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
            )

    def _apply_images_dir_change(raw_value: str) -> None:
        cleaned = raw_value.strip()
        old_dir = resolve_saved_images_directory()
        new_dir = Path(cleaned).expanduser() if cleaned else (resolve_settings_directory() / "captured")
        if paths_equivalent(old_dir, new_dir):
            dialog.s.set("saved_images_directory", cleaned)
            _refresh_storage_ui()
            return

        if directory_has_content(old_dir):
            if not confirm_directory_move(
                w,
                title="Move Saved Images",
                subject="Saved captured images",
                source=old_dir,
                destination=new_dir,
            ):
                _refresh_storage_ui()
                return
            try:
                move_directory_contents(old_dir, new_dir)
            except Exception as exc:
                _refresh_storage_ui()
                InfoBar.error(
                    "Could not move saved images",
                    str(exc),
                    parent=w.window(),
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=4000,
                )
                return

        dialog.s.set("saved_images_directory", cleaned)
        _refresh_storage_ui()
        InfoBar.success(
            "Saved images directory updated",
            f"Captured images are now stored in:\n{resolve_saved_images_directory()}",
            parent=w.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=3000,
        )

    def _browse_settings_dir() -> None:
        chosen = QFileDialog.getExistingDirectory(
            w, "Choose Settings Directory", str(resolve_settings_directory())
        )
        if chosen:
            _apply_settings_dir_change(chosen)

    def _browse_images_dir() -> None:
        chosen = QFileDialog.getExistingDirectory(
            w, "Choose Saved Images Directory", str(resolve_saved_images_directory())
        )
        if chosen:
            _apply_images_dir_change(chosen)

    def _open_folder(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    ed_settings_dir.editingFinished.connect(lambda: _apply_settings_dir_change(ed_settings_dir.text()))
    btn_browse_settings.clicked.connect(_browse_settings_dir)
    btn_open_settings.clicked.connect(lambda: _open_folder(resolve_settings_directory()))
    btn_reset_settings.clicked.connect(lambda: _apply_settings_dir_change(""))

    ed_images_dir.editingFinished.connect(lambda: _apply_images_dir_change(ed_images_dir.text()))
    btn_browse_images.clicked.connect(_browse_images_dir)
    btn_open_images.clicked.connect(lambda: _open_folder(resolve_saved_images_directory()))
    btn_reset_images.clicked.connect(lambda: _apply_images_dir_change(""))

    grp_storage.addSettingCard(settings_dir_card)
    grp_storage.addSettingCard(images_dir_card)
    _refresh_storage_ui()
    vl.addWidget(grp_storage)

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

    def _apply_log_file_settings() -> None:
        custom_dir = str(dialog.s.get("log_directory", "") or "").strip() or None
        reconfigure_file_logging(
            keep_log=bool(dialog.s.get("keep_log", True)),
            max_log_rotation=int(dialog.s.get("max_log_rotation_days", 5)),
            log_directory=custom_dir,
        )

    def _on_keep_log_changed(value: bool) -> None:
        dialog.s.set("keep_log", value)
        _apply_log_file_settings()

    def _on_suppress_third_party_changed(value: bool) -> None:
        dialog.s.set("suppress_third_party_loggers", value)
        set_suppress_third_party(bool(value))

    def _on_log_level_changed() -> None:
        set_log_level(str(dialog.s.get("log_level", "INFO")))
        ctrl = getattr(dialog, "controller", None)
        log_win = getattr(ctrl, "log_window", None)
        if log_win is not None and hasattr(log_win, "sync_level_from_settings"):
            log_win.sync_level_from_settings()

    grp_logging = SettingsCardGroup("Logging", w)
    ed_log_dir = LineEdit(grp_logging)
    ed_log_dir.setObjectName("log_directory_edit")
    ed_log_dir.setMinimumWidth(220)
    btn_browse_log = PushButton("Browse…", grp_logging)
    btn_open_log = PushButton("Open", grp_logging)
    btn_open_log.setObjectName("btn_open_log_folder")
    btn_reset_log = PushButton("Reset", grp_logging)

    log_dir_card = WidgetSettingCard(
        load_qta_icon("mdi6.folder-text-outline"),
        "Log directory",
        "",
        make_row_widget(ed_log_dir, btn_browse_log, btn_open_log, btn_reset_log),
        grp_logging,
    )

    def _refresh_log_dir_ui() -> None:
        cur_settings_dir = resolve_settings_directory()
        custom_log_dir = str(dialog.s.get("log_directory", "") or "").strip()
        resolved_log_dir = resolve_log_directory(custom_log_dir)
        ed_log_dir.blockSignals(True)
        ed_log_dir.setText(custom_log_dir)
        ed_log_dir.setPlaceholderText(f"Follows settings directory ({cur_settings_dir / 'logs'})")
        ed_log_dir.blockSignals(False)
        log_dir_card.setContent(
            f"Current: {resolved_log_dir}"
            + ("" if custom_log_dir else " (follows settings directory)")
        )
        btn_reset_log.setEnabled(bool(custom_log_dir))

    def _apply_log_dir_change(raw_value: str) -> None:
        cleaned = raw_value.strip()
        old_dir = resolve_log_directory()
        new_dir = Path(cleaned).expanduser() if cleaned else (resolve_settings_directory() / "logs")
        if paths_equivalent(old_dir, new_dir):
            dialog.s.set("log_directory", cleaned)
            _refresh_log_dir_ui()
            return
        try:
            new_dir.mkdir(parents=True, exist_ok=True)
            dialog.s.set("log_directory", cleaned)
            _apply_log_file_settings()
            _refresh_log_dir_ui()
            InfoBar.success(
                "Log directory updated",
                f"Log files will be written to:\n{resolve_log_directory()}",
                parent=w.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
            )
        except Exception as exc:
            _refresh_log_dir_ui()
            InfoBar.error(
                "Could not update log directory",
                str(exc),
                parent=w.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
            )

    def _browse_log_dir() -> None:
        chosen = QFileDialog.getExistingDirectory(
            w, "Choose Log Directory", str(resolve_log_directory())
        )
        if chosen:
            _apply_log_dir_change(chosen)

    ed_log_dir.editingFinished.connect(lambda: _apply_log_dir_change(ed_log_dir.text()))
    btn_browse_log.clicked.connect(_browse_log_dir)
    btn_open_log.clicked.connect(lambda: _open_folder(resolve_log_directory()))
    btn_reset_log.clicked.connect(lambda: _apply_log_dir_change(""))
    _storage_refresh_hooks.append(_refresh_log_dir_ui)
    _refresh_log_dir_ui()

    sb_log_rotation = bind_spin("max_log_rotation_days", dialog.s, 1, 365)
    _log_rotation_debouncer = Debouncer(sb_log_rotation, 260, _apply_log_file_settings)
    sb_log_rotation.valueChanged.connect(_log_rotation_debouncer.trigger)
    sb_log_rotation.editingFinished.connect(_log_rotation_debouncer.flush)

    grp_logging.addSettingCards(
        [
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.file-document-outline"),
                title="Write log file to disk",
                content="Store runtime logs so issues are easier to inspect later.",
                checked=bool(dialog.s.get("keep_log", True)),
                on_changed=_on_keep_log_changed,
                parent=grp_logging,
            ),
            log_dir_card,
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.filter-minus-outline"),
                title="Suppress third-party loggers",
                content="Reduce noisy logs from external libraries.",
                checked=bool(dialog.s.get("suppress_third_party_loggers", True)),
                on_changed=_on_suppress_third_party_changed,
                parent=grp_logging,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.math-log"),
                "Log level",
                "Choose how verbose the app log should be.",
                bind_combo_with_callback(
                    "log_level",
                    ["DEBUG", "INFO", "WARNING", "ERROR"],
                    dialog.s,
                    _on_log_level_changed,
                ),
                grp_logging,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.calendar-clock"),
                "Log rotation days",
                "Automatically remove old log files after this many days.",
                sb_log_rotation,
                grp_logging,
            ),
        ]
    )
    vl.addWidget(grp_logging)
    vl.addStretch()
    return w
