"""Tesseract OCR backend using pytesseract + Pillow preprocessing."""

from __future__ import annotations

import logging
import os
import platform
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from screen_translate.core.ocr_images import append_ocr_image_record

from .base import OCRBackend, OCRError, OCRTextBlock
from .tesseract_setup import default_tessdata_directory, installed_app_tessdata_languages

logger = logging.getLogger(__name__)
_TESSDATA_ENV_LOCK = threading.Lock()


def _platform_install_instructions() -> str:
    """Return platform-appropriate Tesseract install instructions."""
    sys_name = platform.system()
    if sys_name == "Windows":
        return (
            "Tesseract is not installed or not on PATH.\n\n"
            "Install via winget:\n"
            "  winget install UB-Mannheim.TesseractOCR\n\n"
            "Or download from:\n"
            "  https://github.com/UB-Mannheim/tesseract/wiki"
        )
    elif sys_name == "Darwin":
        return (
            "Tesseract is not installed or not on PATH.\n\n"
            "Install via Homebrew:\n"
            "  brew install tesseract tesseract-lang"
        )
    else:
        return (
            "Tesseract is not installed or not on PATH.\n\n"
            "Install via apt:\n"
            "  sudo apt install tesseract-ocr tesseract-ocr-all"
        )


def find_tesseract_executable(custom_path: str = "", install_dir: str = "") -> str | None:
    """Locate the Tesseract executable from a custom path, configured folder, PATH, or OS defaults."""
    candidate = custom_path.strip()
    if candidate:
        if Path(candidate).is_file():
            return candidate
        return shutil.which(candidate)

    exe_name = "tesseract.exe" if platform.system() == "Windows" else "tesseract"
    cleaned_dir = install_dir.strip()
    if cleaned_dir:
        in_dir = Path(cleaned_dir).expanduser() / exe_name
        return str(in_dir) if in_dir.is_file() else None

    if on_path := shutil.which("tesseract"):
        return on_path

    sys_name = platform.system()
    defaults: list[str] = []
    if sys_name == "Windows":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data:
            defaults.append(str(Path(local_app_data) / "Programs" / "Tesseract-OCR" / "tesseract.exe"))
        defaults.extend(
            [
                r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
                str(Path.home() / "AppData" / "Local" / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
            ]
        )
    elif sys_name == "Darwin":
        defaults.extend(["/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract"])
    else:
        defaults.extend(["/usr/bin/tesseract", "/usr/local/bin/tesseract"])

    for path in defaults:
        if Path(path).is_file():
            return path
        if resolved := shutil.which(path):
            return resolved
    return None


def _resolve_and_check_tesseract(custom_path: str = "", install_dir: str = "") -> str:
    """Verify Tesseract is available and return the resolved executable path."""
    import pytesseract

    cleaned = custom_path.strip()
    resolved = find_tesseract_executable(cleaned, install_dir)
    if resolved is None:
        if cleaned:
            raise OCRError(f"Tesseract executable not found at '{cleaned}'.")
        raise OCRError(_platform_install_instructions())
    pytesseract.pytesseract.tesseract_cmd = resolved
    return resolved


def check_tesseract(custom_path: str = "", install_dir: str = "") -> None:
    """Verify that Tesseract is available.

    Args:
        custom_path: If non-empty, use this path as the tesseract executable.
        install_dir: Optional configured installation directory.

    Raises:
        OCRError: Human-readable error with install instructions.
    """
    _resolve_and_check_tesseract(custom_path, install_dir)


def _preprocess(image: Image.Image, grayscale: bool = True) -> Image.Image:
    """Apply preprocessing to improve OCR accuracy.

    Steps: convert to RGB (or L directly when grayscale) → autocontrast → sharpen.

    Args:
        image: Source Pillow image.
        grayscale: If True, convert to grayscale before thresholding.

    Returns:
        Preprocessed Pillow image ready for OCR.
    """
    if grayscale:
        if image.mode == "L":
            img = image
        elif image.mode == "RGB":
            img = ImageOps.grayscale(image)
        else:
            img = ImageOps.grayscale(image.convert("RGB"))
    else:
        img = image if image.mode == "RGB" else image.convert("RGB")
    img = ImageOps.autocontrast(img, cutoff=2)
    img = img.filter(ImageFilter.SHARPEN)
    return img


def _otsu_threshold(gray: np.ndarray) -> int:
    """Compute the Otsu binarization threshold (0..255) for an 8-bit grayscale array."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = float(hist.sum())
    if total <= 0.0:
        return 127
    bins = np.arange(256, dtype=np.float64)
    w0 = np.cumsum(hist)
    w1 = total - w0
    sum_total = float(np.dot(hist, bins))
    sum0 = np.cumsum(hist * bins)
    valid = (w0 > 0.0) & (w1 > 0.0)
    if not np.any(valid):
        return 127
    m0 = np.zeros(256, dtype=np.float64)
    m1 = np.zeros(256, dtype=np.float64)
    m0[valid] = sum0[valid] / w0[valid]
    m1[valid] = (sum_total - sum0[valid]) / w1[valid]
    between = w0 * w1 * (m0 - m1) ** 2
    return int(np.argmax(between))


def _dilate_rect(mask: np.ndarray, size: int = 18) -> np.ndarray:
    """Separable rectangular binary dilation mathematically equivalent to cv2.dilate."""
    h, w = mask.shape
    if h == 0 or w == 0 or size <= 1:
        return mask.astype(bool, copy=False)
    pad_before = size // 2
    pad_after = size - 1 - pad_before

    p_h = np.pad(mask.astype(np.int32), ((0, 0), (pad_before, pad_after)), mode="constant")
    cs_h = np.cumsum(p_h, axis=1)
    cs_h = np.concatenate([np.zeros((h, 1), dtype=np.int32), cs_h], axis=1)
    horiz = (cs_h[:, size:] - cs_h[:, :-size]) > 0

    p_v = np.pad(horiz.astype(np.int32), ((pad_before, pad_after), (0, 0)), mode="constant")
    cs_v = np.cumsum(p_v, axis=0)
    cs_v = np.concatenate([np.zeros((1, w), dtype=np.int32), cs_v], axis=0)
    return (cs_v[size:, :] - cs_v[:-size, :]) > 0


def _find_contour_bboxes(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Extract 8-connected component bounding boxes ``(x, y, w, h)`` sorted top-to-bottom."""
    h, w = mask.shape
    if h == 0 or w == 0 or not np.any(mask):
        return []

    parent: list[int] = []
    boxes: list[list[int]] = []

    def _find(idx: int) -> int:
        while parent[idx] != idx:
            parent[idx] = parent[parent[idx]]
            idx = parent[idx]
        return idx

    def _union(a: int, b: int) -> int:
        ra, rb = _find(a), _find(b)
        if ra == rb:
            return ra
        if ra > rb:
            ra, rb = rb, ra
        parent[rb] = ra
        ba, bb = boxes[ra], boxes[rb]
        if bb[0] < ba[0]:
            ba[0] = bb[0]
        if bb[1] < ba[1]:
            ba[1] = bb[1]
        if bb[2] > ba[2]:
            ba[2] = bb[2]
        if bb[3] > ba[3]:
            ba[3] = bb[3]
        return ra

    prev_runs: list[tuple[int, int, int]] = []
    row_indices = np.flatnonzero(mask.any(axis=1))
    prev_y = -2

    for y_raw in row_indices:
        y = int(y_raw)
        if y != prev_y + 1:
            prev_runs = []
        row = mask[y]
        padded = np.empty(w + 2, dtype=np.int8)
        padded[0] = 0
        padded[1:-1] = row
        padded[-1] = 0
        edges = np.flatnonzero(np.diff(padded))
        cur_runs: list[tuple[int, int, int]] = []
        p_idx = 0
        n_prev = len(prev_runs)
        for i in range(0, len(edges), 2):
            x0 = int(edges[i])
            x1 = int(edges[i + 1])
            while p_idx < n_prev and prev_runs[p_idx][1] < x0:
                p_idx += 1
            lbl = -1
            scan = p_idx
            while scan < n_prev and prev_runs[scan][0] <= x1:
                pr_lbl = _find(prev_runs[scan][2])
                if lbl == -1:
                    lbl = pr_lbl
                else:
                    lbl = _union(lbl, pr_lbl)
                scan += 1
            if lbl == -1:
                lbl = len(parent)
                parent.append(lbl)
                boxes.append([x0, y, x1, y + 1])
            else:
                b = boxes[lbl]
                if x0 < b[0]:
                    b[0] = x0
                if x1 > b[2]:
                    b[2] = x1
                if y + 1 > b[3]:
                    b[3] = y + 1
            cur_runs.append((x0, x1, lbl))
        prev_runs = cur_runs
        prev_y = y

    roots = {_find(i) for i in range(len(parent))}
    result = [(boxes[r][0], boxes[r][1], boxes[r][2] - boxes[r][0], boxes[r][3] - boxes[r][1]) for r in roots]
    result.sort(key=lambda b: (b[1], b[0]))
    return result


def _detect_text_regions(
    image: Image.Image,
    background_mode: str,
) -> tuple[np.ndarray, np.ndarray, list[tuple[int, int, int, int]], bool, float]:
    """Detect candidate text bounding boxes via Otsu threshold + rectangular dilation."""
    rgb = image.convert("RGB")
    rgb_arr = np.array(rgb)
    gray_img = np.array(rgb.convert("L"))
    mean_val = float(np.mean(rgb_arr))
    if background_mode == "Auto-Detect":
        is_light = mean_val > 127.0
    else:
        is_light = background_mode == "Light"

    thresh_val = _otsu_threshold(gray_img)
    mask = (gray_img <= thresh_val) if is_light else (gray_img > thresh_val)
    dilated = _dilate_rect(mask, size=18)
    bboxes = _find_contour_bboxes(dilated)
    return rgb_arr, gray_img, bboxes, is_light, mean_val


def _run_cv2_contour_ocr(
    image: Image.Image,
    pytesseract_module: Any,
    lang_code: str,
    config: str,
    grayscale: bool,
    background_mode: str,
    save_debug_image: bool,
    run_id: str | None = None,
) -> str:
    """Use Otsu + rectangular dilation contour detection to OCR likely text blocks."""
    rgb_arr, gray_img, bboxes, is_light, mean_val = _detect_text_regions(image, background_mode)
    ocr_kwargs = {"config": config}
    if lang_code:
        ocr_kwargs["lang"] = lang_code

    if not bboxes:
        processed = _preprocess(image, grayscale=grayscale)
        return str(pytesseract_module.image_to_string(processed, **ocr_kwargs)).strip()

    logger.debug(
        "Contour OCR: detected %d region(s), background=%s, mean=%.2f",
        len(bboxes),
        "light" if is_light else "dark",
        mean_val,
    )

    base_img = gray_img if grayscale else rgb_arr
    annotated = Image.fromarray(gray_img).convert("RGB") if save_debug_image else None
    drawer = ImageDraw.Draw(annotated) if annotated is not None else None
    chunks: list[str] = []
    for x, y, w, h in bboxes:
        if drawer is not None:
            drawer.rectangle([x, y, x + w, y + h], outline=(0, 255, 0), width=2)
        cropped = Image.fromarray(base_img[y : y + h, x : x + w])
        text = str(pytesseract_module.image_to_string(cropped, **ocr_kwargs)).strip()
        if text:
            chunks.append(text)

    if annotated is not None:
        _save_cv2_debug_image(annotated, run_id=run_id)

    return "\n".join(chunks).strip()


def _save_cv2_debug_image(image: Image.Image | np.ndarray, run_id: str | None = None) -> None:
    """Save the contour-annotated debug image to the captured directory."""
    try:
        from screen_translate.config.settings import resolve_saved_images_directory

        captured_dir = resolve_saved_images_directory()
        captured_dir.mkdir(parents=True, exist_ok=True)
        path = (
            captured_dir
            / f"cv2_contour_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
        )
        pil_img = image if isinstance(image, Image.Image) else Image.fromarray(image)
        pil_img.save(str(path), format="PNG")
        if run_id:
            append_ocr_image_record(
                run_id=run_id,
                tag="cv2_contour",
                path=path,
                source="tesseract",
            )
        logger.info("Saved contour debug image to %s", path)
    except Exception as exc:
        logger.exception("Could not save contour debug image: %s", exc)


class TesseractOCRBackend(OCRBackend):
    """OCR backend wrapping pytesseract with Pillow-based preprocessing.

    This is the primary OCR engine.  It performs:
    1. Optional grayscale + autocontrast + sharpening via Pillow.
    2. Passes the result to pytesseract with the configured language code.
    """

    def __init__(
        self,
        tesseract_path: str = "",
        extra_config: str = "",
        grayscale: bool = True,
        use_cv2_contour: bool = False,
        save_cv2_contour_image: bool = False,
        background_mode: str = "Auto-Detect",
        install_dir: str = "",
        tessdata_dir: str = "",
    ) -> None:
        """Initialise the backend.

        Args:
            tesseract_path: Path to the tesseract executable (empty = use PATH).
            extra_config: Extra pytesseract config flags (e.g. ``--psm 6``).
            grayscale: Whether to convert images to grayscale before OCR.
            use_cv2_contour: Whether to use OpenCV contour-based text block OCR.
            save_cv2_contour_image: Whether to save the contour-annotated debug image.
            background_mode: Threshold background hint: Auto-Detect, Light, or Dark.
            install_dir: Optional custom Tesseract installation directory.
            tessdata_dir: Optional custom directory for app-downloaded language packs.
        """
        resolved_exe = (
            _resolve_and_check_tesseract(tesseract_path, install_dir)
            if install_dir
            else _resolve_and_check_tesseract(tesseract_path)
        )
        self._executable_path = resolved_exe or tesseract_path.strip() or "tesseract"
        self._tessdata_dir = default_tessdata_directory(tessdata_dir)
        self._app_langs_cache: list[str] | None = None
        self._config = extra_config
        self._grayscale = grayscale
        self._use_cv2_contour = use_cv2_contour
        self._save_cv2_contour_image = save_cv2_contour_image
        self._background_mode = background_mode

        import pytesseract  # re-import after path may have been set

        self._pytesseract = pytesseract
        logger.debug(
            "TesseractOCRBackend initialised (path=%r, config=%r, grayscale=%r, cv2_contour=%r, background=%r)",
            self._executable_path,
            extra_config,
            grayscale,
            use_cv2_contour,
            background_mode,
        )

    # ------------------------------------------------------------------
    @property
    def name(self) -> str:
        """Return backend display name."""
        return "Tesseract"

    @property
    def executable_path(self) -> str:
        """Return resolved Tesseract executable path."""
        return self._executable_path

    def detect_system_languages(self) -> list[str]:
        """Return language codes installed in Tesseract's default tessdata directory."""
        return _get_installed_languages(self._pytesseract, self._executable_path)

    def _installed_app_languages(self) -> list[str]:
        if self._app_langs_cache is None:
            self._app_langs_cache = list(installed_app_tessdata_languages(self._tessdata_dir))
        return self._app_langs_cache

    def detect_languages(self) -> list[str]:
        """Return raw language codes of installed system and app-managed data.

        Returns:
            Sorted list of codes, e.g. ``["eng", "jpn", ...]``.
        """
        combined = set(self.detect_system_languages()) | set(self._installed_app_languages())
        return sorted(combined)

    @contextmanager
    def _tessdata_env(self, lang_code: str, config: str) -> Iterator[None]:
        if "--tessdata-dir" in config:
            yield
            return
        app_langs = set(self._installed_app_languages())
        if not app_langs:
            yield
            return
        parts = [part.strip() for part in lang_code.split("+") if part.strip()]
        if parts:
            sys_langs = set(self.detect_system_languages())
            use_app = all(part in app_langs for part in parts) and not all(part in sys_langs for part in parts)
        else:
            use_app = not self.detect_system_languages()
        if not use_app:
            yield
            return
        with _TESSDATA_ENV_LOCK:
            previous = os.environ.get("TESSDATA_PREFIX")
            os.environ["TESSDATA_PREFIX"] = str(self._tessdata_dir)
            try:
                yield
            finally:
                if previous is None:
                    os.environ.pop("TESSDATA_PREFIX", None)
                else:
                    os.environ["TESSDATA_PREFIX"] = previous

    def extract_text(
        self,
        image: Image.Image,
        run_id: str | None = None,
    ) -> str:  # type: ignore[override]
        """Run OCR on *image* and return recognised text.

        Args:
            image: Pillow Image to process.

        Returns:
            Recognised text string (may be empty if nothing found).

        Raises:
            OCRError: If tesseract fails or is unavailable.
        """
        try:
            with self._tessdata_env("", self._config):
                if self._use_cv2_contour:
                    result = _run_cv2_contour_ocr(
                        image,
                        self._pytesseract,
                        "",
                        self._config,
                        self._grayscale,
                        self._background_mode,
                        self._save_cv2_contour_image,
                        run_id,
                    )
                else:
                    processed = _preprocess(image, grayscale=self._grayscale)
                    result = str(
                        self._pytesseract.image_to_string(processed, config=self._config)
                    )
            return result.strip()
        except Exception as exc:
            raise OCRError(str(exc)) from exc

    def extract_text_with_lang(
        self,
        image: Image.Image,
        lang_code: str,
        extra_config: str = "",
        psm5_vertical: bool = True,
        run_id: str | None = None,
    ) -> str:
        """Run OCR with a specific language code.

        Args:
            image: Pillow Image to process.
            lang_code: Language code.
            extra_config: Additional pytesseract config string.
            psm5_vertical: Auto-add ``--psm 5`` for vertical-script languages.

        Returns:
            Recognised text string.

        Raises:
            OCRError: If the language is unknown or tesseract fails.
        """
        config = extra_config or self._config
        if "--psm" not in config and psm5_vertical and "_vert" in lang_code:
            config = (config + " --psm 5").strip()

        started = time.perf_counter()
        logger.debug(
            "Tesseract text OCR: lang=%s config=%r grayscale=%s contour=%s background=%s image=%dx%d",
            lang_code,
            config,
            self._grayscale,
            self._use_cv2_contour,
            self._background_mode,
            image.width,
            image.height,
        )
        try:
            preprocess_ms = 0.0
            recognize_start = started
            with self._tessdata_env(lang_code, config):
                if self._use_cv2_contour:
                    recognize_start = time.perf_counter()
                    result = _run_cv2_contour_ocr(
                        image,
                        self._pytesseract,
                        lang_code,
                        config,
                        self._grayscale,
                        self._background_mode,
                        self._save_cv2_contour_image,
                        run_id,
                    )
                else:
                    processed = _preprocess(image, grayscale=self._grayscale)
                    recognize_start = time.perf_counter()
                    preprocess_ms = (recognize_start - started) * 1000.0
                    result = str(
                        self._pytesseract.image_to_string(
                            processed, lang=lang_code, config=config
                        )
                    )
            finished = time.perf_counter()
            cleaned = result.strip()
            logger.debug(
                "Tesseract text OCR finished: lang=%s chars=%d elapsed=%.0fms stages={preprocess:%.1f,recognize:%.1f}",
                lang_code,
                len(cleaned),
                (finished - started) * 1000.0,
                preprocess_ms,
                (finished - recognize_start) * 1000.0,
            )
            return cleaned
        except Exception as exc:
            raise OCRError(str(exc)) from exc

    def extract_blocks_with_lang(
        self,
        image: Image.Image,
        lang_code: str,
        extra_config: str = "",
        psm5_vertical: bool = True,
        run_id: str | None = None,
        block_grouping: str = "paragraph",
    ) -> list[OCRTextBlock]:
        """Run OCR with bounding boxes grouped according to *block_grouping*."""
        config = extra_config or self._config
        if "--psm" not in config and psm5_vertical and "_vert" in lang_code:
            config = (config + " --psm 5").strip()

        started = time.perf_counter()
        logger.debug(
            "Tesseract block OCR: lang=%s config=%r grayscale=%s contour=%s background=%s grouping=%s image=%dx%d",
            lang_code,
            config,
            self._grayscale,
            self._use_cv2_contour,
            self._background_mode,
            block_grouping,
            image.width,
            image.height,
        )
        try:
            output_dict = getattr(self._pytesseract.Output, "DICT", "dict")
            preprocess_ms = 0.0
            recognize_start = started
            with self._tessdata_env(lang_code, config):
                if self._use_cv2_contour:
                    recognize_start = time.perf_counter()
                    blocks = self._extract_cv2_blocks(
                        image, lang_code, config, output_dict, run_id, block_grouping=block_grouping
                    )
                else:
                    processed = _preprocess(image, grayscale=self._grayscale)
                    recognize_start = time.perf_counter()
                    preprocess_ms = (recognize_start - started) * 1000.0
                    data = self._pytesseract.image_to_data(
                        processed,
                        lang=lang_code,
                        config=config,
                        output_type=output_dict,
                    )
                    blocks = _group_tesseract_data_blocks(
                        data, image.width, image.height, block_grouping=block_grouping
                    )
            finished = time.perf_counter()
            logger.debug(
                "Tesseract block OCR finished: lang=%s blocks=%d elapsed=%.0fms stages={preprocess:%.1f,recognize:%.1f}",
                lang_code,
                len(blocks),
                (finished - started) * 1000.0,
                preprocess_ms,
                (finished - recognize_start) * 1000.0,
            )
            return blocks
        except Exception as exc:
            raise OCRError(str(exc)) from exc

    def extract_searchable_pdf_with_lang(
        self,
        image: Image.Image,
        lang_code: str,
        extra_config: str = "",
        psm5_vertical: bool = True,
    ) -> bytes:
        """Render *image* to a single-page searchable PDF using Tesseract's PDF renderer."""
        config = extra_config or self._config
        if "--psm" not in config and psm5_vertical and "_vert" in lang_code:
            config = (config + " --psm 5").strip()
        try:
            with self._tessdata_env(lang_code, config):
                raw = self._pytesseract.image_to_pdf_or_hocr(
                    image.convert("RGB"),
                    lang=lang_code,
                    config=config,
                    extension="pdf",
                )
            return bytes(raw)
        except Exception as exc:
            raise OCRError(str(exc)) from exc

    def _extract_cv2_blocks(
        self,
        image: Image.Image,
        lang_code: str,
        config: str,
        output_dict: object,
        run_id: str | None = None,
        *,
        block_grouping: str = "paragraph",
    ) -> list[OCRTextBlock]:
        rgb_arr, gray_img, bboxes, _, _ = _detect_text_regions(image, self._background_mode)
        if not bboxes:
            processed = _preprocess(image, grayscale=self._grayscale)
            data = self._pytesseract.image_to_data(
                processed, lang=lang_code, config=config, output_type=output_dict
            )
            return _group_tesseract_data_blocks(
                data, image.width, image.height, block_grouping=block_grouping
            )

        base_img = gray_img if self._grayscale else rgb_arr
        blocks: list[OCRTextBlock] = []
        for cx, cy, cw, ch in bboxes:
            cropped = Image.fromarray(base_img[cy : cy + ch, cx : cx + cw])
            data = self._pytesseract.image_to_data(
                cropped, lang=lang_code, config=config, output_type=output_dict
            )
            for block in _group_tesseract_data_blocks(data, cw, ch, block_grouping=block_grouping):
                blocks.append(
                    OCRTextBlock(
                        x=max(0, min(image.width - 1, cx + block.x)),
                        y=max(0, min(image.height - 1, cy + block.y)),
                        width=max(1, min(image.width - (cx + block.x), block.width)),
                        height=max(1, min(image.height - (cy + block.y), block.height)),
                        text=block.text,
                        confidence=block.confidence,
                    )
                )
        return blocks


def _group_tesseract_data_blocks(
    data: dict[str, list[object]],
    max_width: int,
    max_height: int,
    *,
    block_grouping: str = "paragraph",
) -> list[OCRTextBlock]:
    """Group pytesseract image_to_data word records into bounding blocks."""
    texts = data.get("text", [])
    lefts = data.get("left", [])
    tops = data.get("top", [])
    widths = data.get("width", [])
    heights = data.get("height", [])
    confs = data.get("conf", [])
    block_nums = data.get("block_num", [])
    par_nums = data.get("par_num", [])
    line_nums = data.get("line_num", [])

    cleaned_mode = str(block_grouping or "paragraph").strip().lower()
    per_line_keys = cleaned_mode in {"line", "tight"}
    grouped: dict[tuple[int, ...], dict[str, object]] = {}
    count = min(len(texts), len(lefts), len(tops), len(widths), len(heights))
    for i in range(count):
        word = str(texts[i]).strip()
        if not word:
            continue
        try:
            conf_val = float(confs[i]) if i < len(confs) else 100.0  # type: ignore[arg-type]
        except (TypeError, ValueError):
            conf_val = 100.0
        if conf_val < 0:
            continue
        x = max(0, int(lefts[i]))  # type: ignore[call-overload]
        y = max(0, int(tops[i]))  # type: ignore[call-overload]
        w = max(1, int(widths[i]))  # type: ignore[call-overload]
        h = max(1, int(heights[i]))  # type: ignore[call-overload]
        bnum = int(block_nums[i]) if i < len(block_nums) else 0  # type: ignore[call-overload]
        pnum = int(par_nums[i]) if i < len(par_nums) else 0  # type: ignore[call-overload]
        lnum = int(line_nums[i]) if i < len(line_nums) else i  # type: ignore[call-overload]

        key: tuple[int, ...] = (bnum, pnum, lnum) if per_line_keys else (bnum, pnum)
        entry = grouped.get(key)
        if entry is None:
            grouped[key] = {
                "par_key": (bnum, pnum),
                "x1": x,
                "y1": y,
                "x2": x + w,
                "y2": y + h,
                "lines": {lnum: [word]},
                "confs": [conf_val],
            }
        else:
            entry["x1"] = min(int(entry["x1"]), x)  # type: ignore[call-overload]
            entry["y1"] = min(int(entry["y1"]), y)  # type: ignore[call-overload]
            entry["x2"] = max(int(entry["x2"]), x + w)  # type: ignore[call-overload]
            entry["y2"] = max(int(entry["y2"]), y + h)  # type: ignore[call-overload]
            lines_map = entry["lines"]
            assert isinstance(lines_map, dict)
            lines_map.setdefault(lnum, []).append(word)
            confs_list = entry["confs"]
            assert isinstance(confs_list, list)
            confs_list.append(conf_val)

    entries: list[dict[str, object]] = list(grouped.values())
    if cleaned_mode == "tight" and len(entries) > 1:
        entries.sort(key=lambda e: (int(e["y1"]), int(e["x1"])))  # type: ignore[call-overload]
        tight_merged: list[dict[str, object]] = []
        for entry in entries:
            merged_with_prev = False
            for prev in reversed(tight_merged):
                if prev["par_key"] != entry["par_key"]:
                    continue
                prev_h = max(1, int(prev["y2"]) - int(prev["y1"]))  # type: ignore[call-overload]
                cur_h = max(1, int(entry["y2"]) - int(entry["y1"]))  # type: ignore[call-overload]
                line_h = max(12, min(prev_h, cur_h))
                v_gap = int(entry["y1"]) - int(prev["y2"])  # type: ignore[call-overload]
                same_scale = max(prev_h, cur_h) <= min(prev_h, cur_h) * 1.35
                if -line_h * 0.2 <= v_gap <= line_h * 0.25 and same_scale:
                    prev["x1"] = min(int(prev["x1"]), int(entry["x1"]))  # type: ignore[call-overload]
                    prev["y1"] = min(int(prev["y1"]), int(entry["y1"]))  # type: ignore[call-overload]
                    prev["x2"] = max(int(prev["x2"]), int(entry["x2"]))  # type: ignore[call-overload]
                    prev["y2"] = max(int(prev["y2"]), int(entry["y2"]))  # type: ignore[call-overload]
                    prev_lines = prev["lines"]
                    cur_lines = entry["lines"]
                    assert isinstance(prev_lines, dict) and isinstance(cur_lines, dict)
                    for ln_k, ln_words in cur_lines.items():
                        prev_lines.setdefault(ln_k, []).extend(ln_words)
                    prev_confs = prev["confs"]
                    cur_confs = entry["confs"]
                    assert isinstance(prev_confs, list) and isinstance(cur_confs, list)
                    prev_confs.extend(cur_confs)
                    merged_with_prev = True
                    break
            if not merged_with_prev:
                tight_merged.append(entry)
        entries = tight_merged

    blocks: list[OCRTextBlock] = []
    for entry in entries:
        lines_map = entry["lines"]
        assert isinstance(lines_map, dict)
        text = "\n".join(" ".join(lines_map[ln]) for ln in sorted(lines_map)).strip()
        if not text:
            continue
        x1 = max(0, int(entry["x1"]))  # type: ignore[call-overload]
        y1 = max(0, int(entry["y1"]))  # type: ignore[call-overload]
        x2 = min(max_width, int(entry["x2"]))  # type: ignore[call-overload]
        y2 = min(max_height, int(entry["y2"]))  # type: ignore[call-overload]
        confs_list = entry["confs"]
        assert isinstance(confs_list, list)
        avg_conf = sum(confs_list) / max(1, len(confs_list)) / 100.0
        blocks.append(
            OCRTextBlock(
                x=x1,
                y=y1,
                width=max(1, x2 - x1),
                height=max(1, y2 - y1),
                text=text,
                confidence=max(0.0, min(1.0, avg_conf)),
            )
        )
    return blocks


@lru_cache(maxsize=4)
def _get_installed_languages(pytesseract_module: object, executable_path: str = "") -> list[str]:  # type: ignore[type-arg]
    """Cache the result of get_languages() as it requires a subprocess call.

    Args:
        pytesseract_module: The pytesseract module (used as cache key).

    Returns:
        Sorted list of display names for installed languages.
    """
    import pytesseract as pt

    try:
        codes: list[str] = pt.get_languages(config="")
    except Exception:
        codes = []

    names: list[str] = [code for code in codes if code != "osd"]
    names.sort()
    return names
