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
    assert defaults.text_only_overlay is bool(settings_module.DEFAULTS["lens_text_only_overlay"])
    assert defaults.border_style == "solid"
    assert defaults.font_size_mode == "auto"

    s.set("lens_text_only_overlay", not defaults.text_only_overlay)
    s.set("lens_border_style", "dotted")
    s.set("lens_font_size", 500)
    s.set("lens_bg_opacity", 2.5)
    s.set("lens_text_color", "not-a-color")
    s.set("lens_text_align", "center")

    custom = LensStyle.from_settings(s)
    assert custom.text_only_overlay is (not defaults.text_only_overlay)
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
    scale = text_only_pm.devicePixelRatio()
    text_only_qimg = text_only_pm.toImage()
    corner_only = text_only_qimg.pixelColor(2, 2)
    assert corner_only.alpha() == 0
    # Pixel inside translated box is painted
    inside = text_only_qimg.pixelColor(round(80 * scale), round(50 * scale))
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


def test_merge_adjacent_blocks_grouping_modes() -> None:
    from screen_translate.core.ocr.runtime_worker import _merge_adjacent_blocks

    # Two stacked UI lines ("frontier conquest" height=24, gap=8 -> 0.33*line_h, "closed" height=22)
    sample = [
        {"x": 10, "y": 10, "width": 180, "height": 24, "text": "frontier conquest", "confidence": 0.96},
        {"x": 10, "y": 42, "width": 80, "height": 22, "text": "closed", "confidence": 0.94},
    ]

    para = _merge_adjacent_blocks([dict(b) for b in sample], "paragraph")
    assert len(para) == 1
    assert para[0]["text"] == "frontier conquest\nclosed"

    tight = _merge_adjacent_blocks([dict(b) for b in sample], "tight")
    assert len(tight) == 2
    assert [b["text"] for b in tight] == ["frontier conquest", "closed"]

    line = _merge_adjacent_blocks([dict(b) for b in sample], "line")
    assert len(line) == 2
    assert [b["text"] for b in line] == ["frontier conquest", "closed"]


def test_tesseract_data_block_grouping_modes() -> None:
    from screen_translate.core.ocr.tesseract import _group_tesseract_data_blocks

    data = {
        "text": ["frontier", "conquest", "closed"],
        "left": [10, 95, 10],
        "top": [10, 10, 44],
        "width": [75, 85, 70],
        "height": [24, 24, 22],
        "conf": [95, 94, 93],
        "block_num": [1, 1, 1],
        "par_num": [1, 1, 1],
        "line_num": [1, 1, 2],
    }

    para = _group_tesseract_data_blocks(data, 400, 200, block_grouping="paragraph")
    assert len(para) == 1
    assert para[0].text == "frontier conquest\nclosed"

    tight = _group_tesseract_data_blocks(data, 400, 200, block_grouping="tight")
    assert len(tight) == 2
    assert [b.text for b in tight] == ["frontier conquest", "closed"]

    line = _group_tesseract_data_blocks(data, 400, 200, block_grouping="line")
    assert len(line) == 2
    assert [b.text for b in line] == ["frontier conquest", "closed"]


def test_lens_overlay_hold_to_dictionary_ignores_quick_click(app, monkeypatch, tmp_path) -> None:
    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent

    from screen_translate.ui.windows.lens_overlay import LensOverlayWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    img, blocks = _sample_block()
    lookups: list[str] = []
    fake_ctrl = SimpleNamespace(
        settings=s,
        main_window=None,
        capture_window=None,
        _lens_overlays=[],
        dictionary_hover_mode=lambda: True,
        lookup_dictionary_word=lambda word, **_kw: lookups.append(word),
    )
    overlay = LensOverlayWindow(fake_ctrl, img, blocks)  # type: ignore[arg-type]
    try:
        hit = overlay._word_hits_translated[0]
        local_pt = QPointF(
            hit.norm_rect.center().x() * overlay._image_label.width(),
            hit.norm_rect.center().y() * overlay._image_label.height(),
        )
        press_ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            local_pt,
            local_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        rel_ev = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            local_pt,
            local_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )

        # Quick click must NOT trigger dictionary lookup
        overlay._drag_press(press_ev)
        assert overlay._hold_timer.isActive() is True
        overlay._drag_release(rel_ev)
        assert overlay._hold_timer.isActive() is False
        assert lookups == []

        # Holding past _hold_duration_ms DOES trigger dictionary lookup
        overlay._drag_press(press_ev)
        overlay._hold_started_at -= 1.0
        overlay._on_hold_tick()
        assert lookups == ["Hello"]
        overlay._drag_release(rel_ev)
    finally:
        overlay.close()
        app.processEvents()


def test_snip_hides_and_restores_capture_and_lens_overlays(app, monkeypatch, tmp_path) -> None:
    from screen_translate.ui.controller import AppController

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    ctrl = SimpleNamespace(
        settings=s,
        capture_window=QWidget(),
        _lens_overlays=[],
        _snip_hidden_capture_window=False,
        _snip_hidden_lens_overlays=[],
    )
    ctrl.capture_window.show()

    overlay = QWidget()
    overlay._toolbar = QWidget()
    overlay.show()
    ctrl._lens_overlays.append(overlay)

    assert AppController._hide_overlays_for_snip(ctrl) is True  # type: ignore[arg-type]
    assert not ctrl.capture_window.isVisible()
    assert not overlay.isVisible()

    # Cancelling restores both
    AppController.on_snip_cancelled(ctrl)  # type: ignore[arg-type]
    assert ctrl.capture_window.isVisible()
    assert overlay.isVisible()

    # Completing closes previously open Lens overlay and keeps capture window hidden
    assert AppController._hide_overlays_for_snip(ctrl) is True  # type: ignore[arg-type]
    closed_calls: list[str] = []
    orig_close = overlay.close
    overlay.close = lambda: (closed_calls.append("closed"), orig_close())[1]  # type: ignore[method-assign]
    AppController.on_snip_completed(ctrl)  # type: ignore[arg-type]
    assert not ctrl.capture_window.isVisible()
    assert closed_calls == ["closed"]

    ctrl.capture_window.deleteLater()
    overlay._toolbar.deleteLater()
    overlay.deleteLater()
    app.processEvents()


def test_lens_render_quality_supersampling_and_small_box_expansion(app) -> None:
    from PyQt6.QtCore import Qt

    from screen_translate.ui.windows.lens_overlay import _layout_lens_block

    img, blocks = _sample_block()
    for quality, expected_scale in (("standard", 1.0), ("high", 2.0), ("ultra", 3.0)):
        pm = render_lens_pixmap(img, blocks, style=LensStyle(render_quality=quality))
        assert pm.devicePixelRatio() == expected_scale
        assert pm.width() == round(img.width * expected_scale)
        assert pm.height() == round(img.height * expected_scale)

    # Small single-line block expands cleanly and enforces min_font_size floor
    small_blk = OCRTextBlock(x=20, y=20, width=55, height=13, text="closed", confidence=0.95)
    style = LensStyle(min_font_size=14, expand_boxes=True)
    flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    draw_rect, _text_rect, font = _layout_lens_block(
        small_blk,
        "Currently closed",
        300,
        120,
        "",
        style,
        flags,
    )
    assert font.pixelSize() >= 14
    assert draw_rect.width() > small_blk.width
    assert draw_rect.right() < 300
    assert draw_rect.bottom() < 120


def test_lens_stacked_lines_do_not_overlap(app) -> None:
    from PyQt6.QtCore import Qt

    from screen_translate.ui.windows.lens_overlay import _layout_all_lens_blocks

    # 4 tightly stacked lines matching screenshot (height=15, pitch=17)
    raw = [
        (10, 8, 170, 15, "# runtime project files", "# berkas proyek runtime"),
        (10, 25, 48, 15, "*.pyc", "*.pyc"),
        (10, 42, 52, 15, "build/", "build/"),
        (10, 59, 46, 15, "dist/", "dist/"),
    ]
    blocks = [
        TranslatedBlock(
            OCRTextBlock(x=x, y=y, width=w, height=h, text=orig, confidence=0.95),
            trans,
            bg_rgb=(20, 20, 20),
            fg_rgb=(240, 240, 240),
        )
        for x, y, w, h, orig, trans in raw
    ]
    style = LensStyle(
        text_only_overlay=True,
        min_font_size=14,
        expand_boxes=True,
        border_style="dashed",
        border_width=1,
    )
    flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    laid_out = _layout_all_lens_blocks(blocks, 260, 140, "", style, flags)
    assert len(laid_out) == 4
    rects = [entry[2] for entry in laid_out]
    for i in range(len(rects) - 1):
        assert rects[i].bottom() < rects[i + 1].top()
    assert rects[-1].bottom() < 140


def test_snip_cancel_restores_hidden_query_result_and_main_windows(app, tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from screen_translate.config import settings as settings_mod
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.controller import AppController

    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.controller.preferred_interactive_snip_backend", lambda: None)

    s = SettingsManager()
    s.set("hide_mw_on_cap", True)
    s.set("hide_ex_qw_on_cap", True)
    s.set("hide_ex_resw_on_cap", True)
    s.set("hide_capture_window_on_snip", False)

    ctrl = AppController(s)
    monkeypatch.setattr(ctrl, "capture_unavailable_reason", lambda *_a, **_kw: "")
    monkeypatch.setattr(ctrl, "sync_screen_overlays", lambda: None)

    class _DummyDetached:
        def __init__(self, visible: bool) -> None:
            self._visible = visible
            self._controls_bar = None

        def isVisible(self) -> bool:
            return self._visible

        def setVisible(self, visible: bool) -> None:
            self._visible = bool(visible)

        def isMinimized(self) -> bool:
            return False

        def raise_(self) -> None:
            pass

    class _DummyMain:
        def __init__(self) -> None:
            self._visible = True

        def isVisible(self) -> bool:
            return self._visible

        def hide(self) -> None:
            self._visible = False

        def show_and_raise(self) -> None:
            self._visible = True

    qw = _DummyDetached(visible=True)
    rw = _DummyDetached(visible=False)  # Manually hidden beforehand — must stay hidden on cancel
    mw = _DummyMain()
    ctrl.query_window = qw  # type: ignore[assignment]
    ctrl.result_window = rw  # type: ignore[assignment]
    ctrl.main_window = mw  # type: ignore[assignment]
    fake_overlay = SimpleNamespace(start_snip=Mock(), cancel=Mock())
    ctrl.snip_overlays = [fake_overlay]  # type: ignore[list-item]

    try:
        assert ctrl.start_snip_capture(mode="menu") is True
        assert mw.isVisible() is False
        assert qw.isVisible() is False
        assert rw.isVisible() is False

        # Cancel snip -> previously visible query_window & main_window return; rw stays hidden
        ctrl.on_snip_cancelled()
        assert mw.isVisible() is True
        assert qw.isVisible() is True
        assert rw.isVisible() is False

        # When both detached windows are visible before snip, cancelling restores both
        rw.setVisible(True)
        assert ctrl.start_snip_capture(mode="menu") is True
        assert qw.isVisible() is False
        assert rw.isVisible() is False
        ctrl.on_snip_cancelled()
        assert qw.isVisible() is True
        assert rw.isVisible() is True
    finally:
        ctrl.shutdown()
