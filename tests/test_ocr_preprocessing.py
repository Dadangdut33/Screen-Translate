"""Tests for per-engine OCR image preprocessing pipeline and Fluent settings card."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.ocr.preprocessing import (
    OCRPreprocessingConfig,
    default_preprocessing_config,
    load_ocr_preprocessing_config,
    preprocess_ocr_image,
    remap_ocr_blocks,
    save_ocr_preprocessing_config,
)
from screen_translate.ui.widgets.ocr_preprocessing import OCRPreprocessingCard


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_default_preprocessing_enabled_only_for_tesseract() -> None:
    assert default_preprocessing_config("Tesseract").enabled is True
    for engine in ("PaddleOCR", "EasyOCR", "Unlimited OCR", "Vision LLM"):
        assert default_preprocessing_config(engine).enabled is False


def test_save_and_load_preprocessing_syncs_legacy_tesseract_keys(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()

    cfg = OCRPreprocessingConfig(
        enabled=True,
        grayscale=True,
        sharpen=True,
        binarize=True,
        contour_crop=True,
        scale=2.0,
        background_mode="Dark",
        save_debug=True,
    )
    save_ocr_preprocessing_config(s, "Tesseract", cfg)
    loaded = load_ocr_preprocessing_config(s, "Tesseract")
    assert loaded == cfg
    assert s.get("enhance_with_grayscale") is True
    assert s.get("enhance_with_cv2_contour") is True
    assert s.get("save_cv2_contour_image") is True
    assert s.get("enhance_background") == "Dark"

    # Non-Tesseract engine remains off by default and independent
    assert load_ocr_preprocessing_config(s, "PaddleOCR").enabled is False
    paddle_cfg = OCRPreprocessingConfig(enabled=True, scale=1.5, grayscale=True, sharpen=False)
    save_ocr_preprocessing_config(s, "PaddleOCR", paddle_cfg)
    assert load_ocr_preprocessing_config(s, "PaddleOCR").scale == 1.5
    assert load_ocr_preprocessing_config(s, "EasyOCR").enabled is False


def test_preprocess_upscale_binarize_and_remap_blocks() -> None:
    img = Image.new("RGB", (200, 100), (245, 245, 245))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 30, 120, 60], fill=(20, 20, 20))

    cfg = OCRPreprocessingConfig(
        enabled=True,
        grayscale=True,
        binarize=True,
        contour_crop=True,
        scale=2.0,
        background_mode="Light",
    )
    prep = preprocess_ocr_image(img, cfg, engine="PaddleOCR", save_debug=False)
    assert prep.applied is True
    assert prep.scale == 2.0
    assert prep.offset_x > 0 and prep.offset_y > 0

    # Block detected at (10, 10, 40, 20) in 2x cropped image should map back to original space
    remapped = remap_ocr_blocks(
        [OCRTextBlock(x=10, y=10, width=40, height=20, text="Hello", confidence=0.95)],
        prep,
        img.width,
        img.height,
    )
    assert len(remapped) == 1
    blk = remapped[0]
    assert blk.x == 5 + prep.offset_x
    assert blk.y == 5 + prep.offset_y
    assert blk.width == 20
    assert blk.height == 10


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_ocr_preprocessing_card_readiness_gate_and_presets(
    qapp: QApplication, monkeypatch, tmp_path: Path, theme: Theme
) -> None:
    setTheme(theme)
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / f"settings_{theme.name}.ini"))
    s = SettingsManager()

    card = OCRPreprocessingCard("PaddleOCR", s)
    card.resize(620, 360)
    card.show()
    qapp.processEvents()

    # Default off for PaddleOCR
    assert not card.enable_switch.isChecked()
    assert not card.body_widget.isVisible()

    # Gated when engine is not installed/ready
    card.set_engine_ready(False)
    qapp.processEvents()
    assert not card.enable_switch.isEnabled()
    assert "Install or configure PaddleOCR first" in card.status_lbl.text()

    # Enabled once engine is ready
    card.set_engine_ready(True)
    qapp.processEvents()
    assert card.enable_switch.isEnabled()

    # Toggle on -> body expands and preview pixmaps are populated
    card.enable_switch.setChecked(True)
    qapp.processEvents()
    assert card.body_widget.isVisible()
    assert card.before_img_lbl.pixmap() is not None and not card.before_img_lbl.pixmap().isNull()
    assert card.after_img_lbl.pixmap() is not None and not card.after_img_lbl.pixmap().isNull()

    # Click High Contrast / Dark UI preset
    card.preset_dark_btn.click()
    qapp.processEvents()
    loaded = load_ocr_preprocessing_config(s, "PaddleOCR")
    assert loaded.enabled is True
    assert loaded.binarize is True
    assert loaded.background_mode == "Dark"
    assert loaded.scale == 1.5

    card.close()
    card.deleteLater()
    qapp.processEvents()
