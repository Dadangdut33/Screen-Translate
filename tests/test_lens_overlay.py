"""Tests for Lens overlay text-only rendering and style customization."""

from __future__ import annotations

from types import SimpleNamespace

from PIL import Image
from PyQt6.QtWidgets import QWidget

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.ui.pages.settings.appearance import build_appearance_page
from screen_translate.ui.windows.lens_overlay import (
    LensStyle,
    TranslatedBlock,
    compute_lens_word_hits,
    render_lens_pixmap,
)


def _sample_block() -> tuple[Image.Image, list[TranslatedBlock]]:
    img = Image.new("RGB", (240, 120), (30, 80, 140))
    blk = OCRTextBlock(x=40, y=30, width=160, height=40, text="Original text", confidence=0.95)
    return img, [
        TranslatedBlock(
            block=blk,
            translated_text="Hello world",
            bg_rgb=(20, 20, 24),
            fg_rgb=(246, 246, 246),
        )
    ]


def test_lens_style_from_settings_clamps_and_validates(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    defaults = LensStyle.from_settings(s)
    assert defaults.text_only_overlay is False
    assert defaults.border_style == "solid"
    assert defaults.font_size_mode == "auto"

    s.set("lens_text_only_overlay", True)
    s.set("lens_border_style", "dotted")
    s.set("lens_font_size", 500)
    s.set("lens_bg_opacity", 2.5)
    s.set("lens_text_color", "not-a-color")
    s.set("lens_text_align", "center")

    custom = LensStyle.from_settings(s)
    assert custom.text_only_overlay is True
    assert custom.border_style == "dotted"
    assert custom.font_size == 72
    assert custom.bg_opacity == 1.0
    assert custom.text_color == "#f6f6f6"
    assert custom.text_align == "center"


def test_render_lens_pixmap_text_only_has_transparent_background(app) -> None:
    img, blocks = _sample_block()

    full_pm = render_lens_pixmap(img, blocks, style=LensStyle(text_only_overlay=False))
    full_qimg = full_pm.toImage()
    # Corner pixel outside block retains original screenshot color (30, 80, 140)
    corner_full = full_qimg.pixelColor(2, 2)
    assert corner_full.alpha() == 255
    assert (corner_full.red(), corner_full.green(), corner_full.blue()) == (30, 80, 140)

    text_only_pm = render_lens_pixmap(img, blocks, style=LensStyle(text_only_overlay=True))
    text_only_qimg = text_only_pm.toImage()
    corner_only = text_only_qimg.pixelColor(2, 2)
    assert corner_only.alpha() == 0
    # Pixel inside translated box is painted
    inside = text_only_qimg.pixelColor(80, 50)
    assert inside.alpha() > 0


def test_render_lens_pixmap_custom_borders_colors_and_outline(app) -> None:
    img, blocks = _sample_block()
    for border_style in ("none", "solid", "dashed", "dotted", "dash_dot"):
        style = LensStyle(
            text_only_overlay=True,
            font_size_mode="fixed",
            font_size=16,
            font_bold=True,
            font_italic=True,
            text_align="center",
            text_color_mode="custom",
            text_color="#ffdd55",
            bg_color_mode="custom",
            bg_color="#112233",
            bg_opacity=0.0 if border_style == "none" else 0.75,
            border_style=border_style,
            border_width=2,
            border_color_mode="custom",
            border_color="#38bdf8",
            border_opacity=0.9,
            corner_radius=8,
            box_padding=5,
            text_outline=True,
            text_outline_color="#000000",
            text_outline_width=2,
        )
        pm = render_lens_pixmap(img, blocks, style=style)
        assert not pm.isNull()
        hits = compute_lens_word_hits(img.width, img.height, blocks, style=style)
        assert [h.word for h in hits] == ["Hello", "world"]


def test_appearance_settings_builds_lens_overlay_section(app, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    dummy = QWidget()
    fake_dialog = SimpleNamespace(
        s=s,
        controller=SimpleNamespace(settings=s, _lens_overlays=[], capture_window=None, main_window=None),
        window=dummy.window,
        isVisible=dummy.isVisible,
        findChildren=dummy.findChildren,
    )
    page = build_appearance_page(fake_dialog)  # type: ignore[arg-type]
    assert page is not None
    titles = [lbl.text() for lbl in page.findChildren(QWidget) if hasattr(lbl, "text") and callable(lbl.text)]
    assert "Text-only overlay (hide original background)" in " ".join(titles) or "Reset Lens style" in titles
    dummy.deleteLater()
    page.deleteLater()
