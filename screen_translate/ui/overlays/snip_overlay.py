"""Per-monitor full-screen snip overlay with customizable quick selection action bar."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QKeyEvent, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    ComboBox,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    ToolButton,
    TransparentTogglePushButton,
    TransparentToggleToolButton,
    TransparentToolButton,
    isDarkTheme,
    setCustomStyleSheet,
    themeColor,
)

from screen_translate.core.ocr.catalog import OCR_ENGINES
from screen_translate.core.ocr_images import new_ocr_run_id
from screen_translate.core.sound import play_action_sound
from screen_translate.ui.hotkeys import (
    SNIP_MENU_CONTROL_IDS,
    SNIP_MENU_MAX_ROWS,
    SNIP_MODE_ACTIONS,
    default_icon_for_action,
    load_snip_menu_items,
    normalize_snip_menu_row,
    normalize_snip_quick_menu_mode,
    resolve_snip_item_colors,
)
from screen_translate.ui.overlays.capture_region_overlay import selection_damage
from screen_translate.ui.screen_capture import capture_rect_image, pixmap_to_pil, save_cropped_image
from screen_translate.ui.widgets.icons import load_colored_qta_icon, load_primary_qta_icon, load_qta_icon
from screen_translate.ui.widgets.language_flags import language_flag_icon
from screen_translate.ui.widgets.suggestion_combo import SuggestionComboBox

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)


class _SnipActionBar(QFrame):
    """Compact quick action toolbar anchored near the selected snip region."""

    def __init__(
        self,
        controller: AppController,
        on_action: Callable[[str, dict[str, Any] | None], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self._on_action = on_action
        self.setObjectName("SnipActionBar")
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._layout = QVBoxLayout(self)
        self._layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        self._layout.setContentsMargins(6, 5, 6, 5)
        self._layout.setSpacing(4)
        self._row_widgets: dict[int, QWidget] = {}
        self._row_layouts: dict[int, QHBoxLayout] = {}
        self._row_seps: dict[int, QFrame] = {}
        for row_num in range(1, SNIP_MENU_MAX_ROWS + 1):
            if row_num > 1:
                sep = QFrame(self)
                sep.setObjectName("SnipActionBarHSep")
                sep.setFixedHeight(1)
                self._layout.addWidget(sep)
                self._row_seps[row_num] = sep
            row_w = QWidget(self)
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(5 if row_num > 1 else 4)
            self._layout.addWidget(row_w)
            self._row_widgets[row_num] = row_w
            self._row_layouts[row_num] = row_l
        self._row1_widget = self._row_widgets[1]
        self._row1_layout = self._row_layouts[1]
        self._row2_widget = self._row_widgets[2]
        self._row2_layout = self._row_layouts[2]
        self._hsep = self._row_seps[2]
        self._action_buttons: dict[str, QWidget] = {}
        self._dropdown_overrides: dict[str, str] = {}
        self._remembered_languages: dict[str, str] = {}
        self._applied_bar_theme_dark: bool | None = None
        self._last_build_sig: tuple[object, ...] | None = None
        self._ocr_picker_label: str = "OCR Engine"
        self._ocr_picker_show_text: bool = False
        self._selected_mode: str = normalize_snip_quick_menu_mode(
            self.controller.settings.get("snip_quick_menu_mode", "lens")
        )
        self._mode_picker_custom_icon_hex: str | None = None
        self._run_mode_label: str = "Run"
        self._run_mode_show_text: bool = True
        self._run_mode_task_overrides: dict[str, Any] | None = None
        self.mode_switch: QFrame | None = None
        self.mode_buttons: dict[str, QWidget] = {}
        self.btn_run_mode: QWidget | None = None
        self.cb_ocr_engine: ComboBox | None = None
        self.cb_source_lang: SuggestionComboBox | None = None
        self.cb_target_lang: SuggestionComboBox | None = None
        self.btn_ocr_picker: QWidget | None = None
        self.btn_swap_languages: QWidget | None = None
        self.btn_translate: QWidget | None = None
        self.btn_lens: QWidget | None = None
        self.btn_ocr: QWidget | None = None
        self.btn_grab_ocr: QWidget | None = None
        self.btn_grab_result: QWidget | None = None
        self.btn_translate_only: QWidget | None = None
        self.btn_copy_img: QWidget | None = None
        self.btn_save_img: QWidget | None = None
        self.btn_reselect: QWidget | None = None
        self.btn_cancel: QWidget | None = None
        self.rebuild_actions()

    def _apply_bar_theme(self) -> None:
        dark = isDarkTheme()
        if self._applied_bar_theme_dark == dark:
            return
        self._applied_bar_theme_dark = dark
        if dark:
            self.setStyleSheet(
                """
                QFrame#SnipActionBar {
                    background-color: rgba(30, 30, 34, 240);
                    border: 1px solid rgba(255, 255, 255, 48);
                    border-radius: 8px;
                }
                QFrame#SnipModeSwitch {
                    background-color: rgba(255, 255, 255, 10);
                    border: 1px solid rgba(62, 64, 72, 180);
                    border-radius: 7px;
                }
                QFrame#SnipModeSwitch TransparentTogglePushButton {
                    padding: 0 7px;
                    font-size: 12px;
                }
                QFrame#SnipActionBarHSep, QFrame#SnipActionBarVSep {
                    background-color: rgba(255, 255, 255, 32);
                    border: none;
                }
                """
            )
        else:
            self.setStyleSheet(
                """
                QFrame#SnipActionBar {
                    background-color: rgba(248, 248, 250, 242);
                    border: 1px solid rgba(0, 0, 0, 36);
                    border-radius: 8px;
                }
                QFrame#SnipModeSwitch {
                    background-color: rgba(0, 0, 0, 10);
                    border: 1px solid rgba(218, 222, 228, 200);
                    border-radius: 7px;
                }
                QFrame#SnipModeSwitch TransparentTogglePushButton {
                    padding: 0 7px;
                    font-size: 12px;
                }
                QFrame#SnipActionBarHSep, QFrame#SnipActionBarVSep {
                    background-color: rgba(0, 0, 0, 26);
                    border: none;
                }
                """
            )

    @staticmethod
    def _clear_row_layout(layout: QHBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _language_backend_name(self, task_context: dict[str, Any] | None) -> str:
        chosen_eng = ""
        if task_context and task_context.get("override_languages"):
            chosen_eng = str(task_context.get("translation_engine", "") or "").strip()
        if not chosen_eng or chosen_eng == "None":
            if hasattr(self.controller, "active_backend_name"):
                chosen_eng = str(self.controller.active_backend_name() or "").strip()
            if chosen_eng == "None":
                chosen_eng = str(self.controller.settings.get("last_translation_engine", "") or "").strip()
        return chosen_eng

    def _language_choices(
        self, task_context: dict[str, Any] | None
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        from screen_translate.ui.pages.main_window import (
            format_language_label,
            sort_language_codes,
        )

        backend = self.controller._backends.get(self._language_backend_name(task_context))
        langs: list[str] = []
        if backend is not None and hasattr(backend, "available_languages"):
            try:
                langs = list(backend.available_languages())
            except Exception:
                langs = []
        if not langs:
            langs = ["auto", "en", "es", "fr", "de", "ja", "ko", "zh-CN", "zh-TW", "id", "ru", "ar", "pt", "it"]

        prefix_code = bool(self.controller.settings.get("show_source_language_codes", True))
        backend_name = str(
            getattr(backend, "name", "") or self.controller.active_backend_name()
        )
        resolve_compat = getattr(self.controller, "resolve_ocr_language_for_backend", None)

        def _is_incompatible(code: str) -> bool:
            if not callable(resolve_compat):
                return False
            try:
                return resolve_compat(backend_name, code) is None
            except Exception:
                return False

        src_codes = sort_language_codes(langs, backend=backend, keep_auto_first=True)
        src_items = [
            (
                c,
                format_language_label(
                    c,
                    backend=backend,
                    prefix_code=prefix_code,
                    incompatible=_is_incompatible(c),
                ),
            )
            for c in src_codes
        ]

        tgt_candidates = [c for c in langs if c.lower() != "auto"] or list(langs)
        tgt_codes = sort_language_codes(tgt_candidates, backend=backend, keep_auto_first=False)
        tgt_items = [
            (
                c,
                format_language_label(
                    c,
                    backend=backend,
                    prefix_code=prefix_code,
                    incompatible=False,
                ),
            )
            for c in tgt_codes
        ]
        return (src_items, tgt_items)

    @staticmethod
    def _apply_button_color_qss(
        widget: QWidget,
        bg_hex: str | None,
        text_hex: str | None,
        *,
        dark: bool,
        widget_classes: str = "PushButton, PrimaryPushButton, ToolButton, TransparentToolButton",
    ) -> None:
        if bg_hex is None and text_hex is None:
            return
        styles: list[str] = []
        if bg_hex is not None:
            base_c = QColor(bg_hex)
            hover_c = base_c.lighter(115).name() if dark else base_c.darker(108).name()
            pressed_c = base_c.darker(115).name()
            border_c = "rgba(255, 255, 255, 40)" if dark else "rgba(0, 0, 0, 35)"
            styles.append(
                f"background-color: {bg_hex}; border: 1px solid {border_c}; border-radius: 6px;"
            )
            if text_hex is not None:
                styles.append(f"color: {text_hex};")
            qss = (
                f"{widget_classes} {{ {' '.join(styles)} }} "
                f"*:hover {{ background-color: {hover_c}; }} "
                f"*:pressed {{ background-color: {pressed_c}; }}"
            )
        else:
            qss = f"{widget_classes} {{ color: {text_hex}; }}"
        setCustomStyleSheet(widget, qss, qss)

    def _build_control_widget(
        self,
        entry: dict[str, Any],
        row_parent: QWidget,
        row_layout: QHBoxLayout,
        task_context: dict[str, Any] | None,
        lang_choices: list[tuple[list[tuple[str, str]], list[tuple[str, str]]]],
        *,
        dark: bool,
        accent_hex: str,
    ) -> QWidget | None:
        action = str(entry.get("action", "")).strip()
        label = str(entry.get("label", "") or action).strip()
        show_text = bool(entry.get("show_text", False))
        settings = self.controller.settings
        tctx_lang_on = bool(task_context and task_context.get("override_languages"))
        bg_hex, icon_hex, text_hex = resolve_snip_item_colors(
            entry,
            is_dark=dark,
            is_primary=False,
            accent_hex=accent_hex,
        )
        icon = load_colored_qta_icon(str(entry.get("icon", "")), icon_hex)

        if action == "separator":
            vsep = QFrame(row_parent)
            vsep.setObjectName("SnipActionBarVSep")
            vsep.setFixedSize(1, 18)
            row_layout.addWidget(vsep)
            return vsep

        if action == "mode_picker":
            switch = QFrame(row_parent)
            switch.setObjectName("SnipModeSwitch")
            switch.setFixedHeight(30)
            sl = QHBoxLayout(switch)
            sl.setContentsMargins(2, 2, 2, 2)
            sl.setSpacing(2)

            self._selected_mode = normalize_snip_quick_menu_mode(
                settings.get("snip_quick_menu_mode", "lens")
            )
            custom_icon_col = str(entry.get("icon_color", "auto") or "auto")
            self._mode_picker_custom_icon_hex = (
                icon_hex if custom_icon_col != "auto" else None
            )
            self.mode_buttons.clear()

            for mode_id, mode_label in SNIP_MODE_ACTIONS:
                checked = mode_id == self._selected_mode
                if show_text:
                    mbtn: QWidget = TransparentTogglePushButton(mode_label, switch)
                    mbtn.setFixedHeight(26)
                    mbtn.setIconSize(QSize(15, 15))
                else:
                    mbtn = TransparentToggleToolButton(switch)
                    mbtn.setFixedSize(26, 26)
                    mbtn.setIconSize(QSize(15, 15))
                mbtn.setObjectName(f"snip_mode_{mode_id}")
                mbtn.setToolTip(mode_label)
                mbtn.setChecked(checked)  # type: ignore[attr-defined]
                mbtn.setIcon(self._icon_for_mode_button(mode_id, checked=checked))  # type: ignore[attr-defined]
                mbtn.clicked.connect(  # type: ignore[attr-defined]
                    lambda _c=False, mid=mode_id: self.set_selected_mode(mid)
                )
                sl.addWidget(mbtn)
                self.mode_buttons[mode_id] = mbtn

            if bg_hex is not None or text_hex is not None:
                self._apply_button_color_qss(
                    switch,
                    bg_hex,
                    text_hex,
                    dark=dark,
                    widget_classes="QFrame#SnipModeSwitch",
                )
            self.mode_switch = switch
            row_layout.addWidget(switch)
            return switch

        if action == "run_mode":
            self._run_mode_label = label or "Run"
            self._run_mode_show_text = show_text
            self._run_mode_task_overrides = (
                dict(entry["task_settings"])
                if isinstance(entry.get("task_settings"), dict)
                else None
            )
            is_primary_run = str(entry.get("button_color", "auto") or "auto") in {"auto", "primary"}
            bg_hex, icon_hex, text_hex = resolve_snip_item_colors(
                entry,
                is_dark=dark,
                is_primary=is_primary_run,
                accent_hex=accent_hex,
            )
            ico_name = str(entry.get("icon", "") or default_icon_for_action("run_mode"))
            if is_primary_run and str(entry.get("icon_color", "auto") or "auto") == "auto":
                run_icon = load_primary_qta_icon(ico_name)
            else:
                run_icon = load_colored_qta_icon(ico_name, icon_hex)
            if show_text:
                btn_run: QWidget = (
                    PrimaryPushButton(self._effective_run_mode_text(), row_parent)
                    if is_primary_run
                    else PushButton(self._effective_run_mode_text(), row_parent)
                )
                btn_run.setIcon(run_icon)  # type: ignore[attr-defined]
                btn_run.setFixedHeight(30)
                btn_run.setIconSize(QSize(15, 15))
            else:
                btn_run = ToolButton(run_icon, row_parent)
                btn_run.setFixedSize(30, 30)
                btn_run.setIconSize(QSize(15, 15))
            btn_run.setObjectName("snip_action_run_mode")
            has_custom = any(
                str(entry.get(k, "auto") or "auto") != "auto"
                for k in ("button_color", "text_color")
            )
            if has_custom:
                self._apply_button_color_qss(btn_run, bg_hex, text_hex, dark=dark)
            btn_run.clicked.connect(self._run_selected_mode)  # type: ignore[attr-defined]
            self.btn_run_mode = btn_run
            self._sync_run_mode_button(resize=False)
            row_layout.addWidget(btn_run)
            return btn_run

        if action in {"source_lang_picker", "target_lang_picker"}:
            if not lang_choices:
                src_list, tgt_list = self._language_choices(task_context)
                lang_choices.append((src_list, tgt_list))
            src_list, tgt_list = lang_choices[0]
            is_src = action == "source_lang_picker"
            choices = src_list if is_src else tgt_list

            cb = SuggestionComboBox(row_parent)
            cb.setObjectName("snip_menu_source_combo" if is_src else "snip_menu_target_combo")
            cb.set_compact_mode(True)
            cb.setMinimumWidth(80)
            cb.setMaximumWidth(108)
            cb.setFixedHeight(26)
            cb.setMaxVisibleItems(10)
            cb.setPlaceholderText("Source" if is_src else "Target")
            cb.setToolTip(
                f"{label} (type to search)"
                if label
                else ("Source language (type to search)" if is_src else "Target language (type to search)")
            )
            show_flags = bool(settings.get("show_language_flags", True))
            for code, disp in choices:
                cb.addItem(
                    disp,
                    icon=language_flag_icon(code) if show_flags else None,
                    userData=code,
                )
            cb.refresh_completer()

            key_name = "source_lang" if is_src else "target_lang"
            cur_val = ""
            if tctx_lang_on and task_context is not None:
                cur_val = str(task_context.get(key_name, "") or "").strip()
            preferences = self.controller.snip_language_preferences.setdefault(self._language_backend_name(task_context), {})
            remembered = preferences.get(key_name, "")
            if not cur_val and remembered and cb.findData(remembered) >= 0:
                cur_val = remembered
                self._remembered_languages[key_name] = remembered
            if not cur_val:
                cur_val = str(
                    settings.get("sourceLang" if is_src else "targetLang", "auto" if is_src else "en")
                    or ("auto" if is_src else "en")
                )
            idx = cb.findData(cur_val)
            if idx < 0 and cur_val:
                cb.addItem(cur_val, userData=cur_val)
                cb.refresh_completer()
                idx = cb.count() - 1
            cb.setCurrentIndex(max(0, idx))
            def _commit_dropdown(_i: int, c: SuggestionComboBox = cb, k: str = key_name) -> None:
                if choice := str(c.currentData() or "").strip():
                    self._dropdown_overrides[k] = preferences[k] = choice

            cb.currentIndexChanged.connect(_commit_dropdown)
            cb.committed.connect(_commit_dropdown)
            self._apply_button_color_qss(
                cb,
                bg_hex,
                text_hex,
                dark=dark,
                widget_classes="EditableComboBox, ComboBox",
            )
            if is_src:
                self.cb_source_lang = cb
            else:
                self.cb_target_lang = cb

            if show_text and label:
                wrap = QWidget(row_parent)
                hl = QHBoxLayout(wrap)
                hl.setContentsMargins(0, 0, 0, 0)
                hl.setSpacing(4)
                lbl = QLabel(label, wrap)
                lbl_fg = text_hex or ("#d4d4d8" if dark else "#3f3f46")
                lbl.setStyleSheet(f"color: {lbl_fg}; font-size: 11px; font-weight: 600;")
                hl.addWidget(lbl)
                hl.addWidget(cb)
                row_layout.addWidget(wrap)
                return wrap

            row_layout.addWidget(cb)
            return cb

        if action == "swap_languages":
            if show_text and label:
                btn_swap: QWidget = PushButton(label, row_parent)
                btn_swap.setIcon(icon)  # type: ignore[attr-defined]
                btn_swap.setFixedHeight(26)
            else:
                btn_swap = TransparentToolButton(icon, row_parent)
                btn_swap.setFixedSize(26, 26)
                btn_swap.setIconSize(QSize(14, 14))
            btn_swap.setObjectName("snip_action_swap_languages")
            btn_swap.setToolTip(label or "Switch source and target languages")
            self._apply_button_color_qss(btn_swap, bg_hex, text_hex, dark=dark)
            btn_swap.clicked.connect(self._swap_languages)  # type: ignore[attr-defined]
            row_layout.addWidget(btn_swap)
            self.btn_swap_languages = btn_swap
            return btn_swap

        if action == "ocr_engine_picker":
            cb_ocr = ComboBox(row_parent)
            cb_ocr.setObjectName("snip_menu_ocr_combo")
            cb_ocr.setMaxVisibleItems(10)
            ocr_ctrl = getattr(self.controller, "ocr", None)
            avail_fn = getattr(self.controller, "available_ocr_backend_names", None)
            ocr_list = (
                list(avail_fn())
                if callable(avail_fn)
                else (list(ocr_ctrl.available_engines()) if ocr_ctrl is not None and hasattr(ocr_ctrl, "available_engines") else list(OCR_ENGINES))
            )
            for eng in ocr_list:
                if ocr_ctrl is not None and hasattr(ocr_ctrl, "is_ready") and not ocr_ctrl.is_ready(eng):
                    cb_ocr.addItem(f"{eng} ⚠", userData=eng)
                else:
                    cb_ocr.addItem(eng, userData=eng)
            cur_ocr = (
                str(task_context.get("ocr_engine", "") or "").strip()
                if tctx_lang_on and task_context is not None
                else ""
            )
            if not cur_ocr:
                cur_ocr = (
                    str(self.controller.active_ocr_backend_name() or "").strip()
                    if hasattr(self.controller, "active_ocr_backend_name")
                    else str(settings.get("ocr_backend", "Tesseract") or "Tesseract")
                )
            cb_ocr.setCurrentIndex(max(0, cb_ocr.findData(cur_ocr)))
            cb_ocr.hide()
            self.cb_ocr_engine = cb_ocr
            self._ocr_picker_label = label or "OCR Engine"
            self._ocr_picker_show_text = show_text

            if show_text:
                btn_ocr: QWidget = PushButton(
                    f"{self._ocr_picker_label}: {cb_ocr.currentText()}",
                    row_parent,
                )
                btn_ocr.setIcon(icon)  # type: ignore[attr-defined]
                btn_ocr.setFixedHeight(26)
            else:
                btn_ocr = TransparentToolButton(icon, row_parent)
                btn_ocr.setFixedSize(28, 28)
                btn_ocr.setIconSize(QSize(15, 15))
            btn_ocr.setObjectName("snip_action_ocr_engine_picker")
            btn_ocr.setToolTip(f"{self._ocr_picker_label}: {cb_ocr.currentText()}")
            self._apply_button_color_qss(btn_ocr, bg_hex, text_hex, dark=dark)
            self.btn_ocr_picker = btn_ocr
            cb_ocr.currentIndexChanged.connect(self._on_ocr_combo_changed)
            btn_ocr.clicked.connect(self._show_ocr_picker_menu)  # type: ignore[attr-defined]
            row_layout.addWidget(btn_ocr)
            return btn_ocr

        return None

    def _on_ocr_combo_changed(self, _index: int) -> None:
        if self.cb_ocr_engine is None:
            return
        eng = str(self.cb_ocr_engine.currentData() or "").strip()
        if eng:
            self._dropdown_overrides["ocr_engine"] = eng
        if self.btn_ocr_picker is not None:
            cur_text = self.cb_ocr_engine.currentText()
            self.btn_ocr_picker.setToolTip(f"{self._ocr_picker_label}: {cur_text}")
            if self._ocr_picker_show_text and hasattr(self.btn_ocr_picker, "setText"):
                self.btn_ocr_picker.setText(f"{self._ocr_picker_label}: {cur_text}")  # type: ignore[attr-defined]
            self.adjustSize()

    def _show_ocr_picker_menu(self) -> None:
        if self.cb_ocr_engine is None or self.btn_ocr_picker is None or self.cb_ocr_engine.count() == 0:
            return
        menu = RoundMenu(parent=self)
        menu.setMaxVisibleItems(10)
        current_idx = self.cb_ocr_engine.currentIndex()
        for i in range(self.cb_ocr_engine.count()):
            text = self.cb_ocr_engine.itemText(i)
            act = Action(
                (
                    load_qta_icon("mdi6.check")
                    if i == current_idx
                    else load_qta_icon("mdi6.text-recognition")
                ),
                text,
                menu,
            )
            act.triggered.connect(lambda _c=False, idx=i: self.cb_ocr_engine.setCurrentIndex(idx))  # type: ignore[union-attr]
            menu.addAction(act)
        pos = self.btn_ocr_picker.mapToGlobal(QPoint(0, self.btn_ocr_picker.height()))
        menu.exec(pos)

    def _icon_for_mode_button(self, mode_id: str, *, checked: bool) -> QIcon:
        ico_name = default_icon_for_action(mode_id)
        if self._mode_picker_custom_icon_hex:
            return load_colored_qta_icon(ico_name, self._mode_picker_custom_icon_hex)
        return load_primary_qta_icon(ico_name) if checked else load_qta_icon(ico_name)

    def _current_mode_label(self) -> str:
        return dict(SNIP_MODE_ACTIONS).get(self._selected_mode, "Overlay")

    def selected_mode(self) -> str:
        """Return the currently active Quick Menu mode action id."""
        return self._selected_mode

    def set_selected_mode(self, mode_id: str) -> None:
        """Select a Quick Menu mode button and persist ``snip_quick_menu_mode``."""
        mode = normalize_snip_quick_menu_mode(mode_id)
        self._selected_mode = mode
        self.controller.settings.set("snip_quick_menu_mode", mode)
        for mid, mbtn in self.mode_buttons.items():
            checked = mid == mode
            mbtn.blockSignals(True)
            mbtn.setChecked(checked)  # type: ignore[attr-defined]
            mbtn.setIcon(self._icon_for_mode_button(mid, checked=checked))  # type: ignore[attr-defined]
            mbtn.blockSignals(False)
        self._sync_run_mode_button()

    def _effective_run_mode_text(self) -> str:
        raw = self._run_mode_label.strip()
        return self._current_mode_label() if raw.lower() in {"", "run"} else raw

    def sync_size(self) -> None:
        """Force immediate layout activation so first-draw size matches all child rows."""
        for row_w in self._row_widgets.values():
            if not row_w.isHidden():
                row_w.ensurePolished()
                rl = row_w.layout()
                if rl is not None:
                    rl.invalidate()
                    rl.activate()
                row_w.adjustSize()
        self.ensurePolished()
        self._layout.invalidate()
        self._layout.activate()
        self.adjustSize()
        target = self._layout.sizeHint().expandedTo(self.minimumSizeHint())
        if target.isValid():
            self.resize(target)

    def _sync_run_mode_button(self, *, resize: bool = True) -> None:
        if self.btn_run_mode is None:
            return
        mode_lbl = self._current_mode_label()
        prefix = self._run_mode_label.strip() or "Run"
        self.btn_run_mode.setToolTip(f"{prefix}: {mode_lbl}")
        if self._run_mode_show_text and hasattr(self.btn_run_mode, "setText"):
            self.btn_run_mode.setText(self._effective_run_mode_text())  # type: ignore[attr-defined]
            self.btn_run_mode.adjustSize()
            if resize:
                self.sync_size()

    def _run_selected_mode(self) -> None:
        self._emit_action(self._selected_mode, self._run_mode_task_overrides)

    def _swap_languages(self) -> None:
        if self.cb_source_lang is None or self.cb_target_lang is None:
            return
        src = str(self.cb_source_lang.currentData() or "").strip()
        tgt = str(self.cb_target_lang.currentData() or "").strip()
        if not tgt:
            return
        new_src_idx = self.cb_source_lang.findData(tgt)
        if new_src_idx >= 0:
            self.cb_source_lang.setCurrentIndex(new_src_idx)
            self._dropdown_overrides["source_lang"] = str(self.cb_source_lang.currentData() or tgt).strip()
        if src and src.lower() != "auto":
            new_tgt_idx = self.cb_target_lang.findData(src)
            if new_tgt_idx >= 0:
                self.cb_target_lang.setCurrentIndex(new_tgt_idx)
                self._dropdown_overrides["target_lang"] = str(self.cb_target_lang.currentData() or src).strip()

    def current_dropdown_task_context(self) -> dict[str, Any] | None:
        """Return a task_context override dict when the user picked Quick Menu controls."""
        if not self._dropdown_overrides:
            return None
        ctx: dict[str, Any] = {"override_languages": True}
        for k, v in self._dropdown_overrides.items():
            if v:
                ctx[k] = v
        return ctx if len(ctx) > 1 else None

    def _emit_action(self, action: str, item_overrides: dict[str, Any] | None) -> None:
        if self._remembered_languages and not (item_overrides or {}).get("translation_engine"):
            remembered = {"override_languages": True, **self._remembered_languages}
            item_overrides = self.controller.merge_task_contexts(remembered, item_overrides)
        dd_ctx = self.current_dropdown_task_context()
        if dd_ctx is not None:
            merged_ov = (
                self.controller.merge_task_contexts(item_overrides, dd_ctx)
                if hasattr(self.controller, "merge_task_contexts")
                else {**(item_overrides or {}), **dd_ctx}
            )
        else:
            merged_ov = item_overrides
        self._on_action(action, merged_ov)

    def rebuild_actions(self, task_context: dict[str, Any] | None = None) -> None:
        """Rebuild action bar rows and Quick Controls dynamically from ``snip_menu_items``."""
        self._apply_bar_theme()
        for r_layout in self._row_layouts.values():
            self._clear_row_layout(r_layout)
        self._action_buttons.clear()
        self._dropdown_overrides.clear()
        self._remembered_languages.clear()
        if self.cb_ocr_engine is not None:
            self.cb_ocr_engine.deleteLater()
        self.mode_switch = None
        self.mode_buttons.clear()
        self._mode_picker_custom_icon_hex = None
        self.btn_run_mode = None
        self._run_mode_show_text = True
        self._selected_mode = normalize_snip_quick_menu_mode(
            self.controller.settings.get("snip_quick_menu_mode", "lens")
        )
        self._run_mode_task_overrides = None
        self.cb_ocr_engine = None
        self.cb_source_lang = None
        self.cb_target_lang = None
        self.btn_ocr_picker = None
        self.btn_swap_languages = None
        self.btn_translate = None
        self.btn_lens = None
        self.btn_ocr = None
        self.btn_grab_ocr = None
        self.btn_grab_result = None
        self.btn_translate_only = None
        self.btn_copy_img = None
        self.btn_save_img = None
        self.btn_reselect = None
        self.btn_cancel = None

        dark = isDarkTheme()
        accent_hex = themeColor().name()
        items = [item for item in load_snip_menu_items(self.controller.settings) if item.get("enabled", True)]
        lang_choices_cache: list[tuple[list[tuple[str, str]], list[tuple[str, str]]]] = []

        has_run_mode = any(str(e.get("action", "")) == "run_mode" for e in items)
        first_action_seen = False
        for entry in items:
            action = str(entry.get("action", "translate"))
            item_row = normalize_snip_menu_row(entry.get("row", 1))
            row_parent = self._row_widgets[item_row]
            row_layout = self._row_layouts[item_row]

            if action in SNIP_MENU_CONTROL_IDS:
                ctrl_widget = self._build_control_widget(
                    entry,
                    row_parent,
                    row_layout,
                    task_context,
                    lang_choices_cache,
                    dark=dark,
                    accent_hex=accent_hex,
                )
                if ctrl_widget is not None:
                    self._action_buttons.setdefault(action, ctrl_widget)
                continue

            label = str(entry.get("label", action))
            show_text = bool(entry.get("show_text", True))
            task_overrides = entry.get("task_settings") if isinstance(entry.get("task_settings"), dict) else None
            has_custom_btn = str(entry.get("button_color", "auto") or "auto") != "auto"
            has_custom_icon = str(entry.get("icon_color", "auto") or "auto") != "auto"
            is_primary = (
                (not has_run_mode)
                and (not first_action_seen)
                and show_text
                and str(entry.get("button_color", "auto") or "auto") in {"auto", "primary"}
            )
            first_action_seen = True
            bg_hex, icon_hex, text_hex = resolve_snip_item_colors(
                entry,
                is_dark=dark,
                is_primary=is_primary,
                accent_hex=accent_hex,
            )
            ico_name = str(entry.get("icon", ""))
            if is_primary and not has_custom_icon:
                icon = load_primary_qta_icon(ico_name)
            elif has_custom_btn or has_custom_icon:
                icon = load_colored_qta_icon(ico_name, icon_hex)
            else:
                icon = load_qta_icon(ico_name)

            if show_text:
                btn: QWidget = (
                    PrimaryPushButton(label, row_parent) if is_primary else PushButton(label, row_parent)
                )
                btn.setIcon(icon)  # type: ignore[attr-defined]
            else:
                btn = ToolButton(icon, row_parent)
                btn.setFixedSize(28, 28)
                btn.setIconSize(QSize(15, 15))
                btn.setToolTip(label)
            if not is_primary or not show_text:
                btn.setToolTip(label)
            if has_custom_btn or str(entry.get("text_color", "auto") or "auto") != "auto":
                self._apply_button_color_qss(btn, bg_hex, text_hex, dark=dark)
            btn.setObjectName(f"snip_action_{action}")
            btn.clicked.connect(  # type: ignore[attr-defined]
                lambda _checked=False, act=action, ov=task_overrides: self._emit_action(act, ov)
            )
            row_layout.addWidget(btn)
            self._action_buttons.setdefault(action, btn)

        seen_non_empty = False
        for row_num in range(1, SNIP_MENU_MAX_ROWS + 1):
            r_layout = self._row_layouts[row_num]
            has_items = r_layout.count() > 0
            if row_num in self._row_seps:
                self._row_seps[row_num].setVisible(has_items and seen_non_empty)
            if has_items:
                r_layout.addStretch(1)
                seen_non_empty = True
            self._row_widgets[row_num].setVisible(has_items)

        self.btn_translate = self._action_buttons.get("translate")
        self.btn_lens = self._action_buttons.get("lens")
        self.btn_ocr = self._action_buttons.get("ocr_only")
        self.btn_grab_ocr = self._action_buttons.get("grab_ocr")
        self.btn_grab_result = self._action_buttons.get("grab_result")
        self.btn_translate_only = self._action_buttons.get("translate_only")
        self.btn_copy_img = self._action_buttons.get("copy_image")
        self.btn_save_img = self._action_buttons.get("save_image")
        self.btn_reselect = self._action_buttons.get("reselect")
        self.btn_cancel = self._action_buttons.get("cancel")
        self._sync_run_mode_button(resize=False)
        self.sync_size()
        self._last_build_sig = self._compute_build_signature(items, task_context)

    def _compute_build_signature(
        self,
        items: list[dict[str, Any]],
        task_context: dict[str, Any] | None,
    ) -> tuple[object, ...]:
        settings = self.controller.settings
        backend_name = self._language_backend_name(task_context)
        backend = self.controller._backends.get(backend_name)
        lang_count = 0
        if backend is not None and hasattr(backend, "available_languages"):
            try:
                lang_count = len(backend.available_languages())
            except Exception:
                lang_count = 0
        has_ocr_picker = any(str(e.get("action", "")) == "ocr_engine_picker" for e in items)
        ocr_sig: tuple[tuple[str, bool], ...] = ()
        if has_ocr_picker:
            ocr_ctrl = getattr(self.controller, "ocr", None)
            avail_fn = getattr(self.controller, "available_ocr_backend_names", None)
            if callable(avail_fn):
                engs = list(avail_fn())
            elif ocr_ctrl is not None and hasattr(ocr_ctrl, "available_engines"):
                engs = list(ocr_ctrl.available_engines())
            else:
                engs = list(OCR_ENGINES)
            if ocr_ctrl is not None and hasattr(ocr_ctrl, "is_ready"):
                ocr_sig = tuple((eng, bool(ocr_ctrl.is_ready(eng))) for eng in engs)
            else:
                ocr_sig = tuple((eng, True) for eng in engs)
        return (
            isDarkTheme(),
            themeColor().name(),
            json.dumps(items, sort_keys=True, ensure_ascii=False),
            backend_name,
            lang_count,
            bool(settings.get("show_language_flags", True)),
            bool(settings.get("show_source_language_codes", True)),
            ocr_sig,
        )

    def _refresh_in_place(self, task_context: dict[str, Any] | None) -> None:
        """Fast-path refresh when cached bar widgets match current config."""
        settings = self.controller.settings
        self._dropdown_overrides.clear()
        self._remembered_languages.clear()

        size_dirty = False
        mode = normalize_snip_quick_menu_mode(settings.get("snip_quick_menu_mode", "lens"))
        if self.mode_buttons or self.btn_run_mode is not None:
            self._selected_mode = mode
            for mid, mbtn in self.mode_buttons.items():
                checked = mid == mode
                mbtn.blockSignals(True)
                mbtn.setChecked(checked)  # type: ignore[attr-defined]
                mbtn.setIcon(self._icon_for_mode_button(mid, checked=checked))  # type: ignore[attr-defined]
                mbtn.blockSignals(False)
            if self.btn_run_mode is not None:
                old_txt = (
                    self.btn_run_mode.text()  # type: ignore[attr-defined]
                    if self._run_mode_show_text and hasattr(self.btn_run_mode, "text")
                    else ""
                )
                self._sync_run_mode_button(resize=False)
                if self._run_mode_show_text and hasattr(self.btn_run_mode, "text"):
                    if self.btn_run_mode.text() != old_txt:  # type: ignore[attr-defined]
                        size_dirty = True

        tctx_lang_on = bool(task_context and task_context.get("override_languages"))
        preferences = self.controller.snip_language_preferences.setdefault(
            self._language_backend_name(task_context), {}
        )
        for key_name, setting_key, fallback, cb in (
            ("source_lang", "sourceLang", "auto", self.cb_source_lang),
            ("target_lang", "targetLang", "en", self.cb_target_lang),
        ):
            if cb is None:
                continue
            cur_val = (
                str(task_context.get(key_name, "") or "").strip()
                if tctx_lang_on and task_context is not None
                else ""
            )
            remembered = preferences.get(key_name, "")
            if not cur_val and remembered and cb.findData(remembered) >= 0:
                cur_val = remembered
                self._remembered_languages[key_name] = remembered
            if not cur_val:
                cur_val = str(settings.get(setting_key, fallback) or fallback)
            idx = cb.findData(cur_val)
            if idx < 0 and cur_val:
                cb.addItem(cur_val, userData=cur_val)
                cb.refresh_completer()
                idx = cb.count() - 1
            if idx >= 0 and cb.currentIndex() != idx:
                cb.blockSignals(True)
                cb.setCurrentIndex(idx)
                cb.blockSignals(False)

        if self.cb_ocr_engine is not None:
            cur_ocr = (
                str(task_context.get("ocr_engine", "") or "").strip()
                if tctx_lang_on and task_context is not None
                else ""
            )
            if not cur_ocr:
                cur_ocr = (
                    str(self.controller.active_ocr_backend_name() or "").strip()
                    if hasattr(self.controller, "active_ocr_backend_name")
                    else str(settings.get("ocr_backend", "Tesseract") or "Tesseract")
                )
            ocr_idx = self.cb_ocr_engine.findData(cur_ocr)
            if ocr_idx >= 0 and self.cb_ocr_engine.currentIndex() != ocr_idx:
                self.cb_ocr_engine.blockSignals(True)
                self.cb_ocr_engine.setCurrentIndex(ocr_idx)
                self.cb_ocr_engine.blockSignals(False)
            if self.btn_ocr_picker is not None:
                cur_text = self.cb_ocr_engine.currentText()
                self.btn_ocr_picker.setToolTip(f"{self._ocr_picker_label}: {cur_text}")
                if self._ocr_picker_show_text and hasattr(self.btn_ocr_picker, "setText"):
                    target_text = f"{self._ocr_picker_label}: {cur_text}"
                    if self.btn_ocr_picker.text() != target_text:  # type: ignore[attr-defined]
                        self.btn_ocr_picker.setText(target_text)  # type: ignore[attr-defined]
                        size_dirty = True

        if size_dirty:
            self.sync_size()

    def ensure_ready(self, task_context: dict[str, Any] | None = None) -> None:
        """Refresh existing bar widgets in place when possible, else rebuild."""
        items = [
            item
            for item in load_snip_menu_items(self.controller.settings)
            if item.get("enabled", True)
        ]
        sig = self._compute_build_signature(items, task_context)
        if self._last_build_sig == sig and self._action_buttons:
            self._refresh_in_place(task_context)
        else:
            self.rebuild_actions(task_context=task_context)


class SnipOverlay(QWidget):
    """Full-screen, semi-transparent overlay on a single monitor.

    The user draws a rubber-band rectangle; on mouse release either a quick
    action bar is shown near the selection or the configured direct action runs.
    Multiple instances are created (one per monitor) and coordinated
    by :class:`~screen_translate.ui.controller.AppController`.
    """

    def __init__(self, controller: AppController, screen_index: int = 0) -> None:
        """Create an overlay for the given screen.

        Args:
            controller: Application controller.
            screen_index: Index into ``QApplication.screens()``.
        """
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.controller = controller
        self.screen_index = screen_index
        self._screen_pixmap: QPixmap | None = None
        self._start: QPoint | None = None
        self._current: QPoint | None = None
        self._active = False
        self._selecting = False
        self._mode = "menu"
        self._task_context: dict[str, Any] | None = None
        self._action_bar_dirty: bool = True

        self.setWindowTitle(f"Snip Overlay (Screen {screen_index + 1})")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowOpacity(1.0)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )

        self.action_bar = _SnipActionBar(controller, self._on_action_chosen, self)
        self.action_bar.hide()

        # Apply geometry of target screen
        screens = QApplication.screens()
        if screen_index < len(screens):
            self.setGeometry(screens[screen_index].geometry())

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start_snip(
        self,
        *,
        mode: str = "menu",
        task_context: dict[str, Any] | None = None,
    ) -> None:
        """Capture the full screen image and display this overlay."""
        screens = QApplication.screens()
        if self.screen_index >= len(screens):
            return

        screen = screens[self.screen_index]
        self._screen_pixmap = screen.grabWindow(0)  # type: ignore[arg-type]
        self._start = None
        self._current = None
        self._selecting = False
        self._active = True
        self._mode = mode
        self._task_context = dict(task_context) if task_context is not None else None
        self._action_bar_dirty = True
        self.action_bar.hide()

        self.setWindowTitle(f"Snip Overlay (Screen {self.screen_index + 1})")
        self.setGeometry(screen.geometry())
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(screen)
        self.update()
        self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        if self._should_show_action_menu():
            QTimer.singleShot(0, self._prepare_action_bar)

    def _prepare_action_bar(self) -> None:
        if not self._active or not self._action_bar_dirty or not self._should_show_action_menu():
            return
        self.action_bar.ensure_ready(task_context=self._task_context)
        self._action_bar_dirty = False

    def cancel(self) -> None:
        """Hide the overlay without capturing."""
        self._active = False
        self._selecting = False
        self._start = None
        self._current = None
        self._screen_pixmap = None
        self._action_bar_dirty = True
        self.action_bar.hide()
        self.hide()

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        """Cancel snip on Escape or run selected mode on Enter/Return."""
        if event.key() == Qt.Key.Key_Escape:
            self._cancel_all()
        elif (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and self.action_bar.isVisible()
            and self.action_bar.btn_run_mode is not None
        ):
            self.action_bar._run_selected_mode()
            event.accept()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        """Record selection start on left button press."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.action_bar.hide()
            self._selecting = True
            self._start = event.pos()
            self._current = event.pos()
            self.update()
        elif event.button() == Qt.MouseButton.RightButton:
            self._cancel_all()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        """Update selection rectangle during drag."""
        if self._selecting and self._start and self._current != event.pos():
            previous = self._selection_rect()
            self._current = event.pos()
            self.update(selection_damage(previous, self._selection_rect()))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        """Finish selection and either show the quick action bar or run directly."""
        if event.button() == Qt.MouseButton.LeftButton and self._selecting and self._start:
            self._selecting = False
            self._current = event.pos()
            sel = self._selection_rect()
            if sel.width() < 4 or sel.height() < 4:
                self._cancel_all()
                return
            if self._should_show_action_menu():
                if self._action_bar_dirty:
                    self.action_bar.ensure_ready(task_context=self._task_context)
                    self._action_bar_dirty = False
                self._position_action_bar(sel)
                self.update()
                return
            default_action = str(self.controller.settings.get("snip_default_action", "translate"))
            chosen = default_action if self._mode == "menu" else self._mode
            self._capture_selection(chosen)

    def _should_show_action_menu(self) -> bool:
        if self._task_context and self._task_context.get("override_after_capture"):
            return bool(self._task_context.get("show_quick_menu", False))
        return self._mode == "menu" and bool(self.controller.settings.get("snip_show_action_menu", True))

    def _position_action_bar(self, sel: QRect) -> None:
        self.action_bar.sync_size()
        bar_w = self.action_bar.width()
        bar_h = self.action_bar.height()
        margin = 8
        bounds = self.rect()

        x = max(margin, min(bounds.width() - bar_w - margin, sel.x()))
        if sel.bottom() + margin + bar_h <= bounds.height():
            y = sel.bottom() + margin
        elif sel.top() - margin - bar_h >= 0:
            y = sel.top() - margin - bar_h
        else:
            y = max(margin, min(bounds.height() - bar_h - margin, sel.bottom() - bar_h - margin))

        self.action_bar.move(x, y)
        self.action_bar.show()
        self.action_bar.raise_()

    def _on_action_chosen(
        self,
        action: str,
        item_task_overrides: dict[str, Any] | None = None,
    ) -> None:
        if action == "cancel":
            self._cancel_all()
            return
        if action == "reselect":
            self.action_bar.hide()
            self._start = None
            self._current = None
            self._selecting = False
            self.update()
            return
        merged_ctx = self.controller.merge_task_contexts(self._task_context, item_task_overrides)
        self._capture_selection(action, task_context=merged_ctx)

    def paintEvent(self, event: object) -> None:
        """Draw screenshot background + semi-transparent mask + selection rect."""
        painter = QPainter(self)

        # Draw screenshot
        if self._screen_pixmap:
            painter.drawPixmap(self.rect(), self._screen_pixmap)

        # Dark semi-transparent overlay
        painter.fillRect(self.rect(), QColor(0, 0, 0, 120))

        # Selection rectangle
        if self._start and self._current:
            sel = self._selection_rect()
            # Clear the selection area (show original screenshot)
            if self._screen_pixmap:
                painter.save()
                painter.setClipRect(sel)
                painter.drawPixmap(self.rect(), self._screen_pixmap)
                painter.restore()
            pen = QPen(QColor(255, 80, 80), 2, Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.drawRect(sel)

        painter.end()

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _selection_rect(self) -> QRect:
        """Return a normalised selection rectangle.

        Returns:
            QRect in widget-local coordinates.
        """
        if not self._start or not self._current:
            return QRect()
        return QRect(self._start, self._current).normalized()

    def _capture_selection(
        self,
        action: str = "translate",
        *,
        task_context: dict[str, Any] | None = None,
    ) -> None:
        """Crop the screen pixmap to the selection and run the chosen action."""
        sel = self._selection_rect()
        if sel.width() < 4 or sel.height() < 4:
            self._cancel_all()
            return

        global_top_left = self.mapToGlobal(sel.topLeft())
        capture_rect = QRect(
            global_top_left.x(),
            global_top_left.y(),
            sel.width(),
            sel.height(),
        )

        # Capture pixmap before hiding overlays
        screen = QApplication.screenAt(capture_rect.center()) or QApplication.primaryScreen()
        run_id = new_ocr_run_id()
        pil_image = None
        if self._screen_pixmap is not None and not self._screen_pixmap.isNull():
            dpr = self._screen_pixmap.devicePixelRatio() or 1.0
            crop_rect = (
                QRect(
                    round(sel.x() * dpr),
                    round(sel.y() * dpr),
                    max(1, round(sel.width() * dpr)),
                    max(1, round(sel.height() * dpr)),
                )
                if dpr != 1.0
                else sel
            )
            cropped = self._screen_pixmap.copy(crop_rect)
            pil_image = pixmap_to_pil(cropped)

        effective_ctx = task_context if task_context is not None else self._task_context
        self._cancel_all(notify_cancelled=False)
        QApplication.processEvents()

        captured_from_pixmap = pil_image is not None
        if pil_image is None:
            pil_image = capture_rect_image(
                capture_rect,
                screen,
                keep_full_image=bool(self.controller.settings.get("keep_image", True)),
                backend=str(self.controller.settings.get("capture_backend", "Auto")),
                run_id=run_id,
            )
        if pil_image:
            play_action_sound(self.controller.settings, "capture", task_context=effective_ctx)
            if (
                captured_from_pixmap
                and bool(self.controller.settings.get("keep_image", True))
                and action not in {"copy_image", "save_image"}
            ):
                save_cropped_image(
                    pil_image,
                    prefix="snip_capture",
                    run_id=run_id,
                    tag="snip_raw",
                    source="snip-overlay",
                )
            if bool(self.controller.settings.get("save_cropped_image", False)) and action not in {"copy_image", "save_image"}:
                save_cropped_image(
                    pil_image,
                    prefix="cropped_snip",
                    run_id=run_id,
                    tag="snip_cropped",
                    source="snip-overlay",
                )
            self.controller.execute_snip_action(
                action,
                pil_image,
                anchor_rect=capture_rect,
                run_id=run_id,
                task_context=effective_ctx,
            )
        else:
            logger.error("Snip capture failed for rect %s", capture_rect.getRect())
            if hasattr(self.controller, "on_snip_cancelled"):
                self.controller.on_snip_cancelled()

    def _cancel_all(self, *, notify_cancelled: bool = True) -> None:
        """Hide all overlays managed by the controller."""
        for overlay in self.controller.snip_overlays:
            overlay.cancel()
        if notify_cancelled and hasattr(self.controller, "on_snip_cancelled"):
            self.controller.on_snip_cancelled()
