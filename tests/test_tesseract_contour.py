"""Tests for pure-Pillow/NumPy contour OCR detection and frozen-safe TTS worker script copying."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import numpy as np
from PIL import Image, ImageDraw

from screen_translate.core.ocr.tesseract import (
    _detect_text_regions,
    _dilate_rect,
    _find_contour_bboxes,
    _otsu_threshold,
    _run_cv2_contour_ocr,
)
from screen_translate.core.tts import runtime as tts_runtime


def test_otsu_dilation_and_contour_bboxes_detect_two_separated_blocks() -> None:
    img = Image.new("RGB", (300, 200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Two well-separated dark text-like blocks on a light background
    draw.rectangle([20, 20, 100, 45], fill=(10, 10, 10))
    draw.rectangle([150, 130, 260, 160], fill=(15, 15, 15))

    rgb_arr, gray_img, bboxes, is_light, mean_val = _detect_text_regions(img, "Auto-Detect")
    assert rgb_arr.shape == (200, 300, 3)
    assert gray_img.shape == (200, 300)
    assert is_light is True
    assert mean_val > 127.0
    assert len(bboxes) == 2

    # Sorted top-to-bottom
    top_box, bot_box = bboxes
    assert top_box[1] < bot_box[1]
    assert top_box[0] <= 20 and top_box[0] + top_box[2] >= 100
    assert bot_box[0] <= 150 and bot_box[0] + bot_box[2] >= 260


def test_contour_ocr_dark_background_and_debug_save(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "screen_translate.config.settings.resolve_saved_images_directory",
        lambda: tmp_path,
    )
    img = Image.new("RGB", (240, 140), (15, 15, 20))
    draw = ImageDraw.Draw(img)
    draw.rectangle([30, 40, 180, 70], fill=(240, 240, 240))

    mock_pytesseract = Mock()
    mock_pytesseract.image_to_string.return_value = "Detected text"

    result = _run_cv2_contour_ocr(
        img,
        mock_pytesseract,
        lang_code="eng",
        config="--psm 6",
        grayscale=True,
        background_mode="Auto-Detect",
        save_debug_image=True,
    )
    assert result == "Detected text"
    assert mock_pytesseract.image_to_string.call_count == 1
    saved = list(tmp_path.glob("cv2_contour_*.png"))
    assert len(saved) == 1


def test_otsu_and_empty_mask_edge_cases() -> None:
    flat = np.full((32, 32), 128, dtype=np.uint8)
    assert _otsu_threshold(flat) == 127
    empty = np.zeros((32, 32), dtype=bool)
    assert not np.any(_dilate_rect(empty, size=18))
    assert _find_contour_bboxes(empty) == []


def test_tts_copy_worker_script_succeeds_and_supports_meipass_fallback(
    tmp_path: Path, monkeypatch
) -> None:
    out_dir = tmp_path / "rt1"
    copied = tts_runtime._copy_worker_script(out_dir)
    assert copied.is_file()
    assert "kokoro" in copied.read_text(encoding="utf-8").lower()

    # Simulate frozen bundle where importlib.resources fails and _MEIPASS has the bundled worker
    meipass = tmp_path / "meipass"
    bundled = meipass / "screen_translate" / "core" / "tts" / "runtime_worker.py"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("# frozen tts worker\n", encoding="utf-8")

    monkeypatch.setattr(tts_runtime, "resource_files", lambda _pkg: (_ for _ in ()).throw(RuntimeError("frozen")))
    monkeypatch.setattr(tts_runtime.sys, "_MEIPASS", str(meipass), raising=False)

    out_dir2 = tmp_path / "rt2"
    copied2 = tts_runtime._copy_worker_script(out_dir2)
    assert copied2.read_text(encoding="utf-8") == "# frozen tts worker\n"
