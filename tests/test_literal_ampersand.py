"""Tests for app-wide literal '&' rendering via LiteralAmpersandProxyStyle."""

from __future__ import annotations

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QFontMetrics, QPainter, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QCommonStyle,
    QGroupBox,
    QMenu,
    QStyle,
    QStyleOption,
    QStyleOptionMenuItem,
    QStyleOptionSlider,
    QStyleOptionViewItem,
)
from qfluentwidgets import CheckBox, ComboBox, PrimaryPushButton, PushButton

from screen_translate.ui.literal_ampersand import (
    LiteralAmpersandProxyStyle,
    install_literal_ampersand_style,
)


class _SpyCommonStyle(QCommonStyle):
    def __init__(self) -> None:
        super().__init__()
        self.drawn_item_text: list[tuple[int, str | None]] = []
        self.drawn_menu_items: list[str] = []

    def drawItemText(  # type: ignore[override]
        self, painter, rect, flags, pal, enabled, text, textRole=QPalette.ColorRole.NoRole
    ) -> None:
        self.drawn_item_text.append((int(flags), text))
        super().drawItemText(painter, rect, flags, pal, enabled, text, textRole)

    def drawControl(self, element, opt, painter, widget=None) -> None:  # type: ignore[override]
        if element == QStyle.ControlElement.CE_MenuItem and isinstance(opt, QStyleOptionMenuItem):
            self.drawn_menu_items.append(opt.text)
        super().drawControl(element, opt, painter, widget)


def test_install_literal_ampersand_style_is_idempotent(app) -> None:
    install_literal_ampersand_style(app)
    first_style = app.style()
    assert isinstance(first_style, LiteralAmpersandProxyStyle)

    install_literal_ampersand_style(app)
    assert app.style() is first_style
    assert app.style().styleHint(QStyle.StyleHint.SH_UnderlineShortcut) == 0


def test_literal_ampersand_combo_and_buttons_preserve_width_and_render(app) -> None:
    install_literal_ampersand_style(app)

    cb = ComboBox()
    cb.addItem("Standard (Pill & preview)")
    cb.setCurrentIndex(0)
    assert cb.currentText() == "Standard (Pill & preview)"

    cb_no_amp = ComboBox()
    cb_no_amp.addItem("Standard (Pill preview)")
    cb_no_amp.setCurrentIndex(0)
    assert cb.sizeHint().width() > cb_no_amp.sizeHint().width()

    btn = PushButton("Snip & Translate")
    btn_no_amp = PushButton("Snip Translate")
    assert btn.text() == "Snip & Translate"
    assert btn.sizeHint().width() > btn_no_amp.sizeHint().width()

    pbtn = PrimaryPushButton("Next: OS & Capture ->")
    assert pbtn.text() == "Next: OS & Capture ->"

    chk = CheckBox("Include API keys & credentials")
    chk_no_amp = CheckBox("Include API keys credentials")
    assert chk.text() == "Include API keys & credentials"
    assert chk.sizeHint().width() > chk_no_amp.sizeHint().width()

    gb = QGroupBox("Step 2: Languages & Models")
    assert gb.title() == "Step 2: Languages & Models"

    for widget in (cb, btn, pbtn, chk, gb):
        widget.adjustSize()
        pm = QPixmap(widget.size())
        widget.render(pm)
        assert not pm.isNull()


def test_proxy_style_strips_mnemonic_flags_and_escapes_qmenu_items(app) -> None:
    install_literal_ampersand_style(app)
    style = app.style()
    assert isinstance(style, LiteralAmpersandProxyStyle)

    fm = QFontMetrics(app.font())
    rect_with_mask = style.itemTextRect(
        fm,
        QRect(0, 0, 400, 40),
        int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextShowMnemonic),
        True,
        "A & B",
    )
    assert rect_with_mask.width() == fm.size(int(Qt.AlignmentFlag.AlignLeft), "A & B").width()

    spy_base = _SpyCommonStyle()
    proxy = LiteralAmpersandProxyStyle(spy_base)
    pm = QPixmap(140, 32)
    painter = QPainter(pm)
    try:
        flags = int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextShowMnemonic)
        proxy.drawItemText(painter, QRect(0, 0, 140, 32), flags, QPalette(), True, "A & B")
        assert spy_base.drawn_item_text == [(int(Qt.AlignmentFlag.AlignCenter), "A & B")]

        opt = QStyleOptionMenuItem()
        opt.text = "Capture & Translate"
        opt.rect = QRect(0, 0, 140, 28)
        proxy.drawControl(QStyle.ControlElement.CE_MenuItem, opt, painter, None)
        assert spy_base.drawn_menu_items == ["Capture && Translate"]
        assert opt.text == "Capture & Translate"
    finally:
        painter.end()

    menu = QMenu()
    act = menu.addAction("Capture & Translate")
    assert act is not None and act.text() == "Capture & Translate"
    assert not menu.grab().isNull()


def test_proxy_style_ignores_mismatched_style_option_types(app) -> None:
    install_literal_ampersand_style(app)
    style = app.style()
    assert isinstance(style, LiteralAmpersandProxyStyle)

    # Simulate SIP reusing a QStyleOptionViewItem wrapper around a stack QStyleOptionSlider
    bad_opt = QStyleOptionViewItem()
    bad_opt.type = int(QStyleOption.OptionType.SO_Slider.value)
    bad_opt.text = "Should not be inspected"

    sz = style.sizeFromContents(QStyle.ContentsType.CT_ScrollBar, bad_opt, bad_opt.rect.size(), None)
    assert sz.isValid() or (sz.width() >= 0 and sz.height() >= 0)

    sz_btn = style.sizeFromContents(QStyle.ContentsType.CT_PushButton, bad_opt, bad_opt.rect.size(), None)
    assert sz_btn.width() >= 0 and sz_btn.height() >= 0

    bad_complex = QStyleOptionSlider()
    bad_complex.rect = QRect(0, 0, 120, 40)
    rect = style.subControlRect(QStyle.ComplexControl.CC_GroupBox, bad_complex, QStyle.SubControl.SC_GroupBoxLabel, None)
    assert rect is not None

    pm = QPixmap(80, 24)
    painter = QPainter(pm)
    try:
        style.drawControl(QStyle.ControlElement.CE_MenuItem, bad_opt, painter, None)
    finally:
        painter.end()


def test_literal_ampersand_style_renders_settings_and_ocr_images_without_crash(app, monkeypatch, tmp_path) -> None:
    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.ocr_images_page import OCRImagesPage
    from screen_translate.ui.pages.settings_page import SettingsPage

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    install_literal_ampersand_style(app)

    ctrl = AppController(SettingsManager())
    page = SettingsPage(ctrl)
    imgs = OCRImagesPage()
    try:
        page.resize(900, 620)
        page.show()
        for tab in ("General", "Capture", "OCR", "OCR Key Override"):
            page.open_page(tab)
            app.processEvents()
            assert not page.grab().isNull()

        imgs.resize(900, 620)
        imgs.show()
        imgs.refresh_gallery()
        app.processEvents()
        assert not imgs.grab().isNull()
    finally:
        imgs.close()
        imgs.deleteLater()
        page.close()
        page.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()
