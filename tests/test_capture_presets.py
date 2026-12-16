import os

from PIL import Image
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PyQt6.QtGui import QMouseEvent
from qfluentwidgets import ComboBox, PushButton, StrongBodyLabel, Theme, ToggleToolButton, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.capture_presets import (
    CAPTURE_PRESET_ACTION,
    CapturePreset,
    load_capture_presets,
    preset_matches_window,
    save_capture_presets,
)
from screen_translate.config.capture_toolbar import (
    default_capture_toolbar_items,
    load_capture_toolbar_items,
    normalize_capture_toolbar_item,
    normalize_capture_toolbar_row,
    save_capture_toolbar_items,
)
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.window_watcher import ForegroundWindowInfo
from screen_translate.ui.controller import AppController
from screen_translate.ui.hotkeys import normalize_binding, populate_grouped_hotkey_action_combo
from screen_translate.ui.ocr_controller import OCRController
from screen_translate.ui.pages.main_window import MainWindow
from screen_translate.ui.pages.settings.capture import CapturePresetsSection
from screen_translate.ui.pages.settings.capture_toolbar import CaptureToolbarEditorWidget
from screen_translate.ui.pages.settings.snip_menu import SnipMenuEditorWidget
from screen_translate.ui.pages.settings_page import SettingsPage
from screen_translate.ui.pages.tools_page import ToolsPage
from screen_translate.ui.widgets.capture_preset_dialog import (
    CapturePresetNameDialog,
    format_preset_languages,
    format_preset_summary,
)
from screen_translate.ui.windows.capture_window import CaptureWindow
from screen_translate.ui.windows.lens_overlay import LensOverlayWindow, TranslatedBlock


def _left_mouse_event(etype: QEvent.Type, local_pos: QPoint, global_pos: QPoint) -> QMouseEvent:
    btn = Qt.MouseButton.LeftButton
    buttons = Qt.MouseButton.NoButton if etype == QEvent.Type.MouseButtonRelease else btn
    return QMouseEvent(
        etype,
        QPointF(local_pos),
        QPointF(global_pos),
        btn,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )


def test_capture_preset_restores_region_and_preferences_from_a_hotkey(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)
    settings = SettingsManager()
    controller = AppController(settings)
    window = CaptureWindow(controller)
    controller.capture_window = window
    preset = CapturePreset(
        "test",
        "Game",
        (20, 30, 320, 180),
        "Virtual Overlay",
        "Tesseract",
        "None",
        "ja",
        "en",
        "lens",
        auto_capture=True,
        window_match="ffxiv, Final Fantasy",
    )
    save_capture_presets(settings, [preset])
    action = f"{CAPTURE_PRESET_ACTION}{preset.id}"
    combo = ComboBox()
    try:
        loaded = load_capture_presets(SettingsManager())
        assert loaded == [preset]
        assert preset_matches_window(preset, "FINAL FANTASY XIV", "ffxiv_dx11.exe")
        assert preset_matches_window(preset, "Untitled", "ffxiv")
        assert not preset_matches_window(preset, "Notepad", "notepad.exe")

        populate_grouped_hotkey_action_combo(combo, settings, action)
        assert combo.currentData() == action
        assert normalize_binding({"action": action, "shortcut": "ctrl+alt+1"})["action"] == action
        assert controller.execute_task_binding({"action": action})
        assert controller.get_capture_region() == QRect(*preset.region)
        assert settings.get("sourceLang") == "ja"
        assert controller.active_backend_name() == "None"
        assert window.live_output_mode() == "lens"
        assert window.active_preset_id() == preset.id
    finally:
        window.hide()
        window.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_capture_window_allows_very_small_size_and_tiny_preset(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)
    settings = SettingsManager()
    controller = AppController(settings)
    window = CaptureWindow(controller)
    controller.capture_window = window
    changes: list[int] = []
    controller.capture_presets_changed.connect(lambda: changes.append(1))
    try:
        if not window._is_wayland:
            assert window.minimumWidth() <= 32
            assert window.minimumHeight() <= 24
            window.resize(36, 26)
            app.processEvents()
            assert window.size() == QSize(36, 26)

            tiny = CapturePreset(
                "tiny",
                "Item Name",
                (40, 50, 36, 26),
                "Floating Window",
                "Tesseract",
                "None",
                "ja",
                "en",
                "lens",
            )
            save_capture_presets(settings, [tiny])
            assert window.apply_capture_preset(tiny)
            assert window.geometry().size() == QSize(36, 26)
            assert window.active_preset_id() == "tiny"
            assert len(changes) >= 1
    finally:
        window.hide()
        window.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_capture_presets_live_in_capture_settings_and_tray(app, monkeypatch, tmp_path):
    setTheme(Theme.DARK, save=False)
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)
    monkeypatch.setattr(MainWindow, "_restore_state", lambda self: None)

    settings = SettingsManager()
    settings.set("ocr_onboarding_completed", True)
    preset = CapturePreset(
        "hud",
        "HUD Label",
        (10, 20, 48, 30),
        "Floating Window",
        "Tesseract",
        "None",
        "ja",
        "en",
        "lens",
        auto_capture=True,
        window_match="game.exe",
    )
    save_capture_presets(settings, [preset])
    settings.set(
        "hotkey_bindings",
        [{"action": f"{CAPTURE_PRESET_ACTION}{preset.id}", "shortcut": "ctrl+alt+1", "enabled": True}],
    )

    controller = AppController(settings)
    cap = CaptureWindow(controller)
    controller.capture_window = cap
    main_win = MainWindow(controller)
    controller.main_window = main_win
    settings_page = SettingsPage(controller)
    controller.settings_page = settings_page
    try:
        tools = main_win.findChild(ToolsPage)
        assert tools is not None
        assert tools.findChild(CapturePresetsSection) is None

        settings_page.open_page("Capture")
        app.processEvents()
        presets_section = settings_page.findChild(CapturePresetsSection)
        assert presets_section is not None
        labels = [lbl.text() for lbl in presets_section.findChildren(StrongBodyLabel)]
        assert "Capture Presets" in labels
        assert "HUD Label" in labels
        assert "48x30" in format_preset_summary(preset)
        assert format_preset_languages("ja", "en", "ocr_only") == "JA (OCR only)"

        main_win._populate_tray_presets_menu()
        tray_texts = [act.text() for act in main_win._tray_presets_menu.actions()]
        assert any("HUD Label" in text for text in tray_texts)
        assert "Manage Presets…" in tray_texts
    finally:
        settings_page.close()
        settings_page.deleteLater()
        cap.hide()
        cap.deleteLater()
        main_win._is_quitting = True
        main_win.close()
        main_win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_lens_toggle_is_compact_icon_switch_button_and_auto_clear(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)

    settings = SettingsManager()
    settings.set("lens_auto_clear_seconds", 2)
    settings.set("lens_clear_on_click_outside", True)
    controller = AppController(settings)
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        assert isinstance(win._btn_lens_toggle, ToggleToolButton)
        assert win._btn_lens_toggle.width() == 28
        assert win._btn_lens_toggle.height() == 28
        assert not hasattr(win, "_btn_lens_toggle_icon")

        img = Image.new("RGB", (200, 80), (30, 30, 30))
        blk = OCRTextBlock(x=10, y=10, width=80, height=24, text="Orig")
        win.move(500, 500)
        win._hovered = False
        win.show_lens_result(img, [TranslatedBlock(blk, "Trans", (24, 24, 24), (245, 245, 245))], "Orig", "Trans", activate=False)
        win._hovered = False
        win._schedule_lens_auto_clear()
        app.processEvents()

        assert win._lens_showing_translated is True
        assert win._btn_lens_toggle.isChecked() is True
        assert "Translation overlay ON" in win._btn_lens_toggle.toolTip()
        assert win._lens_auto_clear_timer.isActive()

        win._btn_lens_toggle.click()
        app.processEvents()
        assert win._lens_showing_translated is False
        assert win._btn_lens_toggle.isChecked() is False
        assert "Showing original image" in win._btn_lens_toggle.toolTip()

        # Pauses auto-clear while hovered, clears when unhovered timeout fires
        win._hovered = True
        win._on_lens_auto_clear_timeout()
        assert win.has_lens_result() is True
        win._hovered = False
        win._on_lens_auto_clear_timeout()
        assert win.has_lens_result() is False

        # Click-outside focus change clears Lens overlay
        win.show_lens_result(img, [TranslatedBlock(blk, "Trans", (24, 24, 24), (245, 245, 245))], "Orig", "Trans", activate=False)
        win._on_app_focus_window_changed(None)
        assert win.has_lens_result() is False

        # Standalone LensOverlayWindow also wires auto-clear timer cleanly
        overlay = LensOverlayWindow(
            controller,
            img,
            [TranslatedBlock(blk, "Trans", (24, 24, 24), (245, 245, 245))],
            anchor_rect=QRect(20, 20, 200, 80),
        )
        assert overlay._auto_clear_timer.isActive()
        overlay.close()
        app.processEvents()
    finally:
        win.hide()
        win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_capture_window_all_edge_resize_and_lock_toggle(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)

    settings = SettingsManager()
    controller = AppController(settings)
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        win.setGeometry(100, 100, 200, 120)
        win.show()
        app.processEvents()

        # Hit-test top-left corner and resize inward cleanly
        win.mousePressEvent(_left_mouse_event(QEvent.Type.MouseButtonPress, QPoint(2, 2), QPoint(102, 102)))
        win.mouseMoveEvent(_left_mouse_event(QEvent.Type.MouseMove, QPoint(22, 14), QPoint(122, 114)))
        win.mouseReleaseEvent(_left_mouse_event(QEvent.Type.MouseButtonRelease, QPoint(22, 14), QPoint(122, 114)))
        assert win.geometry() == QRect(120, 112, 180, 108)

        # Lock prevents resizing and dragging
        win.set_locked(True)
        assert win.is_locked() is True
        assert settings.get("capture_window_locked") is True
        assert not win._btn_drag.isEnabled()
        assert win._hit_test_resize_edges(QPoint(2, 2)) == Qt.Edge(0)

        locked_geo = win.geometry()
        win.mousePressEvent(_left_mouse_event(QEvent.Type.MouseButtonPress, QPoint(2, 2), QPoint(122, 114)))
        win.mouseMoveEvent(_left_mouse_event(QEvent.Type.MouseMove, QPoint(40, 40), QPoint(160, 152)))
        win.mouseReleaseEvent(_left_mouse_event(QEvent.Type.MouseButtonRelease, QPoint(40, 40), QPoint(160, 152)))
        assert win.geometry() == locked_geo
    finally:
        win.hide()
        win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_preset_cycling_and_foreground_window_auto_switch(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)

    settings = SettingsManager()
    settings.set("capture_preset_auto_switch", True)
    p1 = CapturePreset("p1", "Novel", (10, 20, 300, 100), "Floating Window", "Tesseract", "None", "ja", "en", "lens")
    p2 = CapturePreset(
        "p2",
        "Browser",
        (30, 40, 400, 120),
        "Floating Window",
        "Tesseract",
        "None",
        "ko",
        "en",
        "translate",
        window_match="chrome.exe",
    )
    save_capture_presets(settings, [p1, p2])

    controller = AppController(settings)
    win = CaptureWindow(controller)
    controller.capture_window = win
    try:
        assert controller.execute_task_binding({"action": "capture_preset_cycle"})
        assert win.active_preset_id() == "p1"
        assert controller.execute_task_binding({"action": "capture_preset_cycle"})
        assert win.active_preset_id() == "p2"
        assert controller.execute_task_binding({"action": "capture_preset_cycle"})
        assert win.active_preset_id() == "p1"

        # Own PID is ignored
        assert controller._check_foreground_window_preset(
            ForegroundWindowInfo(pid=os.getpid(), title="chrome.exe", process_name="chrome.exe")
        ) is False

        # External matching window switches preset without activating focus
        assert controller._check_foreground_window_preset(
            ForegroundWindowInfo(pid=999999, title="Subtitles - Google Chrome", process_name="chrome.exe")
        ) is True
        assert win.active_preset_id() == "p2"
    finally:
        win.hide()
        win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_capture_toolbar_and_snip_menu_live_previews_and_customization(app, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)

    settings = SettingsManager()
    save_capture_presets(
        settings,
        [CapturePreset("boss", "Boss Bar", (20, 20, 120, 40), "Floating Window", "Tesseract", "None", "ja", "en", "lens")],
    )
    controller = AppController(settings)
    win = CaptureWindow(controller)
    controller.capture_window = win
    settings_page = SettingsPage(controller)
    controller.settings_page = settings_page
    try:
        defaults = load_capture_toolbar_items(settings)
        assert defaults == default_capture_toolbar_items()
        assert normalize_capture_toolbar_row(7) == 7
        assert normalize_capture_toolbar_row(9) == 7
        assert normalize_capture_toolbar_item({"action": "unknown_thing"}) is None

        settings_page.open_page("Capture Toolbar")
        app.processEvents()
        editor = settings_page.findChild(CaptureToolbarEditorWidget)
        assert editor is not None
        assert hasattr(editor, "_preview_bar")

        first_action = editor._items[0]["action"]
        second_action = editor._items[1]["action"]
        assert editor.move_row(0, 1)
        assert editor._items[0]["action"] == second_action
        assert editor._items[1]["action"] == first_action

        custom_items = load_capture_toolbar_items(settings)
        for item in custom_items:
            if item["action"] == "dict_mode":
                item["enabled"] = False
            elif item["action"] == "capture_trigger":
                item["label"] = "Go!"
        custom_items.append(
            {
                "id": "extra_preset",
                "action": f"{CAPTURE_PRESET_ACTION}boss",
                "enabled": True,
                "icon": "mdi6.bookmark-outline",
                "label": "Boss Bar",
                "row": 7,
                "show_text": True,
            }
        )
        save_capture_toolbar_items(settings, custom_items)
        controller.capture_toolbar_changed.emit()
        editor.reload_from_settings()
        app.processEvents()

        assert "dict_mode" not in win._visible_toolbar_builtins
        assert win._btn_dict_mode.isHidden()
        assert win._btn_capture_trigger.text() == "Go!"
        assert any(
            isinstance(w, PushButton) and w.text() == "Boss Bar"
            for w in win._dynamic_toolbar_widgets
        )

        # Quick Menu live preview strip initializes cleanly as well
        settings_page.open_page("Quick Menu")
        app.processEvents()
        snip_editor = settings_page.findChild(SnipMenuEditorWidget)
        assert snip_editor is not None
        assert hasattr(snip_editor, "_preview_bar")
    finally:
        settings_page.close()
        settings_page.deleteLater()
        win.hide()
        win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_preset_name_dialog_validates_and_returns_options(app):
    setTheme(Theme.LIGHT, save=False)
    dlg = CapturePresetNameDialog(
        None,
        title="Save Capture Preset",
        initial_name="Existing",
        existing_names={"existing"},
        summary_lines=[("Region", "48x30 at (10, 20)")],
        auto_capture=True,
        window_match="game.exe",
        show_options=True,
    )
    try:
        dlg._name_edit.setText("   ")
        dlg._on_confirm()
        assert not dlg._error_label.isHidden()
        assert dlg.result() == 0

        dlg._name_edit.setText("Existing")
        dlg._on_confirm()
        assert not dlg._error_label.isHidden()
        assert dlg.result() == 0

        dlg._name_edit.setText("New Preset")
        dlg._on_confirm()
        assert dlg.preset_name() == "New Preset"
        assert dlg.auto_capture() is True
        assert dlg.window_match() == "game.exe"
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()


def test_split_languages_migration_real_previews_and_toolbar_editor_parity(app, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QFrame
    from qfluentwidgets import RoundMenu, TogglePushButton, TransparentTogglePushButton

    from screen_translate.ui.pages.settings.hotkey_task_dialog import CaptureToolbarItemDialog

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)

    settings = SettingsManager()
    # Persist a legacy bundled "languages" entry to test transparent migration
    settings.set(
        "capture_window_toolbar_items",
        [
            {"id": "t0", "action": "mode_switch", "row": 1, "enabled": True, "show_text": True},
            {"id": "t1", "action": "languages", "row": 2, "enabled": True},
        ],
    )
    migrated = load_capture_toolbar_items(settings)
    actions = [it["action"] for it in migrated]
    assert actions == ["mode_switch", "lang_source", "lang_swap", "lang_target"]
    assert all(it["expand"] is False for it in migrated)

    # Restore factory defaults and verify Row 2 split + right-aligned presets/click_through/lock + default expand=False
    settings.set("capture_window_toolbar_items", [])
    defaults = load_capture_toolbar_items(settings)
    default_actions = [it["action"] for it in defaults]
    assert {"lang_source", "lang_swap", "lang_target"}.issubset(set(default_actions))
    assert "languages" not in default_actions
    assert all(it["expand"] is False for it in defaults)
    row2_actions = [it["action"] for it in defaults if it["row"] == 2]
    assert row2_actions == [
        "lang_source",
        "lang_swap",
        "lang_target",
        "separator",
        "ocr_picker",
        "engine_picker",
        "ocr_only",
        "spacer",
        "separator",
        "presets",
        "click_through",
        "lock",
    ]

    controller = AppController(settings)
    win = CaptureWindow(controller)
    controller.capture_window = win
    settings_page = SettingsPage(controller)
    controller.settings_page = settings_page
    try:
        # Compact non-expanding language combos by default (Row 1 still has its spacer)
        assert win.cb_source.maximumWidth() <= 168
        assert win.cb_target.maximumWidth() <= 168
        assert win.cb_source.parent() is win._controls_bar
        assert win._toolbar_expand("lang_source", False) is False
        assert win._toolbar_expand("lang_target", False) is False

        settings_page.open_page("Capture Toolbar")
        app.processEvents()
        editor = settings_page.findChild(CaptureToolbarEditorWidget)
        assert editor is not None
        assert editor.table.columnCount() == 11

        # Capture Toolbar live preview uses REAL ComboBox widgets and real CaptureModeSwitch
        preview_combos = editor._preview_bar.findChildren(ComboBox)
        assert len(preview_combos) == 2
        assert editor._preview_bar.findChild(QFrame, "CaptureModeSwitchPreview") is not None
        assert len(editor._preview_bar.findChildren(TransparentTogglePushButton)) == 2

        # Quick Menu live preview renders REAL ComboBox widgets for language pickers too
        settings_page.open_page("Quick Menu")
        app.processEvents()
        snip_editor = settings_page.findChild(SnipMenuEditorWidget)
        assert snip_editor is not None
        snip_preview_combos = snip_editor._preview_bar.findChildren(ComboBox)
        assert len(snip_preview_combos) >= 2

        # Add / Edit dialog supports expand, show_text, colors, and workflow overrides
        dlg = CaptureToolbarItemDialog(
            controller,
            {
                "id": "src_test",
                "action": "lang_source",
                "label": "From",
                "row": 2,
                "show_text": True,
                "expand": True,
                "button_color": "blue",
                "icon_color": "light",
                "text_color": "light",
            },
            is_new=False,
        )
        try:
            dlg._chk_override_after.setChecked(False)
            edited = dlg.result_item()
            assert edited["expand"] is True
            assert edited["show_text"] is True
            assert edited["button_color"] == "blue"
        finally:
            dlg.close()
            dlg.deleteLater()

        # Verify expand=True + show_text=True + switch_preset in CaptureWindow runtime
        items = load_capture_toolbar_items(settings)
        for it in items:
            if it["action"] == "lang_source":
                it["expand"] = True
            elif it["action"] == "lock":
                it["show_text"] = True
                it["label"] = "Freeze"
                it["button_color"] = "blue"
        items.append({"id": "sw", "action": "switch_preset", "row": 1, "enabled": True, "show_text": True})
        save_capture_toolbar_items(settings, items)
        controller.capture_toolbar_changed.emit()
        app.processEvents()

        assert win._toolbar_has_flex is True
        assert win.cb_source.maximumWidth() == 16777215
        assert "lock" in win._toolbar_text_clones
        assert isinstance(win._toolbar_text_clones["lock"], TogglePushButton)
        assert win._toolbar_text_clones["lock"].text() == "Freeze"

        menu_opened: list[bool] = []
        monkeypatch.setattr(RoundMenu, "exec", lambda *_args, **_kwargs: menu_opened.append(True))
        assert controller.execute_task_binding({"action": "capture_preset_switch"}) is True
        assert menu_opened == [True]
    finally:
        settings_page.close()
        settings_page.deleteLater()
        win.hide()
        win.deleteLater()
        controller.deleteLater()
        app.processEvents()


def test_preset_cascade_delete_and_custom_task_preset_step(app, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QDialog

    from screen_translate.core.custom_tasks import normalize_step, step_summary
    from screen_translate.ui import hotkeys
    from screen_translate.ui.pages.settings import hotkeys as hotkeys_settings
    from screen_translate.ui.pages.settings.custom_task_dialog import CustomActionEditorDialog
    from screen_translate.ui.widgets import capture_preset_dialog

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda _self: None)
    monkeypatch.setattr(OCRController, "is_ready", lambda *_args: True)
    monkeypatch.setattr(OCRController, "warmup_active_engine", lambda _self: None)

    settings = SettingsManager()
    p1 = CapturePreset("p1", "Novel", (10, 20, 300, 100), "Floating Window", "Tesseract", "None", "ja", "en", "lens")
    p2 = CapturePreset("p2", "Manga", (30, 40, 320, 140), "Floating Window", "Tesseract", "None", "ko", "en", "translate")
    save_capture_presets(settings, [p1, p2])

    action_p1 = f"{CAPTURE_PRESET_ACTION}{p1.id}"
    hotkeys.save_hotkey_bindings(
        settings,
        [
            {"action": "snip", "shortcut": "ctrl+alt+t", "enabled": True},
            {"action": action_p1, "shortcut": "ctrl+alt+1", "enabled": True},
        ],
    )
    toolbar_items = load_capture_toolbar_items(settings)
    toolbar_items.append({"id": "tb_p1", "action": action_p1, "row": 1, "enabled": True, "show_text": True})
    save_capture_toolbar_items(settings, toolbar_items)
    hotkeys.save_custom_actions(
        settings,
        [
            {
                "id": "custom:switch-p1",
                "name": "Switch to Novel",
                "steps": [
                    {"type": "change_capture_preset", "preset_id": p1.id, "preset_name": p1.name},
                    {"type": "change_capture_preset", "preset_id": "__cycle__"},
                ],
            }
        ],
    )

    step = normalize_step({"type": "change_capture_preset", "preset_id": p1.id, "preset_name": p1.name})
    assert step is not None
    assert "Novel" in step_summary(step)

    controller = AppController(settings)
    win = CaptureWindow(controller)
    controller.capture_window = win
    hk_editor = hotkeys_settings.HotkeyBindingsEditor(controller)
    dlg = CustomActionEditorDialog(controller, hotkeys.load_custom_actions(settings)[0])
    try:
        # Custom Task step runner switches to p2 directly when executed
        dlg._steps[0]["preset_id"] = p2.id
        dlg._rebuild_inspector(0)
        from screen_translate.core.custom_tasks import CustomTaskRunner

        runner = CustomTaskRunner(
            controller,
            {"name": "Switch Test", "steps": [{"type": "change_capture_preset", "preset_id": p2.id}]},
        )
        runner.start()
        app.processEvents()
        assert win.active_preset_id() == "p2"

        # Cascading delete removes p1, its hotkey, its toolbar button, and its custom task step
        monkeypatch.setattr(capture_preset_dialog, "confirm_delete_preset", lambda *_args, **_kwargs: True)
        monkeypatch.setattr(QDialog, "exec", lambda *_args, **_kwargs: int(QDialog.DialogCode.Accepted))
        assert win.delete_capture_preset(p1) is True
        app.processEvents()

        assert [p.id for p in load_capture_presets(settings)] == ["p2"]
        remaining_actions = [b["action"] for b in hotkeys.load_hotkey_bindings(settings)]
        assert action_p1 not in remaining_actions
        assert hk_editor.table.rowCount() == len(remaining_actions)
        assert action_p1 not in [it["action"] for it in load_capture_toolbar_items(settings)]
        custom_after = hotkeys.load_custom_actions(settings)[0]
        assert len(custom_after["steps"]) == 1
        assert custom_after["steps"][0]["preset_id"] == "__cycle__"
    finally:
        dlg.close()
        dlg.deleteLater()
        hk_editor.deleteLater()
        win.hide()
        win.deleteLater()
        controller.deleteLater()
        app.processEvents()
