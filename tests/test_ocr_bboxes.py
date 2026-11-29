"""Tests for structured OCR bounding-box extraction across backends."""

from __future__ import annotations

import threading
from unittest.mock import Mock

from PIL import Image

from screen_translate.core.ocr import neural, runtime_worker, tesseract
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.ocr.catalog import NeuralOCRConfig
from screen_translate.core.ocr.vision import _parse_vision_blocks


def test_tesseract_extract_blocks_groups_paragraphs_and_filters_invalid(monkeypatch):
    monkeypatch.setattr(tesseract, "check_tesseract", lambda _p="": None)
    monkeypatch.setattr(tesseract, "find_tesseract_executable", lambda _p="", _d="": "tesseract")

    import pytesseract

    fake_data = {
        "text": ["", "Hello", "world", "Next", "line", "Separate", "block"],
        "left": [0, 10, 50, 10, 45, 200, 260],
        "top": [0, 20, 20, 40, 40, 120, 120],
        "width": [300, 35, 40, 30, 30, 55, 40],
        "height": [200, 15, 15, 15, 15, 18, 18],
        "conf": ["-1", "95", "90", "92", "88", "96", "94"],
        "block_num": [0, 1, 1, 1, 1, 2, 2],
        "par_num": [0, 1, 1, 1, 1, 1, 1],
        "line_num": [0, 1, 1, 2, 2, 1, 1],
    }
    monkeypatch.setattr(pytesseract, "image_to_data", lambda *a, **kw: fake_data)

    backend = tesseract.TesseractOCRBackend()
    img = Image.new("RGB", (320, 220), "white")
    blocks = backend.extract_blocks_with_lang(img, "eng")

    assert len(blocks) == 2
    assert blocks[0].text == "Hello world\nNext line"
    assert (blocks[0].x, blocks[0].y, blocks[0].width, blocks[0].height) == (10, 20, 80, 35)
    assert blocks[1].text == "Separate block"
    assert (blocks[1].x, blocks[1].y, blocks[1].width, blocks[1].height) == (200, 120, 100, 18)


def test_runtime_worker_merges_adjacent_lines():
    raw = [
        {"x": 20, "y": 100, "width": 80, "height": 20, "text": "Second line", "confidence": 0.9},
        {"x": 20, "y": 72, "width": 90, "height": 20, "text": "First line", "confidence": 0.95},
        {"x": 240, "y": 72, "width": 70, "height": 20, "text": "Other col", "confidence": 0.92},
    ]
    merged = runtime_worker._merge_adjacent_blocks(raw)
    assert len(merged) == 2
    assert merged[0]["text"] == "First line\nSecond line"
    assert (merged[0]["x"], merged[0]["y"], merged[0]["width"], merged[0]["height"]) == (20, 72, 90, 48)
    assert merged[1]["text"] == "Other col"


def test_neural_recognize_blocks_parses_worker_response(monkeypatch, tmp_path):
    cfg = NeuralOCRConfig("EasyOCR", model_directory=str(tmp_path))
    backend = neural.NeuralOCRBackend(cfg)
    monkeypatch.setattr(
        backend,
        "_request",
        Mock(
            return_value={
                "blocks": [
                    {"x": 5, "y": 10, "width": 100, "height": 30, "text": "Hola", "confidence": 0.88},
                    {"x": 0, "y": 0, "width": 10, "height": 10, "text": "   ", "confidence": 0.5},
                ]
            }
        ),
    )
    blocks = backend.recognize_blocks(Image.new("RGB", (200, 100), "white"), "es", threading.Event())
    assert blocks == [OCRTextBlock(x=5, y=10, width=100, height=30, text="Hola", confidence=0.88)]


def test_parse_vision_blocks_handles_json_and_plain_fallback():
    json_payload = '```json\n[{"box": [100, 200, 300, 600], "original": "こんにちは", "translated": "Hello"}]\n```'
    parsed = _parse_vision_blocks(json_payload, 1000, 500)
    assert len(parsed) == 1
    blk, translated = parsed[0]
    assert translated == "Hello"
    assert blk.text == "こんにちは"
    assert (blk.x, blk.y, blk.width, blk.height) == (200, 50, 400, 100)

    fallback = _parse_vision_blocks("Plain translated summary", 400, 200)
    assert len(fallback) == 1
    assert fallback[0][1] == "Plain translated summary"
