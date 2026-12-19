"""Embedded gallery page for saved OCR images."""

from __future__ import annotations

import logging
import math
import os
import sys
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import (
    QAction,
    QDesktopServices,
    QEnterEvent,
    QKeyEvent,
    QMouseEvent,
    QPixmap,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    DropDownPushButton,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    PushButton,
    RoundMenu,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    ToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    themeColor,
)
from qfluentwidgets.components.layout.flow_layout import AdaptiveFlowLayout

from screen_translate.core.ocr_images import (
    clear_all_captured_images,
    delete_ocr_image_records,
    delete_unavailable_ocr_records,
    list_captured_orphans,
    load_ocr_image_manifest,
)
from screen_translate.ui.screen_capture import captured_dir
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets.icons import load_qta_icon

logger = logging.getLogger(__name__)


def _open_local_path(target: str | Path, *, parent: QWidget | None = None) -> bool:
    """Open a local image or folder reliably across OSes without transient ShellExecute URL errors."""
    raw = str(target or "").strip()
    if not raw:
        return False
    try:
        path = Path(raw).expanduser()
        if path.exists():
            path = path.resolve()
    except OSError as exc:
        logger.warning("Invalid local path %r: %s", raw, exc)
        path = Path(raw)

    if not path.exists():
        logger.warning("Cannot open missing local path: %s", path)
        if parent is not None:
            InfoBar.warning(
                "Path Unavailable",
                f"Could not find:\n{path}",
                parent=parent,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
            )
        return False

    if sys.platform == "win32":
        startfile = getattr(os, "startfile", None)
        if callable(startfile):
            try:
                startfile(str(path))
                return True
            except OSError as exc:
                logger.warning("os.startfile failed for %s (%s); trying QDesktopServices", path, exc)

    if QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        return True

    logger.warning("Could not open local path: %s", path)
    if parent is not None:
        InfoBar.warning(
            "Could Not Open File",
            f"Unable to open:\n{path}",
            parent=parent,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
        )
    return False


def _parse_created_at(value: str) -> datetime:
    """Parse stored timestamps defensively."""
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return datetime.now().astimezone()


def _display_timestamp(value: str) -> str:
    """Return a compact local timestamp string."""
    return _parse_created_at(value).strftime("%Y-%m-%d %H:%M")


class _PreviewScrollArea(SmoothScrollArea):
    """Scroll area supporting cursor-anchored wheel zoom, drag panning, and double-click toggle."""

    def __init__(self, dialog: _ImagePreviewDialog, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._st_disable_wheel_scroll = True
        self._dialog = dialog
        self._panning = False
        self._pan_start = QPoint()
        self._pan_h_start = 0
        self._pan_v_start = 0

    def _can_pan(self) -> bool:
        hbar = self.horizontalScrollBar()
        vbar = self.verticalScrollBar()
        return (hbar is not None and hbar.maximum() > 0) or (
            vbar is not None and vbar.maximum() > 0
        )

    def refresh_pan_cursor(self) -> None:
        vp = self.viewport()
        if vp is None:
            return
        if self._panning:
            vp.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif self._can_pan():
            vp.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            vp.unsetCursor()

    def wheelEvent(self, event: QWheelEvent | None) -> None:  # type: ignore[override]
        if event is None:
            return
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta != 0:
            anchor = event.position().toPoint()
            if delta > 0:
                self._dialog.zoom_in(anchor_vp_pos=anchor)
            else:
                self._dialog.zoom_out(anchor_vp_pos=anchor)
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event: QMouseEvent | None) -> None:  # type: ignore[override]
        if (
            event is not None
            and event.button() == Qt.MouseButton.LeftButton
            and self._can_pan()
        ):
            self._panning = True
            self._pan_start = event.globalPosition().toPoint()
            hbar = self.horizontalScrollBar()
            vbar = self.verticalScrollBar()
            self._pan_h_start = hbar.value() if hbar is not None else 0
            self._pan_v_start = vbar.value() if vbar is not None else 0
            self.refresh_pan_cursor()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent | None) -> None:  # type: ignore[override]
        if self._panning and event is not None:
            delta = event.globalPosition().toPoint() - self._pan_start
            hbar = self.horizontalScrollBar()
            vbar = self.verticalScrollBar()
            if hbar is not None:
                hbar.setValue(self._pan_h_start - delta.x())
            if vbar is not None:
                vbar.setValue(self._pan_v_start - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:  # type: ignore[override]
        if (
            self._panning
            and event is not None
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._panning = False
            self.refresh_pan_cursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent | None) -> None:  # type: ignore[override]
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            self._dialog.toggle_fit_or_actual(anchor_vp_pos=event.position().toPoint())
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _ImagePreviewDialog(QDialog):
    """In-app preview modal shown when clicking an OCR image card."""

    _MIN_ZOOM = 0.1
    _MAX_ZOOM = 8.0
    _ZOOM_STEP = 1.25

    def __init__(self, item: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._item = item
        self._path = str(item.get("path", ""))
        self._raw_pixmap = QPixmap(self._path)
        self._fit_mode = True
        self._zoom_factor = 1.0

        file_name = Path(self._path).name or "OCR Image Preview"
        self.setWindowTitle(f"{file_name} — Preview")
        self.resize(860, 620)
        self.setMinimumSize(520, 380)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(12)

        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(2)
        title_lbl = StrongBodyLabel(file_name, self)
        title_lbl.setWordWrap(True)
        header.addWidget(title_lbl)

        meta_parts: list[str] = [str(item.get("tag", "untagged"))]
        if item.get("created_at"):
            meta_parts.append(_display_timestamp(str(item["created_at"])))
        if not self._raw_pixmap.isNull():
            meta_parts.append(f"{self._raw_pixmap.width()}x{self._raw_pixmap.height()} px")
        source = str(item.get("source", "")).strip()
        if source:
            meta_parts.append(source)
        meta_lbl = CaptionLabel(" · ".join(meta_parts), self)
        meta_lbl.setWordWrap(True)
        header.addWidget(meta_lbl)
        header_row.addLayout(header, 1)

        zoom_row = QHBoxLayout()
        zoom_row.setContentsMargins(0, 0, 0, 0)
        zoom_row.setSpacing(4)

        self._btn_zoom_out = ToolButton(load_qta_icon("mdi6.magnify-minus-outline"), self)
        self._btn_zoom_out.setFixedSize(30, 30)
        self._btn_zoom_out.setToolTip("Zoom out (-)")
        self._btn_zoom_out.clicked.connect(lambda: self.zoom_out())
        zoom_row.addWidget(self._btn_zoom_out)

        self._lbl_zoom = CaptionLabel("100%", self)
        self._lbl_zoom.setFixedWidth(46)
        self._lbl_zoom.setAlignment(Qt.AlignmentFlag.AlignCenter)
        zoom_row.addWidget(self._lbl_zoom)

        self._btn_zoom_in = ToolButton(load_qta_icon("mdi6.magnify-plus-outline"), self)
        self._btn_zoom_in.setFixedSize(30, 30)
        self._btn_zoom_in.setToolTip("Zoom in (+)")
        self._btn_zoom_in.clicked.connect(lambda: self.zoom_in())
        zoom_row.addWidget(self._btn_zoom_in)

        self._btn_zoom_fit = ToolButton(load_qta_icon("mdi6.fit-to-screen-outline"), self)
        self._btn_zoom_fit.setFixedSize(30, 30)
        self._btn_zoom_fit.setToolTip("Fit to window (0)")
        self._btn_zoom_fit.clicked.connect(lambda: self.fit_to_window())
        zoom_row.addWidget(self._btn_zoom_fit)

        self._btn_zoom_actual = PushButton("100%", self)
        self._btn_zoom_actual.setFixedHeight(30)
        self._btn_zoom_actual.setToolTip("Actual size 1:1 (1)")
        self._btn_zoom_actual.clicked.connect(lambda: self.reset_zoom_actual())
        zoom_row.addWidget(self._btn_zoom_actual)

        header_row.addLayout(zoom_row)
        layout.addLayout(header_row)

        self._scroll = _PreviewScrollArea(self, self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self._stage = QWidget(self._scroll)
        self._stage.setObjectName("OCRPreviewStage")
        stage_layout = QVBoxLayout(self._stage)
        stage_layout.setContentsMargins(8, 8, 8, 8)
        stage_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._preview_label = QLabel(self._stage)
        self._preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        stage_layout.addWidget(self._preview_label, 0, Qt.AlignmentFlag.AlignCenter)

        self._scroll.setWidget(self._stage)
        self._scroll.enableTransparentBackground()
        layout.addWidget(self._scroll, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)

        self._btn_open_ext = PushButton("Open Externally", self)
        self._btn_open_ext.setIcon(load_qta_icon("mdi6.open-in-new"))
        self._btn_open_ext.clicked.connect(
            lambda: _open_local_path(self._path, parent=self)
        )
        footer.addWidget(self._btn_open_ext)

        self._btn_open_folder = PushButton("Open Folder", self)
        self._btn_open_folder.setIcon(load_qta_icon("mdi6.folder-open-outline"))
        self._btn_open_folder.clicked.connect(
            lambda: _open_local_path(Path(self._path).parent, parent=self)
        )
        footer.addWidget(self._btn_open_folder)

        self._btn_copy = PushButton("Copy Image", self)
        self._btn_copy.setIcon(load_qta_icon("mdi6.content-copy"))
        self._btn_copy.setEnabled(not self._raw_pixmap.isNull())
        self._btn_copy.clicked.connect(self._copy_pixmap)
        footer.addWidget(self._btn_copy)

        footer.addStretch(1)

        btn_close = PushButton("Close", self)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        layout.addLayout(footer)

        self._apply_stage_style()
        qconfig.themeChanged.connect(self._apply_stage_style)
        self.finished.connect(self._disconnect_theme)
        self._update_scaled_pixmap()

    def _disconnect_theme(self, _result: int = 0) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_stage_style)
        except (TypeError, RuntimeError):
            pass

    def _apply_stage_style(self) -> None:
        if isDarkTheme():
            bg = "rgba(255, 255, 255, 0.04)"
            border = "rgba(255, 255, 255, 0.08)"
        else:
            bg = "rgba(0, 0, 0, 0.03)"
            border = "rgba(0, 0, 0, 0.08)"
        self._stage.setStyleSheet(
            f"QWidget#OCRPreviewStage {{ background-color: {bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )

    def _copy_pixmap(self) -> None:
        if self._raw_pixmap.isNull():
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setPixmap(self._raw_pixmap)

    def _fit_zoom_factor(self) -> float:
        if self._raw_pixmap.isNull():
            return 1.0
        vp = self._scroll.viewport().size()
        avail_w = max(240, vp.width() - 28)
        avail_h = max(180, vp.height() - 28)
        raw_w = max(1, self._raw_pixmap.width())
        raw_h = max(1, self._raw_pixmap.height())
        fit = min(1.0, avail_w / raw_w, avail_h / raw_h)
        return max(self._MIN_ZOOM, min(self._MAX_ZOOM, fit))

    def _sync_zoom_controls(self) -> None:
        has_img = not self._raw_pixmap.isNull()
        pct = round(self._zoom_factor * 100)
        self._lbl_zoom.setText(f"{pct}%" if has_img else "--")
        self._btn_zoom_out.setEnabled(has_img and self._zoom_factor > self._MIN_ZOOM + 1e-4)
        self._btn_zoom_in.setEnabled(has_img and self._zoom_factor < self._MAX_ZOOM - 1e-4)
        self._btn_zoom_fit.setEnabled(has_img)
        self._btn_zoom_actual.setEnabled(has_img)

    def set_zoom(self, factor: float, *, anchor_vp_pos: QPoint | None = None) -> None:
        """Set explicit zoom *factor*, preserving pixel alignment around *anchor_vp_pos*."""
        if self._raw_pixmap.isNull():
            return
        clamped = max(self._MIN_ZOOM, min(self._MAX_ZOOM, float(factor)))

        rel_x = 0.5
        rel_y = 0.5
        valid_anchor = anchor_vp_pos if isinstance(anchor_vp_pos, QPoint) else None
        vp = self._scroll.viewport()
        if valid_anchor is not None and vp is not None and self._preview_label.width() > 0 and self._preview_label.height() > 0:
            pt_stage = self._stage.mapFrom(vp, valid_anchor)
            rel_x = (pt_stage.x() - self._preview_label.x()) / max(1, self._preview_label.width())
            rel_y = (pt_stage.y() - self._preview_label.y()) / max(1, self._preview_label.height())

        self._fit_mode = False
        self._zoom_factor = clamped
        self._update_scaled_pixmap()

        if valid_anchor is not None and vp is not None:
            stage_layout = self._stage.layout()
            if stage_layout is not None:
                stage_layout.activate()
            self._stage.adjustSize()
            hbar = self._scroll.horizontalScrollBar()
            vbar = self._scroll.verticalScrollBar()
            new_x = self._preview_label.x() + rel_x * self._preview_label.width()
            new_y = self._preview_label.y() + rel_y * self._preview_label.height()
            if hbar is not None:
                hbar.setValue(round(new_x - valid_anchor.x()))
            if vbar is not None:
                vbar.setValue(round(new_y - valid_anchor.y()))

    def zoom_in(self, anchor_vp_pos: QPoint | None = None) -> None:
        """Zoom in by one step."""
        self.set_zoom(self._zoom_factor * self._ZOOM_STEP, anchor_vp_pos=anchor_vp_pos)

    def zoom_out(self, anchor_vp_pos: QPoint | None = None) -> None:
        """Zoom out by one step."""
        self.set_zoom(self._zoom_factor / self._ZOOM_STEP, anchor_vp_pos=anchor_vp_pos)

    def fit_to_window(self) -> None:
        """Fit image inside the viewport (without upscaling past 100%)."""
        if self._raw_pixmap.isNull():
            return
        self._fit_mode = True
        self._update_scaled_pixmap()

    def reset_zoom_actual(self, anchor_vp_pos: QPoint | None = None) -> None:
        """Zoom to actual 1:1 (100%) pixel size."""
        self.set_zoom(1.0, anchor_vp_pos=anchor_vp_pos)

    def toggle_fit_or_actual(self, *, anchor_vp_pos: QPoint | None = None) -> None:
        """Toggle between Fit and 100% (or 200% if Fit already displays at 100%)."""
        if self._raw_pixmap.isNull():
            return
        if self._fit_mode:
            target = 2.0 if abs(self._fit_zoom_factor() - 1.0) < 0.02 else 1.0
            self.set_zoom(target, anchor_vp_pos=anchor_vp_pos)
        else:
            self.fit_to_window()

    def _update_scaled_pixmap(self) -> None:
        if self._raw_pixmap.isNull():
            self._preview_label.setText("Preview unavailable")
            self._sync_zoom_controls()
            self._scroll.refresh_pan_cursor()
            return
        if self._fit_mode:
            self._zoom_factor = self._fit_zoom_factor()
        target_w = max(1, round(self._raw_pixmap.width() * self._zoom_factor))
        target_h = max(1, round(self._raw_pixmap.height() * self._zoom_factor))
        if target_w == self._raw_pixmap.width() and target_h == self._raw_pixmap.height():
            scaled = self._raw_pixmap
        else:
            mode = (
                Qt.TransformationMode.FastTransformation
                if self._zoom_factor >= 3.0
                else Qt.TransformationMode.SmoothTransformation
            )
            scaled = self._raw_pixmap.scaled(
                target_w,
                target_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                mode,
            )
        self._preview_label.setFixedSize(scaled.size())
        self._preview_label.setPixmap(scaled)
        self._sync_zoom_controls()
        self._scroll.refresh_pan_cursor()

    def keyPressEvent(self, event: QKeyEvent | None) -> None:  # type: ignore[override]
        if event is not None:
            key = event.key()
            if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                self.zoom_in()
                event.accept()
                return
            if key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
                self.zoom_out()
                event.accept()
                return
            if key == Qt.Key.Key_0:
                self.fit_to_window()
                event.accept()
                return
            if key == Qt.Key.Key_1:
                self.reset_zoom_actual()
                event.accept()
                return
        super().keyPressEvent(event)

    def _sync_fit_after_show(self) -> None:
        if self._fit_mode:
            self._update_scaled_pixmap()

    def showEvent(self, event: QShowEvent | None) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._fit_mode:
            self._update_scaled_pixmap()
            QTimer.singleShot(0, self._sync_fit_after_show)

    def resizeEvent(self, event: QResizeEvent | None) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self._fit_mode:
            self._update_scaled_pixmap()
        else:
            self._scroll.refresh_pan_cursor()


class _ImageCard(QFrame):
    """Gallery card for one saved OCR image with click-to-preview and subtle icon actions."""

    def __init__(
        self,
        item: dict[str, Any],
        *,
        preview_callback: Callable[[dict[str, Any]], None] | None = None,
        delete_callback: Callable[[dict[str, Any]], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.item = item
        self._preview_callback = preview_callback
        self._delete_callback = delete_callback
        self._hovered = False

        self.setObjectName("OCRImageCard")
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.setFixedHeight(262)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)

        # Thumbnail stage
        self._preview = QLabel(self)
        self._preview.setObjectName("OCRImagePreview")
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setFixedHeight(140)
        pixmap = QPixmap(str(item["path"]))
        if not pixmap.isNull():
            self._preview.setPixmap(
                pixmap.scaled(
                    244,
                    132,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            self._preview.setText("Preview unavailable")
        layout.addWidget(self._preview)

        # Tag pill + timestamp row
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(6)

        self._tag_lbl = QLabel(str(item.get("tag", "untagged")), self)
        self._tag_lbl.setObjectName("OCRImageTagPill")
        meta_row.addWidget(self._tag_lbl)
        meta_row.addStretch(1)

        self._time_lbl = CaptionLabel(_display_timestamp(str(item["created_at"])), self)
        meta_row.addWidget(self._time_lbl)
        layout.addLayout(meta_row)

        # Elided file name (full name in tooltip)
        raw_name = Path(str(item["path"])).name
        self._name_lbl = StrongBodyLabel(raw_name, self)
        self._name_lbl.setToolTip(raw_name)
        elided = self._name_lbl.fontMetrics().elidedText(
            raw_name, Qt.TextElideMode.ElideMiddle, 224
        )
        self._name_lbl.setText(elided)
        layout.addWidget(self._name_lbl)

        # Subtle secondary line + icon action row
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(4)

        sub_parts: list[str] = []
        source = str(item.get("source", "")).strip()
        if source:
            sub_parts.append(source)
        history_id = item.get("history_id")
        if history_id is not None:
            sub_parts.append(f"#{history_id}")
        self._sub_lbl = CaptionLabel(" · ".join(sub_parts), self)
        if sub_parts:
            self._sub_lbl.setToolTip(" · ".join(sub_parts))
        else:
            self._sub_lbl.hide()
        footer_row.addWidget(self._sub_lbl, 1)
        if not sub_parts:
            footer_row.addStretch(1)

        self._actions_widget = QWidget(self)
        actions_layout = QHBoxLayout(self._actions_widget)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(2)

        self._btn_preview = TransparentToolButton(self._actions_widget)
        self._btn_preview.setFixedSize(26, 26)
        self._btn_preview.setIconSize(QSize(15, 15))
        self._btn_preview.setToolTip("Preview image")
        self._btn_preview.clicked.connect(self._preview_image)

        self._btn_open = TransparentToolButton(self._actions_widget)
        self._btn_open.setFixedSize(26, 26)
        self._btn_open.setIconSize(QSize(15, 15))
        self._btn_open.setToolTip("Open in external viewer")
        self._btn_open.clicked.connect(self._open_image)

        self._btn_folder = TransparentToolButton(self._actions_widget)
        self._btn_folder.setFixedSize(26, 26)
        self._btn_folder.setIconSize(QSize(15, 15))
        self._btn_folder.setToolTip("Open containing folder")
        self._btn_folder.clicked.connect(self._open_folder)

        self._btn_delete = TransparentToolButton(self._actions_widget)
        self._btn_delete.setFixedSize(26, 26)
        self._btn_delete.setIconSize(QSize(15, 15))
        self._btn_delete.setToolTip("Delete image")
        self._btn_delete.clicked.connect(self._delete_image)

        for btn in (
            self._btn_preview,
            self._btn_open,
            self._btn_folder,
            self._btn_delete,
        ):
            actions_layout.addWidget(btn)

        self._actions_opacity = QGraphicsOpacityEffect(self._actions_widget)
        self._actions_opacity.setOpacity(0.38)
        self._actions_widget.setGraphicsEffect(self._actions_opacity)
        footer_row.addWidget(self._actions_widget)
        layout.addLayout(footer_row)

        self._refresh_card_style()
        self._refresh_button_icons()
        qconfig.themeChanged.connect(self._on_theme_changed)

    def _on_theme_changed(self) -> None:
        self._refresh_card_style()
        self._refresh_button_icons()

    def _refresh_button_icons(self) -> None:
        self._btn_preview.setIcon(load_qta_icon("mdi6.eye-outline"))
        self._btn_open.setIcon(load_qta_icon("mdi6.open-in-new"))
        self._btn_folder.setIcon(load_qta_icon("mdi6.folder-open-outline"))
        self._btn_delete.setIcon(load_qta_icon("mdi6.trash-can-outline"))

    def _refresh_card_style(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        if dark:
            card_bg = "rgba(255, 255, 255, 0.045)" if not self._hovered else "rgba(255, 255, 255, 0.075)"
            border = (
                f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 0.65)"
                if self._hovered
                else "rgba(255, 255, 255, 0.08)"
            )
            thumb_bg = "rgba(0, 0, 0, 0.34)"
            pill_bg = "rgba(255, 255, 255, 0.09)"
            pill_fg = "rgb(224, 224, 228)"
            time_fg = "rgb(161, 161, 170)"
        else:
            card_bg = "rgba(255, 255, 255, 0.88)" if not self._hovered else "rgba(255, 255, 255, 1.0)"
            border = (
                f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 0.72)"
                if self._hovered
                else "rgba(0, 0, 0, 0.08)"
            )
            thumb_bg = "rgba(0, 0, 0, 0.04)"
            pill_bg = "rgba(0, 0, 0, 0.06)"
            pill_fg = "rgb(40, 40, 46)"
            time_fg = "rgb(100, 100, 110)"

        self.setStyleSheet(
            f"""
            QFrame#OCRImageCard {{
                background-color: {card_bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            QLabel#OCRImagePreview {{
                background-color: {thumb_bg};
                border-radius: 7px;
            }}
            QLabel#OCRImageTagPill {{
                background-color: {pill_bg};
                color: {pill_fg};
                border-radius: 4px;
                padding: 2px 7px;
                font-size: 11px;
                font-weight: 600;
            }}
            """
        )
        self._time_lbl.setStyleSheet(f"color: {time_fg};")
        self._sub_lbl.setStyleSheet(f"color: {time_fg};")

    def enterEvent(self, event: QEnterEvent | None) -> None:  # type: ignore[override]
        self._hovered = True
        self._actions_opacity.setOpacity(1.0)
        self._refresh_card_style()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._hovered = False
        self._actions_opacity.setOpacity(0.38)
        self._refresh_card_style()
        super().leaveEvent(event)

    def _preview_image(self) -> None:
        if self._preview_callback is not None:
            self._preview_callback(self.item)
            return
        dlg = _ImagePreviewDialog(self.item, self.window())
        dlg.exec()

    def _open_image(self) -> None:
        _open_local_path(str(self.item["path"]), parent=self.window())

    def _open_folder(self) -> None:
        _open_local_path(Path(str(self.item["path"])).parent, parent=self.window())

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not (
                child is self._actions_widget
                or (child is not None and self._actions_widget.isAncestorOf(child))
            ):
                self._preview_image()
                event.accept()
                return
        super().mousePressEvent(event)

    def _delete_image(self) -> None:
        if self._delete_callback is not None:
            self._delete_callback(self.item)


class OCRImagesPage(QWidget):
    """Gallery page for saved OCR images and capture artifacts."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("OCRImagesPage")
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        self._focused_paths: set[str] = set()
        self._focused_run_id: str = ""
        self._page_size: int = 16
        self._current_page: int = 1
        self._total_pages: int = 1
        self._build_ui()
        self._refresh_theme_styles()
        qconfig.themeChanged.connect(self._refresh_theme_styles)
        self.refresh_gallery()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(14)

        self._header_card = QFrame(self)
        self._header_card.setObjectName("PageHeaderCard")
        header_card_layout = QVBoxLayout(self._header_card)
        header_card_layout.setContentsMargins(16, 14, 16, 14)
        header_card_layout.setSpacing(12)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        title_row.addWidget(SubtitleLabel("OCR Images", self._header_card))
        self._count_label = CaptionLabel("", self._header_card)
        title_row.addWidget(self._count_label)
        title_row.addStretch(1)
        header_card_layout.addLayout(title_row)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)

        self._group_by = ComboBox(self._header_card)
        self._group_by.addItem("By Tag", userData="tag")
        self._group_by.addItem("By Date", userData="date")
        self._group_by.currentIndexChanged.connect(self._on_filter_changed)
        header.addWidget(self._group_by)

        self._scope = ComboBox(self._header_card)
        self._scope.addItem("OCR-related only", userData="ocr_only")
        self._scope.addItem("All saved captures", userData="all")
        self._scope.currentIndexChanged.connect(self._on_filter_changed)
        header.addWidget(self._scope)

        self._search = LineEdit(self._header_card)
        self._search.setPlaceholderText("Search tag, file name, source…")
        self._search.textChanged.connect(self._on_search_changed)
        self._search.setMinimumWidth(200)
        header.addWidget(self._search, 1)

        self._btn_refresh = PushButton("Refresh", self._header_card)
        self._btn_refresh.clicked.connect(self.refresh_gallery)
        header.addWidget(self._btn_refresh)

        self._btn_utils = DropDownPushButton("Utilities", self._header_card)
        self._utils_menu = self._build_utils_menu()
        self._btn_utils.setMenu(self._utils_menu)
        header.addWidget(self._btn_utils)

        header_card_layout.addLayout(header)
        layout.addWidget(self._header_card)

        self._content = QWidget(self)
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(2, 0, 2, 0)
        self._content_layout.setSpacing(16)
        layout.addWidget(self._content, 1)

        # Pagination footer bar
        self._pagination_bar = QFrame(self)
        self._pagination_bar.setObjectName("OCRPaginationBar")
        pag_layout = QHBoxLayout(self._pagination_bar)
        pag_layout.setContentsMargins(14, 8, 14, 8)
        pag_layout.setSpacing(10)

        self._lbl_page_summary = CaptionLabel("Showing 0 of 0", self._pagination_bar)
        pag_layout.addWidget(self._lbl_page_summary)

        per_page_lbl = CaptionLabel("Per page:", self._pagination_bar)
        pag_layout.addWidget(per_page_lbl)

        self._cb_page_size = ComboBox(self._pagination_bar)
        for size_val in (12, 16, 24, 48):
            self._cb_page_size.addItem(str(size_val), userData=size_val)
        idx = self._cb_page_size.findData(self._page_size)
        if idx >= 0:
            self._cb_page_size.setCurrentIndex(idx)
        self._cb_page_size.currentIndexChanged.connect(self._on_page_size_changed)
        pag_layout.addWidget(self._cb_page_size)

        pag_layout.addStretch(1)

        self._btn_prev_page = TransparentToolButton(self._pagination_bar)
        self._btn_prev_page.setFixedSize(28, 28)
        self._btn_prev_page.setIconSize(QSize(16, 16))
        self._btn_prev_page.setToolTip("Previous page")
        self._btn_prev_page.clicked.connect(self._prev_page)
        pag_layout.addWidget(self._btn_prev_page)

        self._lbl_page_num = BodyLabel("Page 1 / 1", self._pagination_bar)
        pag_layout.addWidget(self._lbl_page_num)

        self._btn_next_page = TransparentToolButton(self._pagination_bar)
        self._btn_next_page.setFixedSize(28, 28)
        self._btn_next_page.setIconSize(QSize(16, 16))
        self._btn_next_page.setToolTip("Next page")
        self._btn_next_page.clicked.connect(self._next_page)
        pag_layout.addWidget(self._btn_next_page)

        layout.addWidget(self._pagination_bar)

    def _refresh_theme_styles(self) -> None:
        if isDarkTheme():
            card_bg = "rgba(255, 255, 255, 0.04)"
            border = "rgba(255, 255, 255, 0.08)"
            muted = "rgb(161, 161, 170)"
        else:
            card_bg = "rgba(255, 255, 255, 0.88)"
            border = "rgba(0, 0, 0, 0.08)"
            muted = "rgb(100, 100, 110)"

        surface_css = (
            f"background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px;"
        )
        self._header_card.setStyleSheet(f"QFrame#PageHeaderCard {{ {surface_css} }}")
        self._pagination_bar.setStyleSheet(f"QFrame#OCRPaginationBar {{ {surface_css} }}")
        self._count_label.setStyleSheet(f"color: {muted};")
        self._lbl_page_summary.setStyleSheet(f"color: {muted};")
        self._btn_refresh.setIcon(load_qta_icon("mdi6.refresh"))
        self._btn_utils.setIcon(load_qta_icon("mdi6.wrench-outline"))
        self._btn_prev_page.setIcon(load_qta_icon("mdi6.chevron-left"))
        self._btn_next_page.setIcon(load_qta_icon("mdi6.chevron-right"))

    def _build_utils_menu(self) -> RoundMenu:
        """Build the gallery utilities menu."""
        menu = RoundMenu(parent=self)
        action_clear = QAction("Clear all images", menu)
        action_clear.triggered.connect(self._clear_all_images)
        menu.addAction(action_clear)

        action_prune = QAction(
            "Delete dangling records (unavailable preview)",
            menu,
        )
        action_prune.triggered.connect(self._delete_unavailable_records)
        menu.addAction(action_prune)
        return menu

    def _on_filter_changed(self) -> None:
        """Refresh after grouping/scope changes."""
        self._current_page = 1
        self.refresh_gallery()

    def _on_search_changed(self, _: str) -> None:
        """Clear exact-path focus when the user types manually."""
        self._focused_paths = set()
        self._focused_run_id = ""
        self._current_page = 1
        self.refresh_gallery()

    def _on_page_size_changed(self, _index: int) -> None:
        val = self._cb_page_size.currentData()
        if isinstance(val, int) and val > 0:
            self._page_size = val
            self._current_page = 1
            self.refresh_gallery()

    def _prev_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self.refresh_gallery()

    def _next_page(self) -> None:
        if self._current_page < self._total_pages:
            self._current_page += 1
            self.refresh_gallery()

    def _clear_content(self) -> None:
        while self._content_layout.count():
            item = self._content_layout.takeAt(0)
            widget = item.widget()
            child_layout = item.layout()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            elif child_layout is not None:
                while child_layout.count():
                    inner = child_layout.takeAt(0)
                    w = inner.widget()
                    if w is not None:
                        w.hide()
                        w.setParent(None)
                        w.deleteLater()

    def _manifest_items(self) -> list[dict[str, Any]]:
        return [
            {
                "id": record.id,
                "run_id": record.run_id,
                "created_at": record.created_at,
                "tag": record.tag,
                "path": record.path,
                "source": record.source,
                "history_id": record.history_id,
            }
            for record in load_ocr_image_manifest()
        ]

    def _all_items(self) -> list[dict[str, Any]]:
        items = self._manifest_items()
        if self._scope.currentData() == "all":
            items.extend(list_captured_orphans(captured_dir()))

        if self._focused_paths:
            items = [
                item
                for item in items
                if str(item.get("path", "")) in self._focused_paths
            ]
        elif self._focused_run_id:
            items = [
                item
                for item in items
                if str(item.get("run_id", "")) == self._focused_run_id
            ]

        query = self._search.text().strip().lower()
        if not query:
            return items

        filtered: list[dict[str, Any]] = []
        for item in items:
            haystack = " ".join(
                [
                    str(item.get("tag", "")),
                    str(item.get("path", "")),
                    str(item.get("source", "")),
                    str(item.get("history_id", "")),
                    str(item.get("run_id", "")),
                    _display_timestamp(str(item.get("created_at", ""))),
                ]
            ).lower()
            if query in haystack:
                filtered.append(item)
        return filtered

    def _open_preview_dialog(self, item: dict[str, Any]) -> None:
        dlg = _ImagePreviewDialog(item, self.window())
        dlg.exec()

    def request_refresh(self) -> None:
        """Coalesce background captures until the page is visible."""
        if self.isVisible():
            self.refresh_gallery()
        else:
            self._refresh_pending = True

    def showEvent(self, event: QShowEvent | None) -> None:
        super().showEvent(event)
        if self._refresh_pending:
            self.refresh_gallery()

    def refresh_gallery(self) -> None:
        """Rebuild the current gallery page using current filters and pagination."""
        self._refresh_pending = False
        self._clear_content()
        items = sorted(
            self._all_items(),
            key=lambda item: _parse_created_at(str(item["created_at"])),
            reverse=True,
        )

        total_count = len(items)
        self._count_label.setText(
            f"{total_count} image{'s' if total_count != 1 else ''}"
        )
        self._total_pages = max(1, math.ceil(total_count / self._page_size))
        self._current_page = max(1, min(self._current_page, self._total_pages))

        if not items:
            self._lbl_page_summary.setText("Showing 0 of 0")
            self._lbl_page_num.setText("Page 1 / 1")
            self._btn_prev_page.setEnabled(False)
            self._btn_next_page.setEnabled(False)
            empty_lbl = BodyLabel("No saved OCR images found.", self._content)
            empty_lbl.setContentsMargins(6, 12, 6, 12)
            self._content_layout.addWidget(empty_lbl)
            self._content_layout.addStretch(1)
            return

        start_idx = (self._current_page - 1) * self._page_size
        end_idx = min(total_count, start_idx + self._page_size)
        page_items = items[start_idx:end_idx]

        self._lbl_page_summary.setText(
            f"Showing {start_idx + 1}-{end_idx} of {total_count}"
        )
        self._lbl_page_num.setText(f"Page {self._current_page} / {self._total_pages}")
        self._btn_prev_page.setEnabled(self._current_page > 1)
        self._btn_next_page.setEnabled(self._current_page < self._total_pages)

        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if self._group_by.currentData() == "date":
            for item in page_items:
                key = _parse_created_at(str(item["created_at"])).strftime("%Y-%m-%d")
                grouped[key].append(item)
        else:
            for item in page_items:
                grouped[str(item.get("tag", "untagged"))].append(item)

        for section_name, section_items in grouped.items():
            section = QWidget(self._content)
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.setSpacing(10)

            sec_hdr = StrongBodyLabel(
                f"{section_name} ({len(section_items)})", section
            )
            section_layout.addWidget(sec_hdr)

            flow_host = QWidget(section)
            flow = AdaptiveFlowLayout(flow_host)
            flow.setContentsMargins(0, 0, 0, 0)
            flow.setHorizontalSpacing(14)
            flow.setVerticalSpacing(14)
            flow.setWidgetMinimumWidth(235)
            flow.setWidgetMaximumWidth(285)
            for item in section_items:
                flow.addWidget(
                    _ImageCard(
                        item,
                        preview_callback=self._open_preview_dialog,
                        delete_callback=self._confirm_delete_image,
                        parent=flow_host,
                    )
                )
            section_layout.addWidget(flow_host)
            self._content_layout.addWidget(section)

        self._content_layout.addStretch(1)

    def show_image_paths(self, paths: list[str]) -> None:
        """Focus the gallery on specific saved image paths."""
        normalized = [str(Path(path)) for path in paths if str(path).strip()]
        self._focused_paths = set(normalized)
        self._focused_run_id = ""
        self._current_page = 1
        first_label = Path(normalized[0]).name if normalized else ""
        self._search.blockSignals(True)
        self._search.setText(first_label)
        self._search.blockSignals(False)
        self.refresh_gallery()

    def show_run(self, run_id: str) -> None:
        """Focus the gallery on one OCR run."""
        normalized_run_id = run_id.strip()
        self._focused_run_id = normalized_run_id
        self._focused_paths = set()
        self._current_page = 1
        items = [
            item
            for item in self._manifest_items()
            if item["run_id"] == normalized_run_id
        ]
        search_text = _display_timestamp(str(items[0]["created_at"])) if items else ""
        self._search.blockSignals(True)
        self._search.setText(search_text)
        self._search.blockSignals(False)
        self.refresh_gallery()

    def _confirm_delete_image(self, item: dict[str, Any]) -> None:
        """Confirm and delete one OCR image record."""
        box = MessageBox(
            "Delete OCR Image",
            f"Delete this OCR image?\n\n{Path(str(item['path'])).name}",
            self.window(),
        )
        box.yesButton.setText("Delete")
        box.cancelButton.setText("Cancel")
        if not box.exec():
            return
        record_id = str(item.get("id", "")).strip()
        if record_id and not record_id.startswith("orphan:"):
            delete_ocr_image_records({record_id}, delete_files=True)
        else:
            try:
                Path(str(item["path"])).unlink(missing_ok=True)
            except Exception:
                pass
        self._focused_paths.discard(str(item.get("path", "")))
        self.refresh_gallery()

    def _clear_all_images(self) -> None:
        """Confirm and clear all saved image files and manifest records."""
        box = MessageBox(
            "Clear All Images",
            "Delete all saved OCR/capture images and clear their records?",
            self.window(),
        )
        box.yesButton.setText("Delete All")
        box.cancelButton.setText("Cancel")
        if not box.exec():
            return
        clear_all_captured_images(captured_dir())
        self._focused_paths = set()
        self._focused_run_id = ""
        self._current_page = 1
        self._search.clear()
        self.refresh_gallery()

    def _delete_unavailable_records(self) -> None:
        """Confirm and prune manifest records with missing or invalid image files."""
        box = MessageBox(
            "Delete Unavailable Records",
            "Delete all OCR image records whose image is missing or cannot be previewed?",
            self.window(),
        )
        box.yesButton.setText("Delete Records")
        box.cancelButton.setText("Cancel")
        if not box.exec():
            return
        delete_unavailable_ocr_records(delete_files=True)
        self.refresh_gallery()
