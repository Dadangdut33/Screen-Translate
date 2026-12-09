"""Shared screen capture helpers for capture-window and snip flows."""

from __future__ import annotations

import io
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QGuiApplication, QImage, QPixmap

from screen_translate.core.ocr_images import (
    OCRImageRecord,
    append_ocr_image_record,
    save_ocr_image,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MonitorInfo:
    """Live snapshot of one display reported by Qt."""

    index: int
    name: str
    manufacturer: str
    model: str
    is_primary: bool
    geometry: QRect
    available_geometry: QRect
    device_pixel_ratio: float
    logical_dpi_x: float
    logical_dpi_y: float
    refresh_rate: float

    @property
    def physical_width(self) -> int:
        return max(1, round(self.geometry.width() * self.device_pixel_ratio))

    @property
    def physical_height(self) -> int:
        return max(1, round(self.geometry.height() * self.device_pixel_ratio))

    @property
    def scale_percent(self) -> int:
        return max(1, round(self.device_pixel_ratio * 100))


def get_display_layout() -> tuple[list[MonitorInfo], QRect]:
    """Query the live display layout from Qt without caching."""
    screens = list(QGuiApplication.screens())
    primary = QGuiApplication.primaryScreen()
    monitors: list[MonitorInfo] = []
    virtual_rect = QRect()

    for idx, scr in enumerate(screens):
        geo = QRect(scr.geometry())
        avail = QRect(scr.availableGeometry())
        dpr = float(scr.devicePixelRatio() or 1.0)
        dpi_x = float(scr.logicalDotsPerInchX() or 96.0)
        dpi_y = float(scr.logicalDotsPerInchY() or 96.0)
        refresh = float(scr.refreshRate() or 0.0)
        monitors.append(
            MonitorInfo(
                index=idx,
                name=str(scr.name() or f"Display {idx + 1}"),
                manufacturer=str(scr.manufacturer() or "").strip(),
                model=str(scr.model() or "").strip(),
                is_primary=(scr == primary),
                geometry=geo,
                available_geometry=avail,
                device_pixel_ratio=dpr,
                logical_dpi_x=dpi_x,
                logical_dpi_y=dpi_y,
                refresh_rate=refresh,
            )
        )
        virtual_rect = geo if virtual_rect.isNull() else virtual_rect.united(geo)

    return monitors, virtual_rect


def virtual_desktop_geometry() -> QRect:
    """Return the live bounding rectangle covering all connected monitors."""
    _monitors, virtual_rect = get_display_layout()
    if not virtual_rect.isNull():
        return virtual_rect
    primary = QGuiApplication.primaryScreen()
    return QRect(primary.virtualGeometry()) if primary is not None else QRect()


def detect_display_environment() -> dict[str, Any]:
    """Return live OS, display-server, Qt plugin, and external capture tool info."""
    session_type = os.environ.get("XDG_SESSION_TYPE", "").strip()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").strip()
    qt_platform = ""
    try:
        qt_platform = str(QGuiApplication.platformName() or "")
    except Exception:
        pass
    tools = {
        "spectacle": shutil.which("spectacle") is not None,
        "gdbus": shutil.which("gdbus") is not None,
        "grim": shutil.which("grim") is not None,
    }
    return {
        "platform": sys.platform,
        "qt_platform": qt_platform,
        "session_type": session_type or ("windows" if sys.platform == "win32" else ("darwin" if sys.platform == "darwin" else "unknown")),
        "desktop": desktop or ("Windows" if sys.platform == "win32" else ("macOS" if sys.platform == "darwin" else "unknown")),
        "preferred_native_snip_backend": preferred_interactive_snip_backend(),
        "external_tools": tools,
    }


class CaptureCancelledError(Exception):
    """Raised when the user cancels an interactive capture flow."""


def pixmap_to_pil(pixmap: QPixmap) -> object | None:
    """Convert a QPixmap to a Pillow Image."""
    try:
        from PIL import Image

        img = pixmap.toImage().convertToFormat(QImage.Format.Format_RGB32)
        bits = img.bits()
        if bits is None:
            return None
        bits.setsize(img.sizeInBytes())
        return Image.frombytes(
            "RGB",
            (img.width(), img.height()),
            bytes(bits),
            "raw",
            "BGRX",
        )
    except Exception as exc:
        logger.exception("capture pixmap_to_pil failed: %s", exc)
        return None


def compute_frame_signature(
    image: Any,
    size: tuple[int, int] = (64, 32),
) -> bytes:
    """Return a lightly smoothed grayscale thumbnail signature for noise-resilient live diff."""
    blurred = image.convert("L").filter(ImageFilter.BoxBlur(1))
    thumb = blurred.resize(size, Image.Resampling.BILINEAR)
    return bytes(thumb.tobytes())


def frame_changed_percent(
    prev_sig: bytes | None,
    curr_sig: bytes | None,
    *,
    pixel_delta: int = 34,
    compensate_brightness: bool = True,
) -> float:
    """Return percentage (0.0-100.0) of sampled pixels differing by more than *pixel_delta*."""
    if not prev_sig or not curr_sig or len(prev_sig) != len(curr_sig):
        return 100.0
    if compensate_brightness:
        mean_shift = (sum(curr_sig) - sum(prev_sig)) / len(curr_sig)
        changed = sum(
            1
            for a, b in zip(prev_sig, curr_sig, strict=True)
            if abs((b - a) - mean_shift) > pixel_delta
        )
    else:
        changed = sum(
            1
            for a, b in zip(prev_sig, curr_sig, strict=True)
            if abs(a - b) > pixel_delta
        )
    return (changed / len(curr_sig)) * 100.0


def frame_has_content(
    image: Any,
    *,
    edge_delta: int = 16,
    min_edge_pct: float = 0.25,
) -> bool:
    """Return False when *image* is visually blank/uniform (no crisp text/edges)."""
    if image is None:
        return False
    w_orig, h_orig = getattr(image, "size", (0, 0))
    if w_orig < 4 or h_orig < 4:
        return False
    w, h = 128, 64
    raw = bytes(image.convert("L").resize((w, h), Image.Resampling.BILINEAR).tobytes())
    edges = 0
    for y in range(h):
        row = y * w
        for x in range(w - 1):
            p = raw[row + x]
            if abs(p - raw[row + x + 1]) >= edge_delta:
                edges += 1
            elif y + 1 < h and abs(p - raw[row + w + x]) >= edge_delta:
                edges += 1
    return (edges / (w * h)) * 100.0 >= min_edge_pct


def captured_dir() -> Path:
    """Return the application's captured-images directory (defaults to ``<settings_dir>/captured``)."""
    from screen_translate.config.settings import resolve_saved_images_directory

    return resolve_saved_images_directory()


def capture_filename(prefix: str = "capture") -> str:
    """Generate a timestamped filename for external capture tools."""
    return f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"


def save_cropped_image(
    image: Any,
    prefix: str = "cropped_capture",
    *,
    run_id: str | None = None,
    tag: str = "capture_cropped",
    source: str = "capture",
) -> OCRImageRecord | None:
    """Persist a captured image for debugging, optionally tagging it for OCR history."""
    try:
        output_path = captured_dir() / capture_filename(prefix=prefix)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if run_id:
            record = save_ocr_image(
                image.convert("RGB") if hasattr(image, "convert") else image,
                output_path=output_path,
                run_id=run_id,
                tag=tag,
                source=source,
            )
            logger.info("Saved tagged OCR image to %s (%s)", output_path, tag)
            return record
        image.save(output_path)
        logger.info("Saved cropped capture to %s", output_path)
    except Exception as exc:
        logger.exception("Could not save cropped capture: %s", exc)
    return None


def _grab_single_screen_rect(screen: Any, global_rect: QRect) -> object | None:
    """Grab *global_rect* from *screen* using coordinates local to that screen."""
    screen_geo = screen.geometry()
    local_x = global_rect.x() - screen_geo.x()
    local_y = global_rect.y() - screen_geo.y()
    pixmap: QPixmap = screen.grabWindow(
        0,
        local_x,
        local_y,
        max(1, global_rect.width()),
        max(1, global_rect.height()),
    )
    if pixmap.isNull():
        return None
    return pixmap_to_pil(pixmap)


def _grab_multi_screen_rect(capture_rect: QRect) -> object | None:
    """Stitch grabs from every live QScreen intersecting *capture_rect*."""
    screens = list(QGuiApplication.screens())
    intersections: list[tuple[Any, QRect]] = []
    for scr in screens:
        inter = capture_rect.intersected(scr.geometry())
        if not inter.isEmpty() and inter.width() > 0 and inter.height() > 0:
            intersections.append((scr, inter))
    if not intersections:
        return None
    if len(intersections) == 1:
        scr, inter = intersections[0]
        return _grab_single_screen_rect(scr, inter)

    canvas = Image.new("RGB", (max(1, capture_rect.width()), max(1, capture_rect.height())), (0, 0, 0))
    any_grabbed = False
    for scr, inter in intersections:
        piece = _grab_single_screen_rect(scr, inter)
        if piece is None or not isinstance(piece, Image.Image):
            continue
        any_grabbed = True
        if piece.size != (inter.width(), inter.height()):
            piece = piece.resize((inter.width(), inter.height()), Image.Resampling.LANCZOS)
        canvas.paste(piece, (inter.x() - capture_rect.x(), inter.y() - capture_rect.y()))
    return canvas if any_grabbed else None


def capture_rect_image(
    capture_rect: QRect,
    screen: Any,
    *,
    keep_full_image: bool,
    backend: str,
    run_id: str | None = None,
) -> object | None:
    """Capture a global rectangle, handling multi-monitor coords and external fallbacks."""
    if screen is None:
        return None

    # Check live screens so spanning rectangles and negative-offset secondary monitors work accurately.
    live_screens = list(QGuiApplication.screens())
    grabbed: object | None = None
    if live_screens:
        intersecting = [s for s in live_screens if capture_rect.intersects(s.geometry())]
        if len(intersecting) > 1:
            grabbed = _grab_multi_screen_rect(capture_rect)
        elif len(intersecting) == 1:
            grabbed = _grab_single_screen_rect(intersecting[0], capture_rect)

    if grabbed is None:
        grabbed = _grab_single_screen_rect(screen, capture_rect)

    if grabbed is not None:
        if keep_full_image:
            save_cropped_image(
                grabbed,
                prefix="capture",
                run_id=run_id,
                tag="capture_raw",
                source="capture",
            )
        return grabbed

    return _capture_with_external_tool(
        capture_rect,
        screen,
        keep_full_image=keep_full_image,
        backend=backend,
        run_id=run_id,
    )


def capture_rect_image_diagnostic(
    capture_rect: QRect,
    *,
    backend: str = "Auto",
) -> tuple[object | None, dict[str, Any]]:
    """Run a diagnostic capture and return ``(pil_image, info_dict)`` without saving files."""
    t0 = time.perf_counter()
    live_screens = list(QGuiApplication.screens())
    intersecting = [s for s in live_screens if capture_rect.intersects(s.geometry())]
    screen = (
        intersecting[0]
        if intersecting
        else (QGuiApplication.screenAt(capture_rect.center()) or QGuiApplication.primaryScreen())
    )
    method = "none"
    error = ""
    image: object | None = None

    try:
        if len(intersecting) > 1:
            image = _grab_multi_screen_rect(capture_rect)
            if image is not None:
                method = f"Qt multi-screen stitch ({len(intersecting)} displays)"
        if image is None and screen is not None:
            image = _grab_single_screen_rect(screen, capture_rect)
            if image is not None:
                method = f"Qt QScreen.grabWindow ({screen.name()})"
        if image is None and screen is not None:
            image = _capture_with_external_tool(
                capture_rect,
                screen,
                keep_full_image=False,
                backend=backend,
                run_id=None,
            )
            if image is not None:
                method = f"External tool ({backend})"
    except Exception as exc:
        error = str(exc)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    size = getattr(image, "size", None)
    info = {
        "rect": capture_rect.getRect(),
        "intersecting_screens": [str(s.name()) for s in intersecting],
        "method": method,
        "elapsed_ms": elapsed_ms,
        "captured_size": size,
        "success": image is not None,
        "error": error or ("" if image is not None else "No capture backend returned an image."),
    }
    return image, info


def capture_interactive_region_image(
    *,
    keep_full_image: bool,
    backend: str,
    run_id: str | None = None,
) -> object | None:
    """Capture a user-selected screen region via desktop-native tools.

    Raises:
        CaptureCancelledError: If the user cancels the interactive capture UI.
    """
    if backend == "Spectacle":
        return _capture_interactive_with_spectacle(
            keep_full_image=keep_full_image,
            run_id=run_id,
        )
    if backend == "GNOME Shell":
        return _capture_interactive_with_gnome_shell(
            keep_full_image=keep_full_image,
            run_id=run_id,
        )

    return None


def preferred_interactive_snip_backend() -> str | None:
    """Return the preferred desktop-native interactive snip backend, if any."""
    session = os.environ.get("XDG_SESSION_TYPE", "").lower()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if session != "wayland":
        return None
    if "kde" in desktop or "plasma" in desktop:
        return "Spectacle"
    if "gnome" in desktop:
        return "GNOME Shell"
    return None


def _capture_with_grim(x: int, y: int, width: int, height: int) -> object | None:
    """Use grim as a Wayland-friendly capture fallback for a screen region."""
    if shutil.which("grim") is None:
        return None

    logger.debug(
        "Attempting grim capture for region x=%d y=%d width=%d height=%d",
        x,
        y,
        width,
        height,
    )
    try:
        from PIL import Image

        geometry = f"{x},{y} {max(1, width)}x{max(1, height)}"
        result = subprocess.run(
            ["grim", "-g", geometry, "-"],
            check=True,
            capture_output=True,
        )
        if not result.stdout:
            return None
        image = Image.open(io.BytesIO(result.stdout))
        return image.convert("RGB")
    except subprocess.CalledProcessError as exc:
        logger.error(
            "grim region capture failed with stderr: %s",
            exc.stderr.decode(errors="replace").strip(),
        )
        return None
    except Exception as exc:
        logger.exception("grim region capture failed: %s", exc)
        return None


def _capture_with_spectacle(
    capture_rect: QRect,
    screen: object,
    *,
    keep_full_image: bool,
    run_id: str | None = None,
) -> object | None:
    """Use Spectacle background mode and crop the requested region locally."""
    if shutil.which("spectacle") is None:
        return None

    logger.debug(
        "Attempting Spectacle capture for region %s with keep_full_image=%s",
        capture_rect.getRect(),
        keep_full_image,
    )
    try:
        output_dir = captured_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = output_dir / capture_filename(prefix="full_capture")

        try:
            result = subprocess.run(
                ["spectacle", "-b", "-n", "-f", "-o", str(tmp_path)],
                check=True,
                capture_output=True,
            )
            if result.stderr:
                logger.debug(
                    "spectacle stderr: %s",
                    result.stderr.decode(errors="replace").strip(),
                )

            with Image.open(tmp_path) as image:
                virtual_geometry = (
                    screen.virtualGeometry()
                    if hasattr(screen, "virtualGeometry")
                    else capture_rect
                )
                crop_left = max(0, capture_rect.x() - virtual_geometry.x())
                crop_top = max(0, capture_rect.y() - virtual_geometry.y())
                crop_right = max(crop_left + 1, crop_left + capture_rect.width())
                crop_bottom = max(crop_top + 1, crop_top + capture_rect.height())
                crop_box = (
                    crop_left,
                    crop_top,
                    min(image.width, crop_right),
                    min(image.height, crop_bottom),
                )
                logger.debug(
                    "Spectacle crop: file=%s image_size=%s virtual_geometry=%s capture_rect=%s crop_box=%s keep_full=%s",
                    tmp_path,
                    image.size,
                    (
                        virtual_geometry.getRect()
                        if hasattr(virtual_geometry, "getRect")
                        else virtual_geometry
                    ),
                    capture_rect.getRect(),
                    crop_box,
                    keep_full_image,
                )
                pil_image = image.convert("RGB")
                if keep_full_image and run_id:
                    append_ocr_image_record(
                        run_id=run_id,
                        tag="capture_full",
                        path=tmp_path,
                        source="spectacle",
                    )
                return pil_image.crop(crop_box)
        finally:
            if not keep_full_image:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    except subprocess.CalledProcessError as exc:
        logger.error(
            "spectacle full capture failed with stderr: %s",
            exc.stderr.decode(errors="replace").strip(),
        )
        return None
    except Exception as exc:
        logger.exception("spectacle full capture failed: %s", exc)
        return None


def _capture_with_gnome_shell(
    capture_rect: QRect,
    *,
    keep_full_image: bool,
    run_id: str | None = None,
) -> object | None:
    """Use GNOME Shell's screenshot D-Bus API for area capture."""
    if shutil.which("gdbus") is None:
        return None

    logger.debug(
        "Attempting GNOME Shell capture for region %s with keep_full_image=%s",
        capture_rect.getRect(),
        keep_full_image,
    )
    try:
        output_dir = captured_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = output_dir / capture_filename(prefix="gnome_capture")

        result = subprocess.run(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell.Screenshot",
                "--object-path",
                "/org/gnome/Shell/Screenshot",
                "--method",
                "org.gnome.Shell.Screenshot.ScreenshotArea",
                str(capture_rect.x()),
                str(capture_rect.y()),
                str(max(1, capture_rect.width())),
                str(max(1, capture_rect.height())),
                "false",
                str(tmp_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        success, filename_used = _parse_gnome_screenshot_result(result.stdout)
        if not success:
            logger.error(
                "GNOME Shell ScreenshotArea reported failure for rect %s",
                capture_rect.getRect(),
            )
            return None

        final_path = Path(filename_used) if filename_used else tmp_path
        with Image.open(final_path) as image:
            pil_image = image.convert("RGB")
            if keep_full_image and run_id:
                target_path = tmp_path if final_path != tmp_path else final_path
                if final_path != target_path:
                    pil_image.save(target_path)
                append_ocr_image_record(
                    run_id=run_id,
                    tag="gnome_capture",
                    path=target_path,
                    source="gnome-shell",
                )
            elif keep_full_image and final_path != tmp_path:
                pil_image.save(tmp_path)
            return pil_image
    except subprocess.CalledProcessError as exc:
        logger.error(
            "GNOME Shell ScreenshotArea failed with stderr: %s",
            exc.stderr.strip(),
        )
        return None
    except Exception as exc:
        logger.exception("GNOME Shell ScreenshotArea failed: %s", exc)
        return None
    finally:
        if not keep_full_image:
            for candidate in (locals().get("tmp_path"), locals().get("final_path")):
                if isinstance(candidate, Path):
                    try:
                        candidate.unlink()
                    except OSError:
                        pass


def _capture_interactive_with_gnome_shell(
    *,
    keep_full_image: bool,
    run_id: str | None = None,
) -> object | None:
    """Use GNOME Shell's native area picker and screenshot D-Bus methods."""
    if shutil.which("gdbus") is None:
        return None

    logger.debug(
        "Attempting GNOME Shell interactive capture with keep_full_image=%s",
        keep_full_image,
    )
    try:
        result = subprocess.run(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell.Screenshot",
                "--object-path",
                "/org/gnome/Shell/Screenshot",
                "--method",
                "org.gnome.Shell.Screenshot.SelectArea",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        capture_rect = _parse_gnome_select_area_result(result.stdout)
        if (
            capture_rect is None
            or capture_rect.width() < 4
            or capture_rect.height() < 4
        ):
            raise CaptureCancelledError("GNOME Shell region selection was canceled.")
        return _capture_with_gnome_shell(
            capture_rect,
            keep_full_image=keep_full_image,
            run_id=run_id,
        )
    except subprocess.CalledProcessError as exc:
        if _looks_like_user_cancel(exc.stderr):
            raise CaptureCancelledError("GNOME Shell region selection was canceled.") from exc
        logger.error(
            "GNOME Shell SelectArea failed with stderr: %s",
            exc.stderr.strip(),
        )
        return None
    except Exception as exc:
        logger.exception("GNOME Shell SelectArea failed: %s", exc)
        return None


def _capture_interactive_with_spectacle(
    *,
    keep_full_image: bool,
    run_id: str | None = None,
) -> object | None:
    """Use Spectacle's native region picker and return the captured image."""
    if shutil.which("spectacle") is None:
        return None

    try:
        output_dir = captured_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = output_dir / capture_filename(prefix="snip_capture")

        try:
            result = subprocess.run(
                ["spectacle", "-b", "-n", "-r", "-o", str(tmp_path)],
                check=True,
                capture_output=True,
            )
            if result.stderr:
                logger.debug(
                    "spectacle snip stderr: %s",
                    result.stderr.decode(errors="replace").strip(),
                )

            with Image.open(tmp_path) as image:
                pil_image = image.convert("RGB")
                if keep_full_image and run_id:
                    append_ocr_image_record(
                        run_id=run_id,
                        tag="snip_raw",
                        path=tmp_path,
                        source="spectacle",
                    )
                logger.debug(
                    "Spectacle snip image loaded from %s with size=%s",
                    tmp_path,
                    pil_image.size,
                )
                return pil_image
        finally:
            if not keep_full_image:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    except subprocess.CalledProcessError as exc:
        if _looks_like_user_cancel(exc.stderr):
            raise CaptureCancelledError("Spectacle region selection was canceled.") from exc
        logger.error(
            "spectacle snip capture failed with stderr: %s",
            exc.stderr.decode(errors="replace").strip(),
        )
        return None
    except FileNotFoundError:
        raise CaptureCancelledError(
            "Spectacle region selection ended without creating an output file."
        ) from None
    except Exception as exc:
        logger.exception("spectacle snip capture failed: %s", exc)
        return None


def _parse_gnome_select_area_result(output: str) -> QRect | None:
    """Parse `gdbus` output from GNOME Shell SelectArea."""
    matches = re.findall(r"-?\d+", output)
    if len(matches) < 4:
        logger.error("Could not parse GNOME Shell SelectArea output: %r", output)
        return None
    x, y, width, height = [int(value) for value in matches[:4]]
    return QRect(x, y, max(1, width), max(1, height))


def _parse_gnome_screenshot_result(output: str) -> tuple[bool, str]:
    """Parse `gdbus` output from GNOME Shell ScreenshotArea."""
    success_match = re.search(r"\b(true|false)\b", output, flags=re.IGNORECASE)
    filename_match = re.search(r"'([^']+)'", output)
    success = bool(success_match and success_match.group(1).lower() == "true")
    filename_used = filename_match.group(1) if filename_match else ""
    return success, filename_used


def _looks_like_user_cancel(stderr: str | bytes | None) -> bool:
    """This is only guessing, like maybe they give out this message when its cancelled bruh."""
    if stderr is None:
        return False
    text = stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr
    lowered = text.strip().lower()
    return any(
        token in lowered
        for token in (
            "cancel",
            "canceled",
            "cancelled",
            "selection was canceled",
            "selection was cancelled",
        )
    )


def _capture_with_external_tool(
    capture_rect: QRect,
    screen: object,
    *,
    keep_full_image: bool,
    backend: str,
    run_id: str | None = None,
) -> object | None:
    """Try platform-specific external capture tools when Qt screen grab is blocked."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    session = os.environ.get("DESKTOP_SESSION", "").lower()

    if backend == "Spectacle":
        return _capture_with_spectacle(
            capture_rect,
            screen,
            keep_full_image=keep_full_image,
            run_id=run_id,
        )
    if backend == "GNOME Shell":
        return _capture_with_gnome_shell(
            capture_rect,
            keep_full_image=keep_full_image,
            run_id=run_id,
        )
    if backend == "grim":
        return _capture_with_grim(
            capture_rect.x(),
            capture_rect.y(),
            capture_rect.width(),
            capture_rect.height(),
        )

    if "kde" in desktop or "plasma" in desktop or "plasma" in session:
        image = _capture_with_spectacle(
            capture_rect,
            screen,
            keep_full_image=keep_full_image,
            run_id=run_id,
        )
        if image is not None:
            return image

    if "gnome" in desktop or "gnome" in session:
        image = _capture_with_gnome_shell(
            capture_rect,
            keep_full_image=keep_full_image,
            run_id=run_id,
        )
        if image is not None:
            return image

    # fall back to grim for Wayland
    return _capture_with_grim(
        capture_rect.x(),
        capture_rect.y(),
        capture_rect.width(),
        capture_rect.height(),
    )
