"""Per-engine OCR image preprocessing pipeline (pure Pillow + NumPy)."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.ocr.tesseract import _detect_text_regions, _otsu_threshold
from screen_translate.core.ocr_images import append_ocr_image_record

logger = logging.getLogger(__name__)

PREPROCESSING_SETTING_KEY = "ocr_preprocessing_by_engine"
VALID_SCALES: tuple[float, ...] = (1.0, 1.5, 2.0, 3.0)
VALID_BACKGROUNDS: tuple[str, ...] = ("Auto-Detect", "Light", "Dark")


@dataclass(frozen=True, slots=True)
class OCRPreprocessingConfig:
    """Per-engine image preprocessing options applied prior to OCR."""

    enabled: bool = False
    grayscale: bool = True
    sharpen: bool = True
    binarize: bool = False
    contour_crop: bool = False
    scale: float = 1.0
    background_mode: str = "Auto-Detect"
    save_debug: bool = False

    def normalized(self) -> OCRPreprocessingConfig:
        scale = float(self.scale or 1.0)
        nearest_scale = min(VALID_SCALES, key=lambda s: abs(s - scale))
        bg = self.background_mode if self.background_mode in VALID_BACKGROUNDS else "Auto-Detect"
        return OCRPreprocessingConfig(
            enabled=bool(self.enabled),
            grayscale=bool(self.grayscale),
            sharpen=bool(self.sharpen),
            binarize=bool(self.binarize),
            contour_crop=bool(self.contour_crop),
            scale=nearest_scale,
            background_mode=bg,
            save_debug=bool(self.save_debug),
        )

    def summary_text(self) -> str:
        if not self.enabled:
            return "Off"
        parts: list[str] = []
        if self.grayscale:
            parts.append("Grayscale")
        if self.sharpen:
            parts.append("Sharpen")
        if self.binarize:
            parts.append("Binarize")
        if self.contour_crop:
            parts.append("Contour")
        if self.scale > 1.01:
            parts.append(f"{self.scale:g}x")
        if self.background_mode != "Auto-Detect":
            parts.append(f"{self.background_mode} bg")
        return " · ".join(parts) if parts else "Enabled (pass-through)"


def default_preprocessing_config(engine: str) -> OCRPreprocessingConfig:
    """Return defaults: enabled only for Tesseract, off by default for all other OCR engines."""
    if engine == "Tesseract":
        return OCRPreprocessingConfig(
            enabled=True,
            grayscale=True,
            sharpen=True,
            binarize=False,
            contour_crop=False,
            scale=1.0,
            background_mode="Auto-Detect",
            save_debug=False,
        )
    return OCRPreprocessingConfig(enabled=False)


def load_ocr_preprocessing_config(settings: Any, engine: str) -> OCRPreprocessingConfig:
    """Load per-engine preprocessing config, preserving legacy Tesseract keys seamlessly."""
    raw_map = settings.get(PREPROCESSING_SETTING_KEY, {}) if settings is not None else {}
    entry = raw_map.get(engine) if isinstance(raw_map, dict) else None
    defaults = default_preprocessing_config(engine)

    if isinstance(entry, dict):
        return OCRPreprocessingConfig(
            enabled=bool(entry.get("enabled", defaults.enabled)),
            grayscale=bool(entry.get("grayscale", defaults.grayscale)),
            sharpen=bool(entry.get("sharpen", defaults.sharpen)),
            binarize=bool(entry.get("binarize", defaults.binarize)),
            contour_crop=bool(entry.get("contour_crop", defaults.contour_crop)),
            scale=float(entry.get("scale", defaults.scale) or 1.0),
            background_mode=str(entry.get("background_mode", defaults.background_mode) or "Auto-Detect"),
            save_debug=bool(entry.get("save_debug", defaults.save_debug)),
        ).normalized()

    if engine == "Tesseract" and settings is not None:
        gray = bool(settings.get("enhance_with_grayscale", True))
        contour = bool(settings.get("enhance_with_cv2_contour", False))
        save_dbg = bool(settings.get("save_cv2_contour_image", False))
        bg = str(settings.get("enhance_background", "Auto-Detect") or "Auto-Detect")
        return OCRPreprocessingConfig(
            enabled=bool(gray or contour),
            grayscale=gray,
            sharpen=gray,
            binarize=False,
            contour_crop=contour,
            scale=1.0,
            background_mode=bg,
            save_debug=save_dbg,
        ).normalized()

    return defaults


def save_ocr_preprocessing_config(settings: Any, engine: str, config: OCRPreprocessingConfig) -> None:
    """Persist per-engine preprocessing config and keep legacy Tesseract keys in sync."""
    clean = config.normalized()
    raw_map = settings.get(PREPROCESSING_SETTING_KEY, {})
    updated = dict(raw_map) if isinstance(raw_map, dict) else {}
    updated[engine] = asdict(clean)
    settings.set(PREPROCESSING_SETTING_KEY, updated)

    if engine == "Tesseract":
        settings.set("enhance_with_grayscale", bool(clean.enabled and clean.grayscale))
        settings.set("enhance_with_cv2_contour", bool(clean.enabled and clean.contour_crop))
        settings.set("save_cv2_contour_image", bool(clean.enabled and clean.save_debug))
        settings.set("enhance_background", clean.background_mode)


@dataclass(frozen=True, slots=True)
class PreprocessedOCRImage:
    """Result of preprocessing an image along with coordinate mapping metadata."""

    image: Image.Image
    scale: float = 1.0
    offset_x: int = 0
    offset_y: int = 0
    applied: bool = False


def remap_ocr_blocks(
    blocks: list[OCRTextBlock],
    prep: PreprocessedOCRImage,
    orig_width: int,
    orig_height: int,
) -> list[OCRTextBlock]:
    """Map block coordinates from preprocessed image space back to original capture coordinates."""
    if not prep.applied or (abs(prep.scale - 1.0) < 1e-4 and prep.offset_x == 0 and prep.offset_y == 0):
        return blocks
    inv = 1.0 / max(0.01, prep.scale)
    remapped: list[OCRTextBlock] = []
    for blk in blocks:
        x = max(0, min(orig_width - 1, round(blk.x * inv) + prep.offset_x))
        y = max(0, min(orig_height - 1, round(blk.y * inv) + prep.offset_y))
        w = max(1, min(orig_width - x, round(blk.width * inv)))
        h = max(1, min(orig_height - y, round(blk.height * inv)))
        remapped.append(
            OCRTextBlock(
                x=x,
                y=y,
                width=w,
                height=h,
                text=blk.text,
                confidence=blk.confidence,
            )
        )
    return remapped


def _save_debug_image(image: Image.Image, engine: str, run_id: str | None) -> None:
    try:
        from screen_translate.config.settings import resolve_saved_images_directory

        captured_dir = resolve_saved_images_directory()
        captured_dir.mkdir(parents=True, exist_ok=True)
        slug = "".join(c if c.isalnum() else "_" for c in engine.lower()).strip("_") or "ocr"
        path = captured_dir / f"preprocess_{slug}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
        image.save(str(path), format="PNG")
        if run_id:
            append_ocr_image_record(run_id=run_id, tag=f"preprocess_{slug}", path=path, source=slug)
    except Exception as exc:
        logger.debug("Could not save preprocessed OCR debug image: %s", exc)


def preprocess_ocr_image(
    image: Image.Image,
    config: OCRPreprocessingConfig,
    *,
    engine: str = "OCR",
    run_id: str | None = None,
    allow_contour_crop: bool = True,
    save_debug: bool = True,
) -> PreprocessedOCRImage:
    """Apply configured Pillow/NumPy preprocessing steps to *image*."""
    cfg = config.normalized()
    if not cfg.enabled:
        return PreprocessedOCRImage(image=image, scale=1.0, offset_x=0, offset_y=0, applied=False)

    work = image.convert("RGB")
    offset_x = 0
    offset_y = 0

    if cfg.contour_crop and allow_contour_crop:
        _, _, bboxes, _, _ = _detect_text_regions(work, cfg.background_mode)
        if bboxes:
            min_x = max(0, min(b[0] for b in bboxes) - 4)
            min_y = max(0, min(b[1] for b in bboxes) - 4)
            max_x = min(work.width, max(b[0] + b[2] for b in bboxes) + 4)
            max_y = min(work.height, max(b[1] + b[3] for b in bboxes) + 4)
            if max_x - min_x >= 8 and max_y - min_y >= 8:
                work = work.crop((min_x, min_y, max_x, max_y))
                offset_x = min_x
                offset_y = min_y

    applied_scale = 1.0
    if cfg.scale > 1.01:
        new_w = max(1, round(work.width * cfg.scale))
        new_h = max(1, round(work.height * cfg.scale))
        work = work.resize((new_w, new_h), Image.Resampling.LANCZOS)
        applied_scale = cfg.scale

    if cfg.binarize:
        gray_img = work.convert("L")
        arr = np.array(gray_img)
        mean_val = float(np.mean(arr))
        is_light = (mean_val > 127.0) if cfg.background_mode == "Auto-Detect" else (cfg.background_mode == "Light")
        thresh = _otsu_threshold(arr)
        # Produce crisp black text on white background for maximum OCR readability.
        is_fg = (arr <= thresh) if is_light else (arr > thresh)
        out = np.where(is_fg, 0, 255).astype(np.uint8)
        work = Image.fromarray(out, mode="L").convert("RGB")
    else:
        if cfg.grayscale:
            gray = ImageOps.grayscale(work)
            gray = ImageOps.autocontrast(gray)
            if cfg.background_mode == "Dark":
                gray = ImageOps.invert(gray)
            elif cfg.background_mode == "Auto-Detect" and float(np.mean(np.array(gray))) < 110.0:
                gray = ImageOps.invert(gray)
            work = gray.convert("RGB")
        if cfg.sharpen:
            work = work.filter(ImageFilter.SHARPEN)

    if save_debug and cfg.save_debug:
        _save_debug_image(work, engine, run_id)

    return PreprocessedOCRImage(
        image=work,
        scale=applied_scale,
        offset_x=offset_x,
        offset_y=offset_y,
        applied=True,
    )


def make_preprocessing_sample_image(*, dark_sample: bool = True) -> Image.Image:
    """Create a small synthetic UI-text sample image for live preprocessing preview."""
    w, h = 220, 68
    bg = (34, 38, 48) if dark_sample else (232, 235, 240)
    fg = (195, 202, 214) if dark_sample else (82, 88, 98)
    accent_bar = (52, 60, 74) if dark_sample else (210, 216, 224)

    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, w, 10], fill=accent_bar)
    draw.rectangle([10, 18, w - 10, h - 10], outline=accent_bar, width=1)
    draw.text((20, 24), "Sample UI Text 123", fill=fg)
    draw.text((20, 42), "Low-contrast capture", fill=fg)
    return img.filter(ImageFilter.GaussianBlur(radius=0.5))
