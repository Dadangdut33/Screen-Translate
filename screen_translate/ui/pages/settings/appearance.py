"""Appearance settings page."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QMetaObject, QProcess, QRect, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QColorDialog,
    QFontDialog,
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    PushButton,
    SpinBox,
    Theme,
    ToolButton,
    isDarkTheme,
    setTheme,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.ui.widgets import (
    SettingsCardGroup,
    WidgetSettingCard,
    load_qta_icon,
    make_switch_setting_card,
)

from .common import Debouncer, bind_spin

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage

_THEME_OPTIONS: list[str] = ["Dark", "Light"]
logger = logging.getLogger(__name__)


def _is_fusion_style_current(dialog: SettingsPage) -> bool:
    """Return whether the selected Fusion base-style preference matches the live app."""
    app = QApplication.instance()
    if app is None:
        return True
    expected = bool(dialog.s.get("use_fusion_base_style", False))
    current = app.property("useFusionBaseStyle")
    if current is None:
        return True
    return bool(current) == expected


def _needs_restart(dialog: SettingsPage, _theme: str = "") -> bool:
    """Return whether changing the Qt base style still requires an app restart."""
    return not _is_fusion_style_current(dialog)


def apply_live_theme(theme: str) -> None:
    """Apply ``Dark`` or ``Light`` theme immediately across all windows and icons."""
    target_theme = Theme.DARK if str(theme).strip().title() == "Dark" else Theme.LIGHT
    setTheme(target_theme, save=False, lazy=False)
    for top in QApplication.topLevelWidgets():
        top.update()
        for child in top.findChildren(QWidget):
            child.update()


def _update_theme_restart_notice(dialog: SettingsPage, theme: str) -> None:
    """Show or hide the restart notice for appearance changes."""
    notice = getattr(dialog, "_theme_restart_notice", None)
    if notice is None:
        return
    notice.setVisible(_needs_restart(dialog, theme))


def _restart_application(dialog: SettingsPage) -> None:
    """Restart the current application process."""
    app = QApplication.instance()
    program = sys.executable
    arguments = sys.argv[:]

    if getattr(sys, "frozen", False):
        arguments = sys.argv[1:]
    else:
        arguments = ["-m", "screen_translate", *sys.argv[1:]]

    started = QProcess.startDetached(program, arguments)
    if started:
        main_window = getattr(getattr(dialog, "controller", None), "main_window", None)
        if main_window is not None and hasattr(main_window, "_quit_app"):
            QMetaObject.invokeMethod(
                main_window,
                "_quit_app",
                Qt.ConnectionType.QueuedConnection,
            )
        elif app is not None:
            app.quit()
        return

    logger.warning(
        "Could not restart application automatically with program=%s args=%s",
        program,
        arguments,
    )


def on_theme_changed(dialog: SettingsPage, theme: str) -> None:
    """Persist the selected theme and apply it immediately without restarting."""
    dialog.s.set("theme", theme)
    apply_live_theme(theme)
    _update_theme_restart_notice(dialog, theme)


def on_fusion_base_style_changed(dialog: SettingsPage, enabled: bool) -> None:
    """Persist the Fusion base-style preference."""
    dialog.s.set("use_fusion_base_style", enabled)
    theme_combo = getattr(dialog, "_cb_theme", None)
    theme = theme_combo.currentText() if theme_combo is not None else "Dark"
    _update_theme_restart_notice(dialog, theme)


def color_picker_row(dialog: SettingsPage, key: str) -> PushButton:
    """Create a colour-picker button tied to a settings key."""
    btn = PushButton()
    btn.setFixedWidth(60)

    def apply_button_color(color: QColor) -> None:
        btn.setProperty("selectedColor", color)
        btn.setStyleSheet(f"background-color: {color.name()};")

    stored = QColor(str(dialog.s.get(key, "#000000")))
    apply_button_color(stored if stored.isValid() else QColor("#000000"))

    def pick() -> None:
        current = btn.property("selectedColor")
        initial = (
            current
            if isinstance(current, QColor) and current.isValid()
            else QColor("#000000")
        )
        col = QColorDialog.getColor(initial, dialog, "Select Colour")
        if col.isValid():
            dialog.s.set(key, col.name())
            apply_button_color(col)

    btn.clicked.connect(pick)
    return btn


def build_appearance_page(dialog: SettingsPage) -> QWidget:
    """Build the Appearance settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(20)

    grp_theme = SettingsCardGroup("Theme", w)
    dialog._cb_theme = ComboBox()
    dialog._cb_theme.addItems(_THEME_OPTIONS)
    saved_theme = str(dialog.s.get("theme", "Dark"))
    idx_theme = dialog._cb_theme.findText(saved_theme)
    dialog._cb_theme.setCurrentIndex(max(0, idx_theme))
    dialog._cb_theme.currentTextChanged.connect(
        lambda theme: on_theme_changed(dialog, theme)
    )
    grp_theme.addSettingCards(
        [
            WidgetSettingCard(
                load_qta_icon("mdi6.theme-light-dark"),
                "Theme",
                "Choose between the app's Fluent dark and light themes.",
                dialog._cb_theme,
                grp_theme,
            ),
            make_switch_setting_card(
                icon=load_qta_icon("mdi6.palette-swatch-outline"),
                title="Set base style to Fusion",
                content="Use Qt's cross-platform Fusion base style under the Fluent theme. Restart required.",
                checked=bool(dialog.s.get("use_fusion_base_style", False)),
                on_changed=lambda checked: on_fusion_base_style_changed(dialog, checked),
                parent=grp_theme,
            ),
        ]
    )
    vl.addWidget(grp_theme)

    dialog._theme_restart_notice = InfoBar(
        InfoBarIcon.WARNING,
        "Restart Required",
        "Restart the app to apply the Fusion base style change.",
        duration=-1,
        position=InfoBarPosition.NONE,
        parent=w,
        isClosable=False,
    )
    restart_button = PushButton("Restart Now", dialog._theme_restart_notice)
    restart_button.clicked.connect(lambda: _restart_application(dialog))
    dialog._theme_restart_notice.addWidget(restart_button)
    _update_theme_restart_notice(dialog, dialog._cb_theme.currentText())
    vl.addWidget(dialog._theme_restart_notice)

    grp_query = SettingsCardGroup("Query Window", w)
    grp_query.addSettingCards(
        [
            WidgetSettingCard(
                load_qta_icon("mdi6.format-size"),
                "Font size",
                "Adjust the text size used in the query floating window.",
                bind_spin("tb_ex_q_font_size", dialog.s, 6, 72),
                grp_query,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-color-text"),
                "Font color",
                "Choose the query window text color.",
                color_picker_row(dialog, "tb_ex_q_font_color"),
                grp_query,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.palette-outline"),
                "Background color",
                "Choose the query window background color.",
                color_picker_row(dialog, "tb_ex_q_bg_color"),
                grp_query,
            ),
        ]
    )
    vl.addWidget(grp_query)

    grp_result = SettingsCardGroup("Result Window", w)
    grp_result.addSettingCards(
        [
            WidgetSettingCard(
                load_qta_icon("mdi6.format-size"),
                "Font size",
                "Adjust the text size used in the result floating window.",
                bind_spin("tb_ex_res_font_size", dialog.s, 6, 72),
                grp_result,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-color-text"),
                "Font color",
                "Choose the result window text color.",
                color_picker_row(dialog, "tb_ex_res_font_color"),
                grp_result,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.palette-outline"),
                "Background color",
                "Choose the result window background color.",
                color_picker_row(dialog, "tb_ex_res_bg_color"),
                grp_result,
            ),
        ]
    )
    vl.addWidget(grp_result)

    grp_mask = SettingsCardGroup("Mask Window", w)
    grp_mask.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.blur"),
            "Background color",
            "Choose the overlay color used by the mask window.",
            color_picker_row(dialog, "mask_window_bg_color"),
            grp_mask,
        )
    )
    vl.addWidget(grp_mask)
    vl.addWidget(_build_lens_appearance_group(dialog, w))
    vl.addStretch()
    return w


def refresh_lens_overlays(dialog: SettingsPage) -> None:
    """Re-render any open Lens overlays and CaptureWindow Lens view immediately."""
    controller = getattr(dialog, "controller", None)
    if controller is None:
        return
    for overlay in list(getattr(controller, "_lens_overlays", [])):
        if hasattr(overlay, "refresh_style"):
            overlay.refresh_style()
    cw = getattr(controller, "capture_window", None)
    if cw is not None and hasattr(cw, "refresh_lens_style"):
        cw.refresh_lens_style()


class _LensStylePreview(QFrame):
    """Live rendered preview of Lens overlay styling on a subtle checkerboard canvas."""

    def __init__(self, settings: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self.setFixedHeight(84)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        from PIL import Image, ImageDraw

        from screen_translate.core.ocr.base import OCRTextBlock
        from screen_translate.ui.windows.lens_overlay import (
            LensStyle,
            TranslatedBlock,
            render_lens_pixmap,
        )

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        tile = 10
        c1 = QColor(42, 44, 50) if dark else QColor(228, 232, 238)
        c2 = QColor(54, 56, 64) if dark else QColor(242, 245, 249)
        for y in range(0, self.height(), tile):
            for x in range(0, self.width(), tile):
                painter.fillRect(x, y, tile, tile, c1 if ((x // tile + y // tile) % 2 == 0) else c2)

        sample_w = max(240, min(460, self.width() - 24))
        sample_h = max(48, self.height() - 16)
        img = Image.new("RGB", (sample_w, sample_h), (34, 42, 56))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 0, sample_w - 1, sample_h - 1), outline=(72, 86, 110))
        draw.text((14, max(8, sample_h // 2 - 6)), "Original screenshot text", fill=(168, 178, 198))

        blk_rect = OCRTextBlock(
            x=max(10, (sample_w - min(sample_w - 20, 290)) // 2),
            y=8,
            width=min(sample_w - 20, 290),
            height=sample_h - 16,
            text="Original screenshot text",
            confidence=0.99,
        )
        style = LensStyle.from_settings(self._settings)
        pm = render_lens_pixmap(
            img,
            [
                TranslatedBlock(
                    blk_rect,
                    "Translated Lens preview",
                    bg_rgb=(34, 42, 56),
                    fg_rgb=(246, 246, 246),
                )
            ],
            style=style,
        )
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        dest_x = max(0, (self.width() - sample_w) // 2)
        dest_y = max(0, (self.height() - sample_h) // 2)
        painter.drawPixmap(QRect(dest_x, dest_y, sample_w, sample_h), pm)
        border_col = QColor(255, 255, 255, 26) if dark else QColor(0, 0, 0, 24)
        painter.setPen(QPen(border_col, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 6, 6)
        painter.end()


def _make_lens_color_button(
    dialog: SettingsPage,
    key: str,
    title: str,
    on_changed: Callable[[], None],
) -> PushButton:
    default_hex = str(DEFAULTS.get(key, "#ffffff"))
    btn = PushButton()
    btn.setFixedWidth(92)

    def _apply_visual(hex_val: str) -> None:
        col = QColor(hex_val)
        valid = col if col.isValid() else QColor(default_hex)
        btn.setText(valid.name())
        lum = 0.299 * valid.red() + 0.587 * valid.green() + 0.114 * valid.blue()
        fg = "#141414" if lum > 145 else "#f5f5f5"
        btn.setStyleSheet(
            f"PushButton {{ background-color: {valid.name()}; color: {fg}; border-radius: 5px; padding: 4px 8px; }}"
        )

    _apply_visual(str(dialog.s.get(key, default_hex)))

    def _pick() -> None:
        cur = QColor(str(dialog.s.get(key, default_hex)))
        chosen = QColorDialog.getColor(cur if cur.isValid() else QColor(default_hex), dialog, title)
        if chosen.isValid():
            dialog.s.set(key, chosen.name())
            _apply_visual(chosen.name())
            on_changed()

    btn.clicked.connect(_pick)
    btn.setProperty("_apply_visual", _apply_visual)
    return btn


def _build_lens_appearance_group(dialog: SettingsPage, parent: QWidget) -> SettingsCardGroup:
    grp = SettingsCardGroup("Lens Overlay", parent)
    preview = _LensStylePreview(dialog.s, grp)

    def _notify_changed() -> None:
        preview.update()
        refresh_lens_overlays(dialog)

    def _set_bool(key: str, value: bool) -> None:
        dialog.s.set(key, bool(value))
        _notify_changed()

    def _make_pct_spin(key: str, default: float) -> SpinBox:
        spin = SpinBox()
        spin.setRange(0, 100)
        spin.setSuffix("%")
        spin.setValue(max(0, min(100, round(float(dialog.s.get(key, default)) * 100))))

        def _commit() -> None:
            dialog.s.set(key, round(int(spin.value()) / 100.0, 2))
            _notify_changed()

        deb = Debouncer(spin, 180, _commit)
        spin.valueChanged.connect(deb.trigger)
        spin.editingFinished.connect(deb.flush)
        return spin

    def _make_int_spin(key: str, lo: int, hi: int, default: int, suffix: str = " px") -> SpinBox:
        spin = SpinBox()
        spin.setRange(lo, hi)
        if suffix:
            spin.setSuffix(suffix)
        spin.setValue(max(lo, min(hi, int(dialog.s.get(key, default)))))

        def _commit() -> None:
            dialog.s.set(key, int(spin.value()))
            _notify_changed()

        deb = Debouncer(spin, 180, _commit)
        spin.valueChanged.connect(deb.trigger)
        spin.editingFinished.connect(deb.flush)
        return spin

    def _make_choice_combo(
        key: str,
        items: tuple[tuple[str, str], ...],
        default: str,
        *,
        on_select: Callable[[str], None] | None = None,
    ) -> ComboBox:
        combo = ComboBox()
        for label, val in items:
            combo.addItem(label, userData=val)
        saved = str(dialog.s.get(key, default))
        combo.setCurrentIndex(max(0, combo.findData(saved)))

        def _changed(_idx: int) -> None:
            val = str(combo.currentData() or default)
            dialog.s.set(key, val)
            if on_select is not None:
                on_select(val)
            _notify_changed()

        combo.currentIndexChanged.connect(_changed)
        return combo

    preview_holder = QWidget(grp)
    pv_layout = QVBoxLayout(preview_holder)
    pv_layout.setContentsMargins(0, 2, 0, 6)
    pv_layout.setSpacing(4)
    pv_caption = CaptionLabel("Live Preview", preview_holder)
    pv_layout.addWidget(pv_caption)
    pv_layout.addWidget(preview)
    grp.addSettingCard(preview_holder)

    card_text_only = make_switch_setting_card(
        icon=load_qta_icon("mdi6.layers-off-outline"),
        title="Text-only overlay (hide original background)",
        content="Show only translated text blocks over the live screen without the captured screenshot background.",
        checked=bool(dialog.s.get("lens_text_only_overlay", False)),
        on_changed=lambda value: _set_bool("lens_text_only_overlay", value),
        parent=grp,
    )

    combo_block_grouping = _make_choice_combo(
        "lens_block_grouping",
        (
            ("Paragraphs (merge nearby lines)", "paragraph"),
            ("Tight (separate nearby labels)", "tight"),
            ("Separate each line / box", "line"),
        ),
        "paragraph",
    )

    combo_render_quality = _make_choice_combo(
        "lens_render_quality",
        (
            ("Standard (1x)", "standard"),
            ("High — Crisp HiDPI (2x)", "high"),
            ("Ultra (3x)", "ultra"),
        ),
        "high",
    )

    card_expand_boxes = make_switch_setting_card(
        icon=load_qta_icon("mdi6.arrow-expand-horizontal"),
        title="Expand small boxes to fit text",
        content="Allow narrow or short detected text boxes to expand cleanly so translated labels stay readable instead of shrinking or clipping.",
        checked=bool(dialog.s.get("lens_expand_boxes", True)),
        on_changed=lambda value: _set_bool("lens_expand_boxes", value),
        parent=grp,
    )

    # Font family + clear button
    font_row = QWidget(grp)
    font_layout = QHBoxLayout(font_row)
    font_layout.setContentsMargins(0, 0, 0, 0)
    font_layout.setSpacing(6)
    btn_font = PushButton(str(dialog.s.get("lens_font_family", "")) or "Default (System)", font_row)
    btn_font.setIcon(load_qta_icon("mdi6.format-font"))
    btn_font_clear = ToolButton(load_qta_icon("mdi6.restore"), font_row)
    btn_font_clear.setToolTip("Use system default font")

    def _pick_font() -> None:
        current = QFont(str(dialog.s.get("lens_font_family", "")) or QFont().family())
        font, ok = QFontDialog.getFont(current, dialog, "Choose Lens Overlay Font")
        if ok:
            family = font.family().strip()
            dialog.s.set("lens_font_family", family)
            btn_font.setText(family or "Default (System)")
            _notify_changed()

    def _clear_font() -> None:
        dialog.s.set("lens_font_family", "")
        btn_font.setText("Default (System)")
        _notify_changed()

    btn_font.clicked.connect(_pick_font)
    btn_font_clear.clicked.connect(_clear_font)
    font_layout.addWidget(btn_font)
    font_layout.addWidget(btn_font_clear)

    spin_font_size = _make_int_spin("lens_font_size", 8, 72, 14)
    spin_min_font_size = _make_int_spin("lens_min_font_size", 8, 36, 12)

    def _sync_font_size_enabled(mode: str) -> None:
        spin_font_size.setEnabled(mode == "fixed")
        spin_min_font_size.setEnabled(mode != "fixed")

    combo_font_mode = _make_choice_combo(
        "lens_font_size_mode",
        (("Auto-fit to box", "auto"), ("Fixed size", "fixed")),
        "auto",
        on_select=_sync_font_size_enabled,
    )
    _sync_font_size_enabled(str(dialog.s.get("lens_font_size_mode", "auto")))

    # Bold / Italic / Alignment
    text_style_row = QWidget(grp)
    ts_layout = QHBoxLayout(text_style_row)
    ts_layout.setContentsMargins(0, 0, 0, 0)
    ts_layout.setSpacing(10)
    chk_bold = CheckBox("Bold", text_style_row)
    chk_bold.setChecked(bool(dialog.s.get("lens_font_bold", False)))
    chk_bold.toggled.connect(lambda v: _set_bool("lens_font_bold", v))
    chk_italic = CheckBox("Italic", text_style_row)
    chk_italic.setChecked(bool(dialog.s.get("lens_font_italic", False)))
    chk_italic.toggled.connect(lambda v: _set_bool("lens_font_italic", v))
    combo_align = _make_choice_combo(
        "lens_text_align",
        (("Left", "left"), ("Center", "center"), ("Right", "right")),
        "left",
    )
    ts_layout.addWidget(chk_bold)
    ts_layout.addWidget(chk_italic)
    ts_layout.addWidget(combo_align)

    # Text color
    text_color_row = QWidget(grp)
    tc_layout = QHBoxLayout(text_color_row)
    tc_layout.setContentsMargins(0, 0, 0, 0)
    tc_layout.setSpacing(6)
    btn_text_color = _make_lens_color_button(dialog, "lens_text_color", "Choose Lens Text Color", _notify_changed)

    def _sync_text_color_enabled(mode: str) -> None:
        btn_text_color.setEnabled(mode == "custom")

    combo_text_color_mode = _make_choice_combo(
        "lens_text_color_mode",
        (("Auto contrast", "auto"), ("Custom", "custom")),
        "auto",
        on_select=_sync_text_color_enabled,
    )
    _sync_text_color_enabled(str(dialog.s.get("lens_text_color_mode", "auto")))
    tc_layout.addWidget(combo_text_color_mode)
    tc_layout.addWidget(btn_text_color)

    # Box background
    bg_row = QWidget(grp)
    bg_layout = QHBoxLayout(bg_row)
    bg_layout.setContentsMargins(0, 0, 0, 0)
    bg_layout.setSpacing(6)
    btn_bg_color = _make_lens_color_button(dialog, "lens_bg_color", "Choose Lens Box Fill Color", _notify_changed)
    spin_bg_opacity = _make_pct_spin("lens_bg_opacity", 0.94)

    def _sync_bg_enabled(mode: str) -> None:
        btn_bg_color.setEnabled(mode == "custom")

    combo_bg_mode = _make_choice_combo(
        "lens_bg_color_mode",
        (("Auto sampled", "auto"), ("Custom", "custom")),
        "auto",
        on_select=_sync_bg_enabled,
    )
    _sync_bg_enabled(str(dialog.s.get("lens_bg_color_mode", "auto")))
    bg_layout.addWidget(combo_bg_mode)
    bg_layout.addWidget(btn_bg_color)
    bg_layout.addWidget(spin_bg_opacity)

    # Box border style & width
    border_style_row = QWidget(grp)
    bs_layout = QHBoxLayout(border_style_row)
    bs_layout.setContentsMargins(0, 0, 0, 0)
    bs_layout.setSpacing(6)
    spin_border_width = _make_int_spin("lens_border_width", 0, 8, 1)
    spin_border_opacity = _make_pct_spin("lens_border_opacity", 0.25)
    btn_border_color = _make_lens_color_button(dialog, "lens_border_color", "Choose Lens Border Color", _notify_changed)

    def _sync_border_controls(_val: str = "") -> None:
        style_val = str(dialog.s.get("lens_border_style", "solid"))
        has_border = style_val != "none"
        spin_border_width.setEnabled(has_border)
        spin_border_opacity.setEnabled(has_border)
        combo_border_color_mode.setEnabled(has_border)
        btn_border_color.setEnabled(has_border and str(dialog.s.get("lens_border_color_mode", "auto")) == "custom")

    combo_border_style = _make_choice_combo(
        "lens_border_style",
        (
            ("None", "none"),
            ("Solid", "solid"),
            ("Dashed", "dashed"),
            ("Dotted", "dotted"),
            ("Dash-Dot", "dash_dot"),
        ),
        "solid",
        on_select=_sync_border_controls,
    )
    combo_border_color_mode = _make_choice_combo(
        "lens_border_color_mode",
        (("Auto contrast", "auto"), ("Custom", "custom")),
        "auto",
        on_select=_sync_border_controls,
    )
    _sync_border_controls()
    bs_layout.addWidget(combo_border_style)
    bs_layout.addWidget(spin_border_width)

    border_color_row = QWidget(grp)
    bc_layout = QHBoxLayout(border_color_row)
    bc_layout.setContentsMargins(0, 0, 0, 0)
    bc_layout.setSpacing(6)
    bc_layout.addWidget(combo_border_color_mode)
    bc_layout.addWidget(btn_border_color)
    bc_layout.addWidget(spin_border_opacity)

    # Box corner radius & padding
    shape_row = QWidget(grp)
    sh_layout = QHBoxLayout(shape_row)
    sh_layout.setContentsMargins(0, 0, 0, 0)
    sh_layout.setSpacing(8)
    lbl_rad = CaptionLabel("Radius:", shape_row)
    spin_radius = _make_int_spin("lens_corner_radius", 0, 24, 4)
    lbl_pad = CaptionLabel("Padding:", shape_row)
    spin_padding = _make_int_spin("lens_box_padding", 0, 20, 3)
    sh_layout.addWidget(lbl_rad)
    sh_layout.addWidget(spin_radius)
    sh_layout.addWidget(lbl_pad)
    sh_layout.addWidget(spin_padding)

    # Text outline (halo/stroke for transparent text-only mode)
    outline_row = QWidget(grp)
    ol_layout = QHBoxLayout(outline_row)
    ol_layout.setContentsMargins(0, 0, 0, 0)
    ol_layout.setSpacing(6)
    chk_outline = CheckBox("Enable", outline_row)
    btn_outline_color = _make_lens_color_button(
        dialog, "lens_text_outline_color", "Choose Lens Text Outline Color", _notify_changed
    )
    spin_outline_width = _make_int_spin("lens_text_outline_width", 1, 6, 2)

    def _sync_outline_controls(enabled: bool) -> None:
        btn_outline_color.setEnabled(enabled)
        spin_outline_width.setEnabled(enabled)

    outline_enabled = bool(dialog.s.get("lens_text_outline", False))
    chk_outline.setChecked(outline_enabled)
    _sync_outline_controls(outline_enabled)
    def _on_outline_toggled(enabled: bool) -> None:
        flag = bool(enabled)
        dialog.s.set("lens_text_outline", flag)
        _sync_outline_controls(flag)
        _notify_changed()

    chk_outline.toggled.connect(_on_outline_toggled)
    ol_layout.addWidget(chk_outline)
    ol_layout.addWidget(btn_outline_color)
    ol_layout.addWidget(spin_outline_width)

    btn_reset = PushButton("Reset Lens style", grp)
    btn_reset.setIcon(load_qta_icon("mdi6.restore"))

    def _reset_lens_defaults() -> None:
        lens_keys = [key for key in DEFAULTS if key.startswith("lens_")]
        for key in lens_keys:
            dialog.s.set(key, DEFAULTS[key])

        card_text_only.blockSignals(True)
        card_text_only.setChecked(bool(DEFAULTS["lens_text_only_overlay"]))
        card_text_only.blockSignals(False)

        card_expand_boxes.blockSignals(True)
        card_expand_boxes.setChecked(bool(DEFAULTS["lens_expand_boxes"]))
        card_expand_boxes.blockSignals(False)

        btn_font.setText(str(DEFAULTS["lens_font_family"]) or "Default (System)")
        for combo, key in (
            (combo_render_quality, "lens_render_quality"),
            (combo_block_grouping, "lens_block_grouping"),
            (combo_font_mode, "lens_font_size_mode"),
            (combo_align, "lens_text_align"),
            (combo_text_color_mode, "lens_text_color_mode"),
            (combo_bg_mode, "lens_bg_color_mode"),
            (combo_border_style, "lens_border_style"),
            (combo_border_color_mode, "lens_border_color_mode"),
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, combo.findData(DEFAULTS[key])))
            combo.blockSignals(False)

        for chk, key in (
            (chk_bold, "lens_font_bold"),
            (chk_italic, "lens_font_italic"),
            (chk_outline, "lens_text_outline"),
        ):
            chk.blockSignals(True)
            chk.setChecked(bool(DEFAULTS[key]))
            chk.blockSignals(False)

        for spin, val in (
            (spin_font_size, int(DEFAULTS["lens_font_size"])),
            (spin_min_font_size, int(DEFAULTS["lens_min_font_size"])),
            (spin_bg_opacity, round(float(DEFAULTS["lens_bg_opacity"]) * 100)),
            (spin_border_width, int(DEFAULTS["lens_border_width"])),
            (spin_border_opacity, round(float(DEFAULTS["lens_border_opacity"]) * 100)),
            (spin_radius, int(DEFAULTS["lens_corner_radius"])),
            (spin_padding, int(DEFAULTS["lens_box_padding"])),
            (spin_outline_width, int(DEFAULTS["lens_text_outline_width"])),
        ):
            spin.blockSignals(True)
            spin.setValue(val)
            spin.blockSignals(False)

        for btn, key in (
            (btn_text_color, "lens_text_color"),
            (btn_bg_color, "lens_bg_color"),
            (btn_border_color, "lens_border_color"),
            (btn_outline_color, "lens_text_outline_color"),
        ):
            apply_fn = btn.property("_apply_visual")
            if callable(apply_fn):
                apply_fn(str(DEFAULTS[key]))

        _sync_font_size_enabled(str(DEFAULTS["lens_font_size_mode"]))
        _sync_text_color_enabled(str(DEFAULTS["lens_text_color_mode"]))
        _sync_bg_enabled(str(DEFAULTS["lens_bg_color_mode"]))
        _sync_border_controls()
        _sync_outline_controls(bool(DEFAULTS["lens_text_outline"]))
        _notify_changed()

    btn_reset.clicked.connect(_reset_lens_defaults)

    grp.addSettingCards(
        [
            card_text_only,
            WidgetSettingCard(
                load_qta_icon("mdi6.format-list-group"),
                "Text block grouping",
                "Control whether nearby lines merge into one box or render as separate overlay boxes on the next Lens capture.",
                combo_block_grouping,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.high-definition"),
                "Render quality",
                "Supersample Lens overlays at 2x or 3x resolution so small separated lines stay sharp instead of blurry.",
                combo_render_quality,
                grp,
            ),
            card_expand_boxes,
            WidgetSettingCard(
                load_qta_icon("mdi6.format-font"),
                "Font family",
                "Choose the font family used for translated text blocks in Lens mode.",
                font_row,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-size"),
                "Font sizing",
                "Automatically fit each block to its box or use a fixed pixel size.",
                combo_font_mode,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-font-size-increase"),
                "Minimum auto-fit font size",
                "Smallest pixel size used in Auto-fit mode so small separated lines stay crisp and readable.",
                spin_min_font_size,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.numeric"),
                "Fixed font size",
                "Pixel size used when Font sizing is set to Fixed size.",
                spin_font_size,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-bold"),
                "Text style & alignment",
                "Toggle bold/italic weight and horizontal alignment inside translated blocks.",
                text_style_row,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-color-text"),
                "Text color",
                "Auto-contrast text or pick a custom color.",
                text_color_row,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-color-fill"),
                "Box fill color & opacity",
                "Use sampled screenshot background colors or a custom fill and transparency (0% = no fill).",
                bg_row,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.border-style"),
                "Box border style & width",
                "Choose None, Solid, Dashed, Dotted, or Dash-Dot borders and stroke width.",
                border_style_row,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.border-color"),
                "Box border color & opacity",
                "Auto-contrast border or custom stroke color and opacity.",
                border_color_row,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.rounded-corner"),
                "Box corner radius & padding",
                "Control corner rounding and inner padding around translated text.",
                shape_row,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.format-text-variant-outline"),
                "Text outline",
                "Add an outline around translated text for crisp readability in text-only mode.",
                outline_row,
                grp,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.restore"),
                "Reset Lens appearance",
                "Restore all Lens text, box, border, and overlay options back to defaults.",
                btn_reset,
                grp,
            ),
        ]
    )
    return grp
