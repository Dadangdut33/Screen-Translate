"""Monitor layout visualizer and capture mode debug settings page."""

from __future__ import annotations

import logging
from typing import Any

from PyQt6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QImage,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QShowEvent,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TableWidget,
    isDarkTheme,
    themeColor,
)

from screen_translate.ui.screen_capture import (
    MonitorInfo,
    capture_rect_image_diagnostic,
    detect_display_environment,
    get_display_layout,
)
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon

logger = logging.getLogger(__name__)


def _pil_to_qpixmap(pil_image: Any) -> QPixmap:
    """Convert a Pillow RGB image into a QPixmap for preview display."""
    rgb = pil_image.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())


class _MonitorIdentifyOverlay(QWidget):
    """Short-lived translucent badge shown on a physical monitor to identify its index."""

    def __init__(self, monitor: MonitorInfo) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._monitor = monitor
        badge_w, badge_h = 260, 120
        cx = monitor.geometry.x() + (monitor.geometry.width() - badge_w) // 2
        cy = monitor.geometry.y() + (monitor.geometry.height() - badge_h) // 2
        self.setGeometry(cx, cy, badge_w, badge_h)
        QTimer.singleShot(1500, self.close)

    def paintEvent(self, _event: object) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = themeColor()
        painter.setBrush(QColor(22, 24, 28, 225))
        painter.setPen(QPen(accent, 3))
        painter.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 14, 14)

        painter.setPen(QColor("#ffffff"))
        title_font = QFont(self.font())
        title_font.setPointSize(24)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.drawText(
            QRect(0, 14, self.width(), 44),
            Qt.AlignmentFlag.AlignCenter,
            f"Display {self._monitor.index + 1}",
        )

        sub_font = QFont(self.font())
        sub_font.setPointSize(10)
        painter.setFont(sub_font)
        painter.setPen(QColor("#d4d8e0"))
        geo = self._monitor.geometry
        painter.drawText(
            QRect(12, 62, self.width() - 24, 22),
            Qt.AlignmentFlag.AlignCenter,
            self._monitor.name,
        )
        painter.drawText(
            QRect(12, 84, self.width() - 24, 22),
            Qt.AlignmentFlag.AlignCenter,
            f"{geo.width()}x{geo.height()} @ ({geo.x()}, {geo.y()}) · {self._monitor.scale_percent}%",
        )


class MonitorLayoutCanvas(QWidget):
    """Interactive Display-Manager-style diagram of all connected monitors."""

    monitor_selected = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._monitors: list[MonitorInfo] = []
        self._virtual_rect = QRect()
        self._capture_region: QRect | None = None
        self._cursor_pos: QPoint | None = None
        self._selected_index: int = 0
        self._hovered_index: int = -1
        self._drawn_rects: list[tuple[int, QRectF]] = []
        self.setMinimumHeight(230)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def set_layout_data(
        self,
        monitors: list[MonitorInfo],
        virtual_rect: QRect,
        *,
        capture_region: QRect | None = None,
        selected_index: int | None = None,
    ) -> None:
        self._monitors = list(monitors)
        self._virtual_rect = QRect(virtual_rect)
        self._capture_region = QRect(capture_region) if capture_region is not None else None
        if selected_index is not None:
            self._selected_index = selected_index
        if self._monitors:
            self._selected_index = max(0, min(self._selected_index, len(self._monitors) - 1))
        else:
            self._selected_index = -1
        self.update()

    def set_selected_index(self, index: int) -> None:
        if 0 <= index < len(self._monitors) and index != self._selected_index:
            self._selected_index = index
            self.update()

    def set_cursor_pos(self, pos: QPoint | None) -> None:
        if pos != self._cursor_pos:
            self._cursor_pos = QPoint(pos) if pos is not None else None
            self.update()

    def _compute_transform(self) -> tuple[float, float, float]:
        """Return (scale, offset_x, offset_y) mapping virtual desktop coords into widget space."""
        pad_x = 28.0
        pad_top = 34.0
        pad_bottom = 26.0
        avail_w = max(40.0, self.width() - pad_x * 2)
        avail_h = max(40.0, self.height() - pad_top - pad_bottom)
        vw = max(1, self._virtual_rect.width())
        vh = max(1, self._virtual_rect.height())
        scale = min(avail_w / vw, avail_h / vh)
        drawn_w = vw * scale
        drawn_h = vh * scale
        ox = (self.width() - drawn_w) / 2.0 - self._virtual_rect.x() * scale
        oy = pad_top + (avail_h - drawn_h) / 2.0 - self._virtual_rect.y() * scale
        return scale, ox, oy

    def _map_rect(self, rect: QRect, scale: float, ox: float, oy: float) -> QRectF:
        return QRectF(
            rect.x() * scale + ox,
            rect.y() * scale + oy,
            rect.width() * scale,
            rect.height() * scale,
        )

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        pt = event.position()
        hovered = -1
        for idx, r in self._drawn_rects:
            if r.contains(pt):
                hovered = idx
                break
        if hovered != self._hovered_index:
            self._hovered_index = hovered
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if hovered >= 0 else Qt.CursorShape.ArrowCursor
            )
            if 0 <= hovered < len(self._monitors):
                m = self._monitors[hovered]
                g = m.geometry
                self.setToolTip(
                    f"Display {m.index + 1}: {m.name}\n"
                    f"Logical: {g.width()}x{g.height()} at ({g.x()}, {g.y()})\n"
                    f"Physical: {m.physical_width}x{m.physical_height} ({m.scale_percent}% / {m.device_pixel_ratio:.2f}x)\n"
                    f"Available: {m.available_geometry.width()}x{m.available_geometry.height()} "
                    f"at ({m.available_geometry.x()}, {m.available_geometry.y()})"
                )
            else:
                self.setToolTip("")
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        if self._hovered_index != -1:
            self._hovered_index = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            pt = event.position()
            for idx, r in self._drawn_rects:
                if r.contains(pt):
                    self._selected_index = idx
                    self.monitor_selected.emit(idx)
                    self.update()
                    return
        super().mousePressEvent(event)

    def paintEvent(self, _event: object) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        accent = themeColor()

        bg = QColor("#1c1d21") if dark else QColor("#f3f5f8")
        border = QColor("#383a42") if dark else QColor("#d0d5dd")
        grid_color = QColor(255, 255, 255, 14) if dark else QColor(0, 0, 0, 14)
        text_primary = QColor("#f2f4f8") if dark else QColor("#181a1f")
        text_muted = QColor("#9aa0ac") if dark else QColor("#5b616e")

        outer = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(outer, 10, 10)

        # Subtle background grid
        painter.setPen(QPen(grid_color, 1.0))
        step = 24
        for gx in range(step, self.width(), step):
            painter.drawLine(gx, 2, gx, self.height() - 2)
        for gy in range(step, self.height(), step):
            painter.drawLine(2, gy, self.width() - 2, gy)

        self._drawn_rects.clear()
        if not self._monitors or self._virtual_rect.isNull():
            painter.setPen(text_muted)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No displays detected")
            return

        scale, ox, oy = self._compute_transform()

        # Virtual desktop header label
        header_font = QFont(self.font())
        header_font.setPointSize(9)
        painter.setFont(header_font)
        painter.setPen(text_muted)
        vr = self._virtual_rect
        painter.drawText(
            QRectF(14, 8, self.width() - 28, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"Virtual Desktop: origin ({vr.x()}, {vr.y()}) · {vr.width()}x{vr.height()} · {len(self._monitors)} display(s)",
        )

        # Virtual bounding box outline
        v_box = self._map_rect(vr, scale, ox, oy)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(128, 136, 150, 110), 1.0, Qt.PenStyle.DashLine))
        painter.drawRect(v_box)

        # Draw each monitor
        for m in self._monitors:
            r = self._map_rect(m.geometry, scale, ox, oy)
            self._drawn_rects.append((m.index, r))
            is_sel = m.index == self._selected_index
            is_hov = m.index == self._hovered_index

            if is_sel:
                fill = QColor(accent.red(), accent.green(), accent.blue(), 68 if dark else 48)
                pen_color = accent
                pen_w = 2.4
            elif is_hov:
                fill = QColor("#2c303a") if dark else QColor("#e3eaf5")
                pen_color = accent.lighter(120) if dark else accent
                pen_w = 1.6
            else:
                fill = QColor("#252830") if dark else QColor("#ffffff")
                pen_color = QColor("#4d5360") if dark else QColor("#b8c0cc")
                pen_w = 1.2

            painter.setBrush(fill)
            painter.setPen(QPen(pen_color, pen_w))
            painter.drawRoundedRect(r, 6, 6)

            # Inner availableGeometry outline (work area minus taskbar/dock)
            if m.available_geometry != m.geometry and not m.available_geometry.isNull():
                avail_r = self._map_rect(m.available_geometry, scale, ox, oy).adjusted(2, 2, -2, -2)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(140, 190, 255, 110) if dark else QColor(40, 100, 190, 95), 1.0, Qt.PenStyle.DotLine))
                painter.drawRect(avail_r)

            # Monitor number & metadata
            if r.width() >= 56 and r.height() >= 44:
                num_font = QFont(self.font())
                num_font.setPointSize(max(11, min(20, int(r.height() * 0.22))))
                num_font.setBold(True)
                painter.setFont(num_font)
                painter.setPen(text_primary)
                badge = f"{m.index + 1} ★" if m.is_primary else str(m.index + 1)
                top_band = QRectF(r.x() + 4, r.y() + 6, r.width() - 8, r.height() * 0.42)
                painter.drawText(top_band, Qt.AlignmentFlag.AlignCenter, badge)

                meta_font = QFont(self.font())
                meta_font.setPointSize(max(7, min(9, int(r.height() * 0.1))))
                painter.setFont(meta_font)
                painter.setPen(text_muted)
                g = m.geometry
                detail = f"{g.width()}x{g.height()} ({m.scale_percent}%)\n({g.x()}, {g.y()})"
                bottom_band = QRectF(r.x() + 4, r.y() + r.height() * 0.46, r.width() - 8, r.height() * 0.48)
                painter.drawText(bottom_band, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, detail)

        # Saved virtual capture region overlay (if configured)
        if self._capture_region is not None and not self._capture_region.isEmpty():
            cr = self._map_rect(self._capture_region, scale, ox, oy)
            painter.setBrush(QColor(255, 176, 32, 48))
            painter.setPen(QPen(QColor("#ffb020"), 1.8, Qt.PenStyle.DashLine))
            painter.drawRect(cr)

        # Live cursor indicator
        if self._cursor_pos is not None:
            cx = self._cursor_pos.x() * scale + ox
            cy = self._cursor_pos.y() * scale + oy
            painter.setBrush(QColor("#ff4d4f"))
            painter.setPen(QPen(QColor("#ffffff"), 1.2))
            painter.drawEllipse(QPoint(round(cx), round(cy)), 4, 4)


class MonitorDebugWidget(QWidget):
    """Settings page for inspecting live display layout and debugging capture modes."""

    def __init__(self, dialog: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.dialog = dialog
        self.controller = dialog.controller
        self.s = dialog.s
        self._monitors: list[MonitorInfo] = []
        self._virtual_rect = QRect()
        self._selected_index: int = 0
        self._last_diag: dict[str, Any] | None = None
        self._last_preview_pixmap: QPixmap | None = None
        self._identify_overlays: list[_MonitorIdentifyOverlay] = []
        self._connected_screens: list[Any] = []

        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(200)
        self._cursor_timer.timeout.connect(self._update_cursor_readout)

        self._build_ui()
        self._connect_screen_signals()
        self.refresh_layout()

    def _build_ui(self) -> None:
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(14)

        # ── Card 1: Monitor Layout Canvas ──
        layout_card = CardWidget(self)
        lc_vl = QVBoxLayout(layout_card)
        lc_vl.setContentsMargins(16, 14, 16, 14)
        lc_vl.setSpacing(10)

        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(StrongBodyLabel("Monitor Layout", layout_card))
        self._summary_lbl = CaptionLabel("", layout_card)
        self._summary_lbl.setWordWrap(True)
        title_col.addWidget(self._summary_lbl)
        header_row.addLayout(title_col, 1)

        self.btn_refresh = PushButton("Refresh Layout", layout_card)
        self.btn_refresh.setIcon(load_qta_icon("mdi6.refresh"))
        self.btn_refresh.clicked.connect(self.refresh_layout)
        header_row.addWidget(self.btn_refresh)

        self.btn_identify = PushButton("Identify Selected", layout_card)
        self.btn_identify.setIcon(load_qta_icon("mdi6.monitor-eye"))
        self.btn_identify.clicked.connect(self._identify_selected_monitor)
        header_row.addWidget(self.btn_identify)

        self.btn_sync_overlays = PushButton("Sync Overlays", layout_card)
        self.btn_sync_overlays.setIcon(load_qta_icon("mdi6.layers-triple-outline"))
        self.btn_sync_overlays.setToolTip(
            "Rebuild per-monitor snip and virtual region overlays to match the current display layout"
        )
        self.btn_sync_overlays.clicked.connect(self._sync_overlays_now)
        header_row.addWidget(self.btn_sync_overlays)
        lc_vl.addLayout(header_row)

        self.canvas = MonitorLayoutCanvas(layout_card)
        self.canvas.monitor_selected.connect(self._on_canvas_monitor_selected)
        lc_vl.addWidget(self.canvas)

        footer_row = QHBoxLayout()
        footer_row.setSpacing(12)
        self._cursor_lbl = CaptionLabel("Cursor: —", layout_card)
        footer_row.addWidget(self._cursor_lbl, 1)
        legend = CaptionLabel("★ Primary   ┄ Work area   ▬ Saved virtual region   ● Cursor", layout_card)
        footer_row.addWidget(legend)
        lc_vl.addLayout(footer_row)
        vl.addWidget(layout_card)

        # ── Card 2: Connected Displays Table ──
        table_card = CardWidget(self)
        tc_vl = QVBoxLayout(table_card)
        tc_vl.setContentsMargins(16, 14, 16, 14)
        tc_vl.setSpacing(8)
        tc_vl.addWidget(StrongBodyLabel("Connected Displays", table_card))

        self.table = TableWidget(table_card)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(
            ["#", "Name", "Primary", "Logical Geometry", "Physical Pixels", "Scale / DPR", "Available Area", "Refresh"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setMinimumHeight(130)
        self.table.setMaximumHeight(240)
        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(True)
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        tc_vl.addWidget(self.table)
        vl.addWidget(table_card)

        # ── Virtual Overlay setup guidance ──
        virtual_card = CardWidget(self)
        virtual_vl = QVBoxLayout(virtual_card)
        virtual_vl.setContentsMargins(16, 14, 16, 14)
        virtual_vl.setSpacing(8)
        virtual_vl.addWidget(StrongBodyLabel("Virtual Overlay Region", virtual_card))
        self._virtual_overlay_info = BodyLabel("", virtual_card)
        self._virtual_overlay_info.setWordWrap(True)
        virtual_vl.addWidget(self._virtual_overlay_info)
        self.btn_open_capture_settings = PushButton("Open Capture Settings")
        self.btn_open_capture_settings.setIcon(load_qta_icon("mdi6.cog-outline"))
        self.btn_open_capture_settings.clicked.connect(
            lambda: self.dialog.open_page("Capture")
            if hasattr(self.dialog, "open_page")
            else None
        )
        virtual_vl.addWidget(self.btn_open_capture_settings, 0, Qt.AlignmentFlag.AlignLeft)
        vl.addWidget(virtual_card)

        # ── Card 3: Capture Mode Debug Helper ──
        debug_card = CardWidget(self)
        dc_vl = QVBoxLayout(debug_card)
        dc_vl.setContentsMargins(16, 14, 16, 14)
        dc_vl.setSpacing(10)
        dc_vl.addWidget(StrongBodyLabel("Capture Mode Debug Helper", debug_card))

        self._env_lbl = BodyLabel("", debug_card)
        self._env_lbl.setWordWrap(True)
        self._env_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dc_vl.addWidget(self._env_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_test_monitor = PrimaryPushButton("Test Selected Monitor", debug_card)
        self.btn_test_monitor.setIcon(load_primary_qta_icon("mdi6.monitor-screenshot"))
        self.btn_test_monitor.clicked.connect(self._test_selected_monitor)
        btn_row.addWidget(self.btn_test_monitor)

        self.btn_test_all = PushButton("Test All Monitors", debug_card)
        self.btn_test_all.setIcon(load_qta_icon("mdi6.monitor-multiple"))
        self.btn_test_all.clicked.connect(self._test_virtual_desktop)
        btn_row.addWidget(self.btn_test_all)

        self.btn_test_region = PushButton("Test Saved Region", debug_card)
        self.btn_test_region.setIcon(load_qta_icon("mdi6.selection-drag"))
        self.btn_test_region.clicked.connect(self._test_saved_region)
        btn_row.addWidget(self.btn_test_region)

        self.btn_copy_diag = PushButton("Copy Diagnostics", debug_card)
        self.btn_copy_diag.setIcon(load_qta_icon("mdi6.content-copy"))
        self.btn_copy_diag.clicked.connect(self._copy_diagnostics)
        btn_row.addWidget(self.btn_copy_diag)
        btn_row.addStretch(1)
        dc_vl.addLayout(btn_row)

        self._diag_result_lbl = CaptionLabel(
            "Run a capture test above to verify coordinates, DPI scaling, and active capture backend.",
            debug_card,
        )
        self._diag_result_lbl.setWordWrap(True)
        dc_vl.addWidget(self._diag_result_lbl)

        self._preview_lbl = QLabel("No capture preview yet", debug_card)
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_lbl.setMinimumHeight(180)
        self._preview_lbl.setMaximumHeight(280)
        self._preview_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._preview_lbl.setStyleSheet(
            "QLabel { border: 1px dashed rgba(140, 148, 162, 110); border-radius: 8px; padding: 6px; }"
        )
        dc_vl.addWidget(self._preview_lbl)
        vl.addWidget(debug_card)
        vl.addStretch(1)

    def _connect_screen_signals(self) -> None:
        app = QGuiApplication.instance()
        if app is not None:
            app.screenAdded.connect(self._on_screens_changed)
            app.screenRemoved.connect(self._on_screens_changed)
            app.primaryScreenChanged.connect(self._on_screens_changed)
        self._bind_per_screen_signals()

    def _bind_per_screen_signals(self) -> None:
        for old_scr in self._connected_screens:
            for sig_name in ("geometryChanged", "availableGeometryChanged", "logicalDotsPerInchChanged"):
                try:
                    getattr(old_scr, sig_name).disconnect(self._on_screens_changed)
                except Exception:
                    pass
        self._connected_screens = list(QGuiApplication.screens())
        for scr in self._connected_screens:
            for sig_name in ("geometryChanged", "availableGeometryChanged", "logicalDotsPerInchChanged"):
                try:
                    getattr(scr, sig_name).connect(self._on_screens_changed)
                except Exception:
                    pass

    def _on_screens_changed(self, *_args: object) -> None:
        self._bind_per_screen_signals()
        self.refresh_layout()

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.refresh_layout()
        self._cursor_timer.start()

    def hideEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._cursor_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._cursor_timer.stop()
        super().closeEvent(event)

    def refresh_layout(self) -> None:
        """Re-query live Qt screens, capture settings, and overlay state."""
        self._monitors, self._virtual_rect = get_display_layout()
        if self._monitors:
            self._selected_index = max(0, min(self._selected_index, len(self._monitors) - 1))
        else:
            self._selected_index = -1

        region = self.controller.get_capture_region()
        self.canvas.set_layout_data(
            self._monitors,
            self._virtual_rect,
            capture_region=region,
            selected_index=self._selected_index,
        )

        env = detect_display_environment()
        vr = self._virtual_rect
        self._summary_lbl.setText(
            f"{len(self._monitors)} display(s) · Virtual bounds ({vr.x()}, {vr.y()}) {vr.width()}x{vr.height()} · "
            f"Session: {env['session_type']} ({env['qt_platform'] or 'qt'})"
        )

        self.table.blockSignals(True)
        self.table.setRowCount(len(self._monitors))
        for row, m in enumerate(self._monitors):
            g = m.geometry
            av = m.available_geometry
            cells = [
                str(m.index + 1),
                m.name,
                "Yes" if m.is_primary else "No",
                f"({g.x()}, {g.y()})  {g.width()}x{g.height()}",
                f"{m.physical_width}x{m.physical_height}",
                f"{m.scale_percent}% ({m.device_pixel_ratio:.2f}x)",
                f"({av.x()}, {av.y()})  {av.width()}x{av.height()}",
                f"{m.refresh_rate:.0f} Hz" if m.refresh_rate > 0 else "—",
            ]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if col in {0, 2, 5, 7}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, item)
        self.table.resizeColumnsToContents()
        if 0 <= self._selected_index < self.table.rowCount():
            self.table.selectRow(self._selected_index)
        self.table.blockSignals(False)

        capture_mode = str(self.s.get("capture_mode", "Floating Window"))
        if capture_mode == "Virtual Overlay":
            self._virtual_overlay_info.setText(
                "A Virtual Overlay is a persistent capture region defined in virtual-desktop coordinates. "
                "It can span monitors and is shown as the orange dashed rectangle in the layout above. "
                "To set or change it, open the Capture Window and choose Region (or right-click and choose "
                "Set Capture Region), then drag the desired area. This region is available only when "
                "Capture mode for capture window is set to Virtual Overlay."
            )
        else:
            self._virtual_overlay_info.setText(
                "A Virtual Overlay is a persistent capture region defined in virtual-desktop coordinates, "
                "shown as an orange dashed rectangle in the layout above. It can span multiple monitors. "
                "To set or change it, first set Capture mode for capture window to Virtual Overlay in "
                "Capture Settings, then open the Capture Window and choose Region (or right-click and "
                "choose Set Capture Region) and drag the desired area."
            )
        capture_backend = str(self.s.get("capture_backend", "Auto"))
        snip_count = len(getattr(self.controller, "snip_overlays", []))
        reg_count = len(getattr(self.controller, "capture_region_overlays", []))
        sync_ok = snip_count == len(self._monitors) and reg_count == len(self._monitors)
        region_str = (
            f"({region.x()}, {region.y()}) {region.width()}x{region.height()}"
            if region is not None
            else "Not set"
        )
        tools_avail = ", ".join(name for name, ok in env["external_tools"].items() if ok) or "none"
        self._env_lbl.setText(
            f"Capture mode: {capture_mode}   ·   Backend setting: {capture_backend}   ·   "
            f"Native snip backend: {env['preferred_native_snip_backend'] or 'Qt overlays'}\n"
            f"Overlay sync: {'In sync' if sync_ok else 'Out of sync'} "
            f"(Snip overlays: {snip_count}/{len(self._monitors)}, Region overlays: {reg_count}/{len(self._monitors)})   ·   "
            f"Saved virtual region: {region_str}\n"
            f"OS / Desktop: {env['platform']} / {env['desktop']}   ·   External tools found: {tools_avail}"
        )
        self._update_cursor_readout()

    def _update_cursor_readout(self) -> None:
        pos = QCursor.pos()
        self.canvas.set_cursor_pos(pos)
        active_name = "Outside known displays"
        for m in self._monitors:
            if m.geometry.contains(pos):
                local_x = pos.x() - m.geometry.x()
                local_y = pos.y() - m.geometry.y()
                active_name = f"Display {m.index + 1} ({m.name}) · local ({local_x}, {local_y})"
                break
        self._cursor_lbl.setText(f"Cursor global: ({pos.x()}, {pos.y()}) — {active_name}")

    def _on_canvas_monitor_selected(self, index: int) -> None:
        self._selected_index = index
        self.table.blockSignals(True)
        if 0 <= index < self.table.rowCount():
            self.table.selectRow(index)
        self.table.blockSignals(False)

    def _on_table_selection_changed(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._monitors):
            self._selected_index = row
            self.canvas.set_selected_index(row)

    def _identify_selected_monitor(self) -> None:
        if not (0 <= self._selected_index < len(self._monitors)):
            return
        mon = self._monitors[self._selected_index]
        overlay = _MonitorIdentifyOverlay(mon)
        self._identify_overlays.append(overlay)
        overlay.destroyed.connect(
            lambda _obj=None, w=overlay: self._identify_overlays.remove(w)
            if w in self._identify_overlays
            else None
        )
        overlay.show()
        overlay.raise_()

    def _sync_overlays_now(self) -> None:
        self.controller.sync_screen_overlays()
        self.refresh_layout()
        InfoBar.success(
            "Overlays synced",
            f"Capture overlays updated for {len(self._monitors)} connected display(s).",
            parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=2200,
        )

    def _run_capture_test(self, rect: QRect, label: str) -> None:
        backend = str(self.s.get("capture_backend", "Auto"))
        img, info = capture_rect_image_diagnostic(rect, backend=backend)
        self._last_diag = {"label": label, **info}

        if img is not None:
            pm = _pil_to_qpixmap(img)
            self._last_preview_pixmap = pm
            target_w = max(240, self._preview_lbl.width() - 16)
            target_h = max(140, self._preview_lbl.height() - 16)
            scaled = pm.scaled(
                target_w,
                target_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._preview_lbl.setPixmap(scaled)
            self._diag_result_lbl.setText(
                f"✓ {label}: {info['method']} in {info['elapsed_ms']} ms · "
                f"Logical rect {info['rect']} → Captured {info['captured_size'][0]}x{info['captured_size'][1]} px · "
                f"Screens: {', '.join(info['intersecting_screens']) or 'none'}"
            )
        else:
            self._last_preview_pixmap = None
            self._preview_lbl.setPixmap(QPixmap())
            self._preview_lbl.setText(f"Capture failed: {info['error']}")
            self._diag_result_lbl.setText(
                f"✗ {label} failed ({info['elapsed_ms']} ms): {info['error']}"
            )

    def _test_selected_monitor(self) -> None:
        if not (0 <= self._selected_index < len(self._monitors)):
            return
        mon = self._monitors[self._selected_index]
        self._run_capture_test(mon.geometry, f"Display {mon.index + 1} ({mon.name})")

    def _test_virtual_desktop(self) -> None:
        if self._virtual_rect.isNull():
            return
        self._run_capture_test(self._virtual_rect, "All Monitors (Virtual Desktop)")

    def _test_saved_region(self) -> None:
        region = self.controller.get_capture_region()
        if region is None:
            InfoBar.warning(
                "No Virtual Capture Region",
                "No saved virtual capture region exists yet. Use Capture Window in Virtual Overlay mode to define one.",
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
            )
            return
        self._run_capture_test(region, "Saved Virtual Region")

    def build_diagnostic_report(self) -> str:
        """Build a plain-text diagnostic report for troubleshooting multi-monitor capture."""
        env = detect_display_environment()
        vr = self._virtual_rect
        lines = [
            "=== Screen Translate Monitor & Capture Diagnostics ===",
            f"Platform: {env['platform']} | Qt: {env['qt_platform']} | Session: {env['session_type']} | Desktop: {env['desktop']}",
            f"Capture mode: {self.s.get('capture_mode', 'Floating Window')} | Backend: {self.s.get('capture_backend', 'Auto')}",
            f"Virtual desktop: origin=({vr.x()}, {vr.y()}) size={vr.width()}x{vr.height()} displays={len(self._monitors)}",
            f"Overlays: snip={len(getattr(self.controller, 'snip_overlays', []))} region={len(getattr(self.controller, 'capture_region_overlays', []))}",
        ]
        for m in self._monitors:
            g = m.geometry
            av = m.available_geometry
            lines.append(
                f"  Display {m.index + 1}: {m.name} primary={m.is_primary} "
                f"logical=({g.x()},{g.y()},{g.width()}x{g.height()}) "
                f"physical={m.physical_width}x{m.physical_height} dpr={m.device_pixel_ratio:.2f} "
                f"avail=({av.x()},{av.y()},{av.width()}x{av.height()}) refresh={m.refresh_rate:.0f}Hz"
            )
        if self._last_diag is not None:
            lines.append(f"Last capture test: {self._last_diag}")
        return "\n".join(lines)

    def _copy_diagnostics(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.build_diagnostic_report())
            InfoBar.success(
                "Diagnostics copied",
                "Monitor layout and capture diagnostic report copied to clipboard.",
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
            )


def build_monitor_debug_page(dialog: Any) -> QWidget:
    """Build the Monitor & Capture Debug settings page."""
    return MonitorDebugWidget(dialog)
