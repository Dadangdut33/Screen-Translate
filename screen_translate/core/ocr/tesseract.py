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
from PIL import Image, ImageFilter, ImageOps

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


def check_tesseract(custom_path: str = "", install_dir: str = "") -> None:
    """Verify that Tesseract is available.

    Args:
        custom_path: If non-empty, use this path as the tesseract executable.
        install_dir: Optional configured installation directory.

    Raises:
        OCRError: Human-readable error with install instructions.
    """
    import pytesseract

    cleaned = custom_path.strip()
    resolved = find_tesseract_executable(cleaned, install_dir)
    if resolved is None:
        if cleaned:
            raise OCRError(f"Tesseract executable not found at '{cleaned}'.")
        raise OCRError(_platform_install_instructions())
    pytesseract.pytesseract.tesseract_cmd = resolved


def _preprocess(image: Image.Image, grayscale: bool = True) -> Image.Image:
    """Apply preprocessing to improve OCR accuracy.

    Steps: convert to RGB → optional grayscale → autocontrast → sharpen.

    Args:
        image: Source Pillow image.
        grayscale: If True, convert to grayscale before thresholding.

    Returns:
        Preprocessed Pillow image ready for OCR.
    """
    img = image.convert("RGB")
    if grayscale:
        img = ImageOps.grayscale(img)  # type: ignore[assignment]
    img = ImageOps.autocontrast(img, cutoff=2)
    img = img.filter(ImageFilter.SHARPEN)
    return img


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
    """Use OpenCV contour detection to OCR likely text blocks."""
    try:
        import cv2
    except ImportError as exc:
        raise OCRError("opencv-python is required for contour OCR mode.") from exc

    rgb = image.convert("RGB")
    open_cv_image = np.array(rgb)
    open_cv_image = open_cv_image[:, :, ::-1].copy()
    gray_img = cv2.cvtColor(open_cv_image, cv2.COLOR_BGR2GRAY)

    if background_mode == "Auto-Detect":
        is_light = float(np.mean(open_cv_image)) > 127
    else:
        is_light = background_mode == "Light"
    thresh_type = cv2.THRESH_BINARY_INV if is_light else cv2.THRESH_BINARY

    _, thresh = cv2.threshold(gray_img, 0, 255, cv2.THRESH_OTSU | thresh_type)
    rect_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (18, 18))
    dilation = cv2.dilate(thresh, rect_kernel, iterations=1)
    contours, _ = cv2.findContours(dilation, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    ocr_kwargs = {"config": config}
    if lang_code:
        ocr_kwargs["lang"] = lang_code

    if not contours:
        processed = _preprocess(image, grayscale=grayscale)
        return str(pytesseract_module.image_to_string(processed, **ocr_kwargs)).strip()

    logger.debug(
        "OpenCV contour OCR: detected %d contour(s), background=%s, mean=%.2f",
        len(contours),
        "light" if is_light else "dark",
        float(np.mean(open_cv_image)),
    )

    base_img = gray_img if grayscale else open_cv_image
    annotated = cv2.cvtColor(gray_img, cv2.COLOR_GRAY2BGR)
    chunks: list[str] = []
    for cnt in contours[::-1]:
        x, y, w, h = cv2.boundingRect(cnt)
        cv2.rectangle(annotated, (x, y), (x + w, y + h), (0, 255, 0), 2)
        cropped = base_img[y : y + h, x : x + w]
        text = str(pytesseract_module.image_to_string(cropped, **ocr_kwargs)).strip()
        if text:
            chunks.append(text)

    if save_debug_image:
        _save_cv2_debug_image(annotated, run_id=run_id)

    return "\n".join(chunks).strip()


def _save_cv2_debug_image(image: np.ndarray, run_id: str | None = None) -> None:
    """Save the contour-annotated debug image to the captured directory."""
    try:
        import cv2

        from screen_translate.config.settings import resolve_saved_images_directory

        captured_dir = resolve_saved_images_directory()
        captured_dir.mkdir(parents=True, exist_ok=True)
        path = (
            captured_dir
            / f"cv2_contour_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
        )
        cv2.imwrite(str(path), image)
        if run_id:
            append_ocr_image_record(
                run_id=run_id,
                tag="cv2_contour",
                path=path,
                source="tesseract",
            )
        logger.info("Saved OpenCV contour debug image to %s", path)
    except Exception as exc:
        logger.exception("Could not save OpenCV contour debug image: %s", exc)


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
        check_tesseract(tesseract_path, install_dir) if install_dir else check_tesseract(tesseract_path)
        resolved_exe = (
            find_tesseract_executable(tesseract_path, install_dir)
            if install_dir
            else find_tesseract_executable(tesseract_path)
        )
        self._executable_path = resolved_exe or tesseract_path.strip() or "tesseract"
        self._tessdata_dir = default_tessdata_directory(tessdata_dir)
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

    def detect_languages(self) -> list[str]:
        """Return raw language codes of installed system and app-managed data.

        Returns:
            Sorted list of codes, e.g. ``["eng", "jpn", ...]``.
        """
        combined = set(self.detect_system_languages()) | set(installed_app_tessdata_languages(self._tessdata_dir))
        return sorted(combined)

    @contextmanager
    def _tessdata_env(self, lang_code: str, config: str) -> Iterator[None]:
        if "--tessdata-dir" in config:
            yield
            return
        app_langs = set(installed_app_tessdata_languages(self._tessdata_dir))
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
            with self._tessdata_env(lang_code, config):
                if self._use_cv2_contour:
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
                    result = str(
                        self._pytesseract.image_to_string(
                            processed, lang=lang_code, config=config
                        )
                    )
            cleaned = result.strip()
            logger.debug(
                "Tesseract text OCR finished: lang=%s chars=%d elapsed=%.0fms",
                lang_code,
                len(cleaned),
                (time.perf_counter() - started) * 1000.0,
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
            with self._tessdata_env(lang_code, config):
                if self._use_cv2_contour:
                    blocks = self._extract_cv2_blocks(
                        image, lang_code, config, output_dict, run_id, block_grouping=block_grouping
                    )
                else:
                    processed = _preprocess(image, grayscale=self._grayscale)
                    data = self._pytesseract.image_to_data(
                        processed,
                        lang=lang_code,
                        config=config,
                        output_type=output_dict,
                    )
                    blocks = _group_tesseract_data_blocks(
                        data, image.width, image.height, block_grouping=block_grouping
                    )
            logger.debug(
                "Tesseract block OCR finished: lang=%s blocks=%d elapsed=%.0fms",
                lang_code,
                len(blocks),
                (time.perf_counter() - started) * 1000.0,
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
        try:
            import cv2
        except ImportError as exc:
            raise OCRError("opencv-python is required for contour OCR mode.") from exc

        rgb = image.convert("RGB")
        open_cv_image = np.array(rgb)[:, :, ::-1].copy()
        gray_img = cv2.cvtColor(open_cv_image, cv2.COLOR_BGR2GRAY)
        if self._background_mode == "Auto-Detect":
            is_light = float(np.mean(open_cv_image)) > 127
        else:
            is_light = self._background_mode == "Light"
        thresh_type = cv2.THRESH_BINARY_INV if is_light else cv2.THRESH_BINARY
        _, thresh = cv2.threshold(gray_img, 0, 255, cv2.THRESH_OTSU | thresh_type)
        rect_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (18, 18))
        dilation = cv2.dilate(thresh, rect_kernel, iterations=1)
        contours, _ = cv2.findContours(dilation, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not contours:
            processed = _preprocess(image, grayscale=self._grayscale)
            data = self._pytesseract.image_to_data(
                processed, lang=lang_code, config=config, output_type=output_dict
            )
            return _group_tesseract_data_blocks(
                data, image.width, image.height, block_grouping=block_grouping
            )

        base_img = gray_img if self._grayscale else open_cv_image
        blocks: list[OCRTextBlock] = []
        for cnt in contours[::-1]:
            cx, cy, cw, ch = cv2.boundingRect(cnt)
            cropped = base_img[cy : cy + ch, cx : cx + cw]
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
