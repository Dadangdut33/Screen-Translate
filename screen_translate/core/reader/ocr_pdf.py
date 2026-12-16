"""Foxit-style searchable PDF creation from OCR text blocks or native Tesseract PDF pages."""

from __future__ import annotations

import threading
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from screen_translate.core.ocr.base import OCRTextBlock


def _select_font_for_text(fitz_mod: Any, text: str, cache: dict[str, Any]) -> Any:
    needs_unicode = any(ord(ch) > 127 for ch in text)
    key = "cjk" if needs_unicode else "helv"
    if key in cache:
        return cache[key]
    if needs_unicode:
        for candidate in ("cjk", "china-s", "japan", "helv"):
            try:
                font = fitz_mod.Font(candidate)
                cache[key] = font
                return font
            except Exception:
                continue
    font = fitz_mod.Font("helv")
    cache[key] = font
    return font


def _write_invisible_ocr_blocks(
    fitz_mod: Any,
    page: Any,
    blocks: list[OCRTextBlock],
    img_width: int,
    img_height: int,
    font_cache: dict[str, Any],
) -> None:
    if not blocks or img_width <= 0 or img_height <= 0:
        return
    rect = page.rect
    sx = float(rect.width) / float(img_width)
    sy = float(rect.height) / float(img_height)

    tw = fitz_mod.TextWriter(rect)
    wrote_any = False
    for block in blocks:
        cleaned = " ".join(str(block.text or "").split()).strip()
        if not cleaned:
            continue
        lines = [ln.strip() for ln in str(block.text or "").splitlines() if ln.strip()] or [cleaned]
        box_h = max(8.0, float(block.height) * sy)
        box_x = float(block.x) * sx
        box_y = float(block.y) * sy
        line_step = box_h / max(1, len(lines))
        fontsize = max(4.5, min(72.0, line_step * 0.85))
        for idx, line in enumerate(lines):
            font = _select_font_for_text(fitz_mod, line, font_cache)
            baseline_y = min(float(rect.height) - 2.0, box_y + line_step * (idx + 0.85))
            pos = fitz_mod.Point(max(0.0, box_x), max(fontsize, baseline_y))
            try:
                tw.append(pos, line, font=font, fontsize=fontsize)
                wrote_any = True
            except Exception:
                # Fallback character-level filtering or ASCII replacement only on hard glyph failure
                safe = line.encode("ascii", errors="ignore").decode("ascii").strip()
                if safe:
                    try:
                        tw.append(pos, safe, font=_select_font_for_text(fitz_mod, safe, font_cache), fontsize=fontsize)
                        wrote_any = True
                    except Exception:
                        pass
    if wrote_any:
        # render_mode=3 keeps the text invisible over the scanned image while remaining selectable & searchable.
        tw.write_text(page, render_mode=3, overlay=True)


def make_pdf_searchable(
    input_pdf: Path,
    output_pdf: Path,
    *,
    recognize_blocks_fn: Callable[[Any], list[OCRTextBlock]] | None = None,
    tesseract_pdf_fn: Callable[[Any], bytes | None] | None = None,
    dpi: int = 200,
    skip_selectable: bool = True,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, int]:
    """Create an atomically saved searchable PDF by embedding an invisible OCR text layer."""
    import pymupdf
    from PIL import Image

    if recognize_blocks_fn is None and tesseract_pdf_fn is None:
        raise ValueError("Provide either recognize_blocks_fn or tesseract_pdf_fn.")

    src = Path(input_pdf)
    dst = Path(output_pdf)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    fitz_mod: Any = pymupdf

    ocr_pages = 0
    skipped_pages = 0
    font_cache: dict[str, Any] = {}

    try:
        with fitz_mod.open(str(src)) as in_doc, fitz_mod.open() as out_doc:
            total = len(in_doc)
            if total == 0:
                raise ValueError("The input PDF has 0 pages.")

            with NamedTemporaryFile(dir=dst.parent, suffix=".pdf", delete=False) as tmp_holder:
                tmp_path = Path(tmp_holder.name)

            for idx in range(total):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("OCR searchable PDF job cancelled.")

                page = in_doc[idx]
                existing_len = len(page.get_text("text").strip())
                if skip_selectable and existing_len >= 20:
                    out_doc.insert_pdf(in_doc, from_page=idx, to_page=idx)
                    skipped_pages += 1
                    if on_progress is not None:
                        on_progress(idx + 1, total, f"Page {idx + 1}/{total}: skipped (already selectable)")
                    continue

                if on_progress is not None:
                    on_progress(idx + 1, total, f"Page {idx + 1}/{total}: rendering & running OCR…")

                pix = page.get_pixmap(dpi=max(100, min(400, int(dpi))), alpha=False)
                with Image.open(BytesIO(pix.tobytes("png"))) as opened:
                    pil_img = opened.convert("RGB")

                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("OCR searchable PDF job cancelled.")

                inserted_native = False
                if tesseract_pdf_fn is not None:
                    raw_pdf = tesseract_pdf_fn(pil_img)
                    if raw_pdf:
                        with fitz_mod.open("pdf", raw_pdf) as tess_doc:
                            if len(tess_doc) > 0:
                                out_doc.insert_pdf(tess_doc, from_page=0, to_page=0)
                                inserted_native = True

                if not inserted_native:
                    out_doc.insert_pdf(in_doc, from_page=idx, to_page=idx)
                    if recognize_blocks_fn is not None:
                        blocks = recognize_blocks_fn(pil_img)
                        out_page = out_doc[-1]
                        _write_invisible_ocr_blocks(
                            pymupdf,
                            out_page,
                            blocks,
                            pil_img.width,
                            pil_img.height,
                            font_cache,
                        )

                ocr_pages += 1
                if on_progress is not None:
                    on_progress(idx + 1, total, f"Page {idx + 1}/{total}: added searchable text layer")

            out_doc.save(str(tmp_path), garbage=3, deflate=True)

        tmp_path.replace(dst)
        return {"total": total, "ocr_pages": ocr_pages, "skipped_pages": skipped_pages}
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
