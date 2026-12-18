"""Built-in Performance Monitor & Idle Auto-Unload settings page."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QHideEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QShowEvent,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    CompactSpinBox,
    IconWidget,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    ToggleToolButton,
    ToolButton,
    isDarkTheme,
    themeColor,
)

from screen_translate.core.performance import (
    PerformanceSnapshot,
    TelemetryPoint,
    WorkerSnapshot,
    format_duration,
    trim_process_memory,
)
from screen_translate.core.reader.storage import StorageCategoryUsage, format_bytes
from screen_translate.ui.widgets.icons import (
    bind_toggle_qta_icon,
    load_primary_qta_icon,
    load_qta_icon,
)
from screen_translate.ui.widgets.reader_storage import StorageBreakdownBar, _ColorDot
from screen_translate.ui.widgets.setting_cards import (
    SettingsCardGroup,
    WidgetSettingCard,
    make_switch_setting_card,
)

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage

logger = logging.getLogger(__name__)


class _ThinProgressBar(QWidget):
    """Minimal 4px rounded accent progress bar for KPI hero cards."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ratio: float = 0.0
        self.setFixedHeight(5)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_ratio(self, ratio: float) -> None:
        clamped = max(0.0, min(1.0, float(ratio)))
        if abs(clamped - self._ratio) > 0.002:
            self._ratio = clamped
            self.update()

    def paintEvent(self, event: QPaintEvent | None) -> None:
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        track = QColor(255, 255, 255, 24) if isDarkTheme() else QColor(0, 0, 0, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, 2.5, 2.5)
        if self._ratio > 0.0:
            fill_w = max(5.0, r.width() * self._ratio)
            p.setBrush(themeColor())
            p.drawRoundedRect(QRectF(0.0, 0.0, fill_w, r.height()), 2.5, 2.5)
        p.end()


class _MemorySparklineChart(QWidget):
    """Custom antialiased gradient-filled dual-series live memory telemetry chart."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._points: tuple[TelemetryPoint, ...] = ()
        self._hover_idx: int = -1
        self.setFixedHeight(128)
        self.setMinimumWidth(240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def set_history(self, points: tuple[TelemetryPoint, ...]) -> None:
        self._points = points
        if self._hover_idx >= len(points):
            self._hover_idx = -1
        self.update()

    def _chart_rect(self) -> QRectF:
        return QRectF(56.0, 10.0, max(20.0, float(self.width()) - 68.0), max(20.0, float(self.height()) - 24.0))

    def _y_ceiling(self) -> float:
        peak = max((pt.total_rss_bytes for pt in self._points), default=0)
        floor_bytes = 256 * 1024 * 1024  # 256 MB minimum scale
        raw = max(floor_bytes, int(peak * 1.25))
        # Round up to a clean 128 MB step for crisp Y-axis ticks
        step = 128 * 1024 * 1024
        return float(((raw + step - 1) // step) * step)

    def _build_series_points(self, rect: QRectF, ceiling: float, attr: str) -> list[QPointF]:
        n = len(self._points)
        if n == 0:
            return []
        if n == 1:
            val = float(getattr(self._points[0], attr))
            y = rect.bottom() - (val / ceiling) * rect.height()
            return [QPointF(rect.left(), y), QPointF(rect.right(), y)]
        coords: list[QPointF] = []
        span = max(1, n - 1)
        for i, pt in enumerate(self._points):
            x = rect.left() + (i / span) * rect.width()
            val = float(getattr(pt, attr))
            y = rect.bottom() - min(1.0, val / ceiling) * rect.height()
            coords.append(QPointF(x, y))
        return coords

    def paintEvent(self, event: QPaintEvent | None) -> None:
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        rect = self._chart_rect()
        ceiling = self._y_ceiling()

        # Subtle chart backdrop
        bg_col = QColor(255, 255, 255, 8) if dark else QColor(0, 0, 0, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg_col)
        p.drawRoundedRect(rect, 8.0, 8.0)

        # Horizontal dashed gridlines & Y-axis labels
        grid_pen = QPen(QColor(255, 255, 255, 22) if dark else QColor(0, 0, 0, 18), 1.0, Qt.PenStyle.DashLine)
        label_col = QColor("#a1a1aa" if dark else "#71717a")
        axis_font = QFont(self.font())
        axis_font.setPointSizeF(8.0)
        p.setFont(axis_font)
        fm = QFontMetricsF(axis_font)

        for frac in (0.0, 0.5, 1.0):
            y = rect.bottom() - frac * rect.height()
            if 0.0 < frac < 1.0:
                p.setPen(grid_pen)
                p.drawLine(QPointF(rect.left() + 4.0, y), QPointF(rect.right() - 4.0, y))
            lbl = format_bytes(int(ceiling * frac))
            p.setPen(label_col)
            lbl_rect = QRectF(0.0, y - fm.height() * 0.5, rect.left() - 8.0, fm.height())
            p.drawText(lbl_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, lbl)

        if not self._points:
            p.setPen(label_col)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Collecting telemetry…")
            p.end()
            return

        clip = QPainterPath()
        clip.addRoundedRect(rect, 8.0, 8.0)
        p.setClipPath(clip)

        def _draw_area(pts: list[QPointF], stroke_col: QColor, top_alpha: int) -> None:
            if len(pts) < 2:
                return
            line_path = QPainterPath(pts[0])
            for pt in pts[1:]:
                line_path.lineTo(pt)
            fill_path = QPainterPath(line_path)
            fill_path.lineTo(pts[-1].x(), rect.bottom())
            fill_path.lineTo(pts[0].x(), rect.bottom())
            fill_path.closeSubpath()

            grad = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
            c_top = QColor(stroke_col)
            c_top.setAlpha(top_alpha)
            c_bot = QColor(stroke_col)
            c_bot.setAlpha(6)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(1.0, c_bot)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawPath(fill_path)

            p.setPen(QPen(stroke_col, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(line_path)

        accent = themeColor()
        worker_col = QColor("#7C3AED")
        total_pts = self._build_series_points(rect, ceiling, "total_rss_bytes")
        worker_pts = self._build_series_points(rect, ceiling, "workers_rss_bytes")

        _draw_area(total_pts, accent, 85 if dark else 65)
        if any(pt.workers_rss_bytes > 0 for pt in self._points):
            _draw_area(worker_pts, worker_col, 95 if dark else 75)

        # Hover crosshair + glowing point markers
        if 0 <= self._hover_idx < len(self._points) and len(self._points) >= 2:
            hx = total_pts[self._hover_idx].x()
            ch_pen = QPen(QColor(255, 255, 255, 70) if dark else QColor(0, 0, 0, 55), 1.0, Qt.PenStyle.DotLine)
            p.setPen(ch_pen)
            p.drawLine(QPointF(hx, rect.top()), QPointF(hx, rect.bottom()))

            for pts, col in ((total_pts, accent), (worker_pts, worker_col)):
                pt = pts[self._hover_idx]
                p.setPen(QPen(QColor("#ffffff" if dark else "#18181b"), 1.5))
                p.setBrush(col)
                p.drawEllipse(pt, 4.0, 4.0)

        p.end()

    def mouseMoveEvent(self, event: QMouseEvent | None) -> None:
        if event is None or not self._points:
            return
        rect = self._chart_rect()
        pos = event.position()
        if rect.contains(pos):
            n = len(self._points)
            idx = 0 if n == 1 else round(((pos.x() - rect.left()) / max(1.0, rect.width())) * (n - 1))
            idx = max(0, min(n - 1, idx))
            if idx != self._hover_idx:
                self._hover_idx = idx
                self.update()
            pt = self._points[idx]
            tip = (
                f"Total RAM: {format_bytes(pt.total_rss_bytes)}\n"
                f"Main App: {format_bytes(pt.main_rss_bytes)} · Workers: {format_bytes(pt.workers_rss_bytes)}\n"
                f"CPU: {pt.total_cpu_percent:.1f}%"
            )
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            if self._hover_idx != -1:
                self._hover_idx = -1
                self.update()
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent | None) -> None:
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        QToolTip.hideText()
        super().leaveEvent(event)


class _KPICard(CardWidget):
    """Compact Fluent metric card for the top performance summary row."""

    def __init__(self, icon_name: str, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        icon = IconWidget(load_qta_icon(icon_name), self)
        icon.setFixedSize(15, 15)
        top.addWidget(icon)
        lbl = CaptionLabel(title, self)
        lbl.setStyleSheet("background: transparent;")
        top.addWidget(lbl, 1)

        self.pill = QLabel("", self)
        self.pill.setVisible(False)
        top.addWidget(self.pill)
        lay.addLayout(top)

        self.value_lbl = SubtitleLabel("—", self)
        self.value_lbl.setStyleSheet("background: transparent;")
        lay.addWidget(self.value_lbl)

        self.sub_lbl = CaptionLabel("Sampling…", self)
        self.sub_lbl.setStyleSheet("background: transparent;")
        lay.addWidget(self.sub_lbl)

        self.bar = _ThinProgressBar(self)
        self.bar.setVisible(False)
        lay.addStretch(1)
        lay.addWidget(self.bar)
        self.setMinimumHeight(92)

    def set_pill(self, text: str, color_hex: str) -> None:
        if not text:
            self.pill.hide()
            return
        col = QColor(color_hex)
        self.pill.setText(text)
        self.pill.setStyleSheet(
            f"background-color: rgba({col.red()}, {col.green()}, {col.blue()}, 34); "
            f"color: {color_hex}; border-radius: 8px; padding: 1px 7px; font-size: 10px; font-weight: 600;"
        )
        self.pill.show()


class _LoadedWorkersCard(CardWidget):
    """Compact list of the main app process and all resident background workers."""

    unload_worker_requested = pyqtSignal(str)
    trim_memory_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("LoadedWorkersCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 10)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 2)
        hdr.setSpacing(8)
        title = StrongBodyLabel("Active Processes & Loaded Workers", self)
        title.setStyleSheet("background: transparent;")
        hdr.addWidget(title)
        self.summary_lbl = CaptionLabel("", self)
        self.summary_lbl.setStyleSheet("background: transparent;")
        hdr.addWidget(self.summary_lbl, 1)
        root.addLayout(hdr)

        self.rows_host = QWidget(self)
        self.rows_host.setStyleSheet("background: transparent;")
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(0)
        root.addWidget(self.rows_host)

        self.empty_hint = CaptionLabel(
            "No background workers loaded — OCR, Translation, and TTS workers start automatically on demand.",
            self,
        )
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setStyleSheet("background: transparent; padding-top: 4px;")
        self.empty_hint.hide()
        root.addWidget(self.empty_hint)

    def set_snapshot(
        self,
        snap: PerformanceSnapshot,
        *,
        auto_unload_enabled: bool,
        timeout_seconds: float,
        category_enabled_fn: object,
    ) -> None:
        n_workers = snap.active_worker_count
        self.summary_lbl.setText(
            f"{n_workers} background {'worker' if n_workers == 1 else 'workers'} · {format_bytes(snap.total_rss_bytes)} total"
        )
        self.empty_hint.setVisible(n_workers == 0)

        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            if item is not None and (w := item.widget()) is not None:
                w.deleteLater()

        for idx, worker in enumerate(snap.workers):
            if idx > 0:
                sep = QFrame(self.rows_host)
                sep.setFrameShape(QFrame.Shape.HLine)
                sep.setFixedHeight(1)
                sep.setStyleSheet("background-color: rgba(128, 128, 128, 36); border: none;")
                self.rows_layout.addWidget(sep)
            self.rows_layout.addWidget(
                self._build_row(
                    worker,
                    auto_unload_enabled=auto_unload_enabled,
                    timeout_seconds=timeout_seconds,
                    category_enabled_fn=category_enabled_fn,
                )
            )

    def _build_row(
        self,
        worker: WorkerSnapshot,
        *,
        auto_unload_enabled: bool,
        timeout_seconds: float,
        category_enabled_fn: object,
    ) -> QWidget:
        row_w = QWidget(self.rows_host)
        row_w.setStyleSheet("background: transparent;")
        row_w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(row_w)
        row.setContentsMargins(2, 7, 2, 7)
        row.setSpacing(10)

        row.addWidget(_ColorDot(worker.color, row_w), 0, Qt.AlignmentFlag.AlignVCenter)

        info_col = QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(1)
        name_lbl = StrongBodyLabel(worker.name, row_w)
        name_lbl.setTextFormat(Qt.TextFormat.PlainText)

        detail_text = worker.detail
        if worker.can_stop:
            cat_on = bool(category_enabled_fn(worker.category)) if callable(category_enabled_fn) else False
            if worker.busy:
                detail_text = f"PID {worker.pid} · Active (busy)"
            elif auto_unload_enabled and cat_on:
                remaining = max(0.0, timeout_seconds - worker.idle_seconds)
                detail_text = (
                    f"PID {worker.pid} · Idle {format_duration(worker.idle_seconds)} "
                    f"· Auto-unloads in {format_duration(remaining)}"
                )
            else:
                detail_text = f"PID {worker.pid} · Idle {format_duration(worker.idle_seconds)} · Auto-unload off"

        sub_lbl = CaptionLabel(detail_text, row_w)
        sub_lbl.setTextFormat(Qt.TextFormat.PlainText)
        info_col.addWidget(name_lbl)
        info_col.addWidget(sub_lbl)
        row.addLayout(info_col, 1)

        metrics_col = QVBoxLayout()
        metrics_col.setContentsMargins(0, 0, 4, 0)
        metrics_col.setSpacing(0)
        ram_lbl = StrongBodyLabel(format_bytes(worker.rss_bytes), row_w)
        ram_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        cpu_lbl = CaptionLabel(f"{worker.cpu_percent:.1f}% CPU", row_w)
        cpu_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        metrics_col.addWidget(ram_lbl)
        metrics_col.addWidget(cpu_lbl)
        row.addLayout(metrics_col)

        if worker.can_stop:
            btn = PushButton("Unload", row_w)
            btn.setMinimumWidth(88)
            btn.setEnabled(not worker.busy)
            btn.setToolTip(f"Stop {worker.name} to reclaim ~{format_bytes(worker.rss_bytes)} RAM")
            btn.clicked.connect(lambda _c=False, k=worker.key: self.unload_worker_requested.emit(k))
            row.addWidget(btn)
        else:
            btn_trim = PushButton("Trim", row_w)
            btn_trim.setMinimumWidth(88)
            btn_trim.setToolTip("Run garbage collection and trim unused main-process memory pages")
            btn_trim.clicked.connect(self.trim_memory_requested.emit)
            row.addWidget(btn_trim)

        return row_w


class _PerformancePageWidget(QWidget):
    """Container that toggles 2-second live monitoring only while the page is visible."""

    visibility_changed = pyqtSignal(bool)

    def showEvent(self, a0: QShowEvent | None) -> None:
        super().showEvent(a0)
        self.visibility_changed.emit(True)

    def hideEvent(self, a0: QHideEvent | None) -> None:
        super().hideEvent(a0)
        self.visibility_changed.emit(False)


def build_performance_page(dialog: SettingsPage) -> QWidget:
    """Build the Settings → Performance monitor and idle auto-unload page."""
    settings = dialog.controller.settings
    perf = dialog.controller.performance

    page = _PerformancePageWidget()
    page.setObjectName("SettingsPerformancePage")
    page.setStyleSheet("QWidget#SettingsPerformancePage { background: transparent; }")
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 12)
    layout.setSpacing(12)

    # 1. Top KPI Hero Row
    kpi_row = QHBoxLayout()
    kpi_row.setContentsMargins(0, 0, 0, 0)
    kpi_row.setSpacing(10)

    mem_kpi = _KPICard("mdi6.memory", "Memory Footprint", page)
    mem_kpi.bar.show()
    cpu_kpi = _KPICard("mdi6.cpu-64-bit", "CPU Activity", page)
    workers_kpi = _KPICard("mdi6.cube-outline", "Loaded Workers", page)

    kpi_row.addWidget(mem_kpi, 1)
    kpi_row.addWidget(cpu_kpi, 1)
    kpi_row.addWidget(workers_kpi, 1)
    layout.addLayout(kpi_row)

    # 2. Live Telemetry Chart + Process Memory Distribution Card
    chart_card = CardWidget(page)
    chart_card.setObjectName("LiveTelemetryCard")
    cc_lay = QVBoxLayout(chart_card)
    cc_lay.setContentsMargins(16, 12, 16, 12)
    cc_lay.setSpacing(10)

    cc_hdr = QHBoxLayout()
    cc_hdr.setContentsMargins(0, 0, 0, 0)
    cc_hdr.setSpacing(8)
    live_dot = _ColorDot("#16A34A", chart_card)
    cc_hdr.addWidget(live_dot, 0, Qt.AlignmentFlag.AlignVCenter)
    cc_title = StrongBodyLabel("Live Memory Telemetry", chart_card)
    cc_title.setStyleSheet("background: transparent;")
    cc_hdr.addWidget(cc_title)
    cc_sub = CaptionLabel("Total RAM vs Background Workers", chart_card)
    cc_sub.setStyleSheet("background: transparent;")
    cc_hdr.addWidget(cc_sub, 1)

    pause_btn = ToggleToolButton(chart_card)
    bind_toggle_qta_icon(pause_btn, "mdi6.pause", checked_icon_name="mdi6.play")
    pause_btn.setFixedSize(28, 28)
    pause_btn.setToolTip("Pause / Resume live 2s telemetry")
    cc_hdr.addWidget(pause_btn)

    refresh_btn = ToolButton(load_qta_icon("mdi6.refresh"), chart_card)
    refresh_btn.setFixedSize(28, 28)
    refresh_btn.setToolTip("Sample memory & CPU now")
    cc_hdr.addWidget(refresh_btn)

    btn_trim_ram = PushButton(load_qta_icon("mdi6.broom"), "Trim RAM", chart_card)
    btn_trim_ram.setToolTip("Run garbage collection and clear temporary lookup caches")
    cc_hdr.addWidget(btn_trim_ram)

    btn_unload_all = PrimaryPushButton(
        load_primary_qta_icon("mdi6.stop-circle-outline"),
        "Unload All",
        chart_card,
    )
    btn_unload_all.setEnabled(False)
    btn_unload_all.setToolTip("Stop all loaded OCR, Translation, and TTS background workers to free RAM")
    cc_hdr.addWidget(btn_unload_all)
    cc_lay.addLayout(cc_hdr)

    sparkline = _MemorySparklineChart(chart_card)
    cc_lay.addWidget(sparkline)

    dist_bar = StorageBreakdownBar(chart_card)
    cc_lay.addWidget(dist_bar)
    layout.addWidget(chart_card)

    # 3. Active Processes & Workers Card
    workers_card = _LoadedWorkersCard(page)
    layout.addWidget(workers_card)

    # 4. Idle Auto-Unload & Resource Policy
    policy_group = SettingsCardGroup("Auto-Unload & Startup Policy", page)

    # Timeout control with quick preset chips + spinbox
    timeout_host = QWidget(policy_group)
    timeout_host.setStyleSheet("background: transparent;")
    t_row = QHBoxLayout(timeout_host)
    t_row.setContentsMargins(0, 0, 0, 0)
    t_row.setSpacing(6)

    sp_timeout = CompactSpinBox(timeout_host)
    sp_timeout.setRange(1, 240)
    sp_timeout.setSuffix(" min")
    sp_timeout.setFixedWidth(96)
    sp_timeout.setValue(int(settings.get("perf_idle_timeout_minutes", 10) or 10))

    preset_btns: list[PushButton] = []
    for mins in (2, 5, 10, 30):
        pb = PushButton(f"{mins}m", timeout_host)
        pb.setMinimumWidth(52)
        pb.clicked.connect(lambda _c=False, m=mins: sp_timeout.setValue(m))
        t_row.addWidget(pb)
        preset_btns.append(pb)
    t_row.addWidget(sp_timeout)

    timeout_card = WidgetSettingCard(
        load_qta_icon("mdi6.clock-outline"),
        "Idle unload timeout",
        "Minutes of inactivity before an idle background worker is stopped to free RAM.",
        timeout_host,
        policy_group,
    )

    def _on_policy_changed() -> None:
        settings.set("perf_auto_unload_enabled", auto_card.isChecked())
        settings.set("perf_idle_timeout_minutes", int(sp_timeout.value()))
        settings.set("perf_auto_unload_ocr", ocr_unload_card.isChecked())
        settings.set("perf_auto_unload_translation", tr_unload_card.isChecked())
        settings.set("perf_auto_unload_tts", tts_unload_card.isChecked())
        settings.set("perf_preload_on_startup", preload_card.isChecked())
        settings.set("perf_trim_memory_on_idle", trim_card.isChecked())
        _sync_auto_unload_controls()
        if perf.last_snapshot is not None:
            _apply_snapshot(perf.last_snapshot)

    auto_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.timer-sand"),
        title="Auto-unload idle workers",
        content="Automatically stop resident OCR, Translation, and TTS background processes after they stay idle.",
        checked=bool(settings.get("perf_auto_unload_enabled", True)),
        on_changed=lambda _c: _on_policy_changed(),
        parent=policy_group,
    )
    policy_group.addSettingCard(auto_card)
    policy_group.addSettingCard(timeout_card)

    ocr_unload_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.text-recognition"),
        title="Auto-unload OCR workers",
        content="Stop idle PaddleOCR, EasyOCR, RapidOCR, and Unlimited OCR subprocesses.",
        checked=bool(settings.get("perf_auto_unload_ocr", True)),
        on_changed=lambda _c: _on_policy_changed(),
        parent=policy_group,
    )
    policy_group.addSettingCard(ocr_unload_card)

    tr_unload_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.translate"),
        title="Auto-unload Translation workers",
        content="Stop idle Argos Translate workers and the managed Local LibreTranslate server.",
        checked=bool(settings.get("perf_auto_unload_translation", True)),
        on_changed=lambda _c: _on_policy_changed(),
        parent=policy_group,
    )
    policy_group.addSettingCard(tr_unload_card)

    tts_unload_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.volume-high"),
        title="Auto-unload TTS workers",
        content="Stop idle Kokoro-ONNX and Piper-TTS neural speech subprocesses.",
        checked=bool(settings.get("perf_auto_unload_tts", True)),
        on_changed=lambda _c: _on_policy_changed(),
        parent=policy_group,
    )
    policy_group.addSettingCard(tts_unload_card)

    preload_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.rocket-launch-outline"),
        title="Preload active engines on startup",
        content="Warm up active OCR, translation, and dictionary tokenizers at startup for faster first capture (uses more idle RAM).",
        checked=bool(settings.get("perf_preload_on_startup", True)),
        on_changed=lambda _c: _on_policy_changed(),
        parent=policy_group,
    )
    policy_group.addSettingCard(preload_card)

    trim_card = make_switch_setting_card(
        icon=load_qta_icon("mdi6.broom"),
        title="Trim app memory after unloading",
        content="Run garbage collection and clear temporary lookup caches whenever idle workers are unloaded.",
        checked=bool(settings.get("perf_trim_memory_on_idle", False)),
        on_changed=lambda _c: _on_policy_changed(),
        parent=policy_group,
    )
    policy_group.addSettingCard(trim_card)

    layout.addWidget(policy_group)
    layout.addStretch(1)

    # Wiring
    def _sync_auto_unload_controls() -> None:
        enabled = auto_card.isChecked()
        sp_timeout.setEnabled(enabled)
        for pb in preset_btns:
            pb.setEnabled(enabled)
        ocr_unload_card.setEnabled(enabled)
        tr_unload_card.setEnabled(enabled)
        tts_unload_card.setEnabled(enabled)

    def _apply_snapshot(snap_obj: object) -> None:
        if not isinstance(snap_obj, PerformanceSnapshot):
            return
        mem_kpi.value_lbl.setText(format_bytes(snap_obj.total_rss_bytes))
        mem_kpi.sub_lbl.setText(
            f"App {format_bytes(snap_obj.main_rss_bytes)} · Workers {format_bytes(snap_obj.workers_rss_bytes)}"
        )
        if snap_obj.system_total_ram_bytes > 0:
            pct = (snap_obj.total_rss_bytes / snap_obj.system_total_ram_bytes) * 100.0
            mem_kpi.set_pill(f"{pct:.1f}% RAM", themeColor().name())
            mem_kpi.bar.set_ratio(pct / 100.0)
        else:
            mem_kpi.set_pill("", themeColor().name())
            mem_kpi.bar.set_ratio(0.0)

        cpu_kpi.value_lbl.setText(f"{snap_obj.total_cpu_percent:.1f}%")
        cpu_kpi.sub_lbl.setText(
            f"App {snap_obj.main_cpu_percent:.1f}% · Workers {snap_obj.workers_cpu_percent:.1f}%"
        )
        any_busy = any(w.busy for w in snap_obj.workers)
        if any_busy:
            cpu_kpi.set_pill("Busy", "#D97706")
        elif snap_obj.total_cpu_percent >= 5.0:
            cpu_kpi.set_pill("Active", "#2563EB")
        else:
            cpu_kpi.set_pill("Idle", "#16A34A")

        n = snap_obj.active_worker_count
        workers_kpi.value_lbl.setText(f"{n} running" if n else "0 running")
        auto_on = bool(settings.get("perf_auto_unload_enabled", True))
        mins = int(settings.get("perf_idle_timeout_minutes", 10) or 10)
        workers_kpi.sub_lbl.setText(f"Auto-unload: {mins} min idle" if auto_on else "Auto-unload: Off")
        if n > 0:
            workers_kpi.set_pill(format_bytes(snap_obj.workers_rss_bytes), "#7C3AED")
        else:
            workers_kpi.set_pill("Minimal", "#16A34A")

        btn_unload_all.setEnabled(n > 0)
        sparkline.set_history(perf.history)

        cats = tuple(
            StorageCategoryUsage(
                key=w.key,
                label=w.name,
                color=w.color,
                size_bytes=w.rss_bytes,
                item_count=1,
                unit_label="process",
            )
            for w in snap_obj.workers
        )
        dist_bar.set_data(cats, snap_obj.total_rss_bytes)

        workers_card.set_snapshot(
            snap_obj,
            auto_unload_enabled=auto_on,
            timeout_seconds=perf.idle_timeout_seconds(),
            category_enabled_fn=perf._category_auto_unload_enabled,
        )

    sp_timeout.valueChanged.connect(lambda _v: _on_policy_changed())

    def _on_pause_toggled(paused: bool) -> None:
        live_dot.set_color("#64748B" if paused else "#16A34A")
        perf.set_live_monitoring(page.isVisible() and not paused)

    pause_btn.toggled.connect(_on_pause_toggled)
    refresh_btn.clicked.connect(lambda: perf.refresh_now())

    def _on_trim_memory() -> None:
        freed = trim_process_memory()
        perf.refresh_now()
        msg = (
            f"Reclaimed ~{format_bytes(freed)} from the main process."
            if freed > 0
            else "Garbage collection and cache trim completed."
        )
        InfoBar.success(
            "Memory Trimmed",
            msg,
            parent=dialog.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
        )

    def _on_unload_all() -> None:
        count, est_freed = perf.unload_all_workers()
        if count > 0:
            InfoBar.success(
                "Unloading Workers",
                f"Stopping {count} background {'worker' if count == 1 else 'workers'} (~{format_bytes(est_freed)}).",
                parent=dialog.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
            )

    def _on_unload_one(key: str) -> None:
        perf.stop_worker(key, async_stop=True)

    def _on_worker_unloaded(name: str, freed_bytes: int) -> None:
        if not page.isVisible():
            return
        InfoBar.success(
            "Worker Unloaded",
            f"Stopped {name} (~{format_bytes(freed_bytes)} freed).",
            parent=dialog.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
        )

    btn_trim_ram.clicked.connect(_on_trim_memory)
    btn_unload_all.clicked.connect(_on_unload_all)
    workers_card.unload_worker_requested.connect(_on_unload_one)
    workers_card.trim_memory_requested.connect(_on_trim_memory)

    perf.snapshot_updated.connect(_apply_snapshot)
    perf.worker_unloaded.connect(_on_worker_unloaded)

    def _on_vis(visible: bool) -> None:
        try:
            perf.set_live_monitoring(visible and not pause_btn.isChecked())
        except RuntimeError:
            pass

    page.visibility_changed.connect(_on_vis)

    def _disconnect_perf() -> None:
        try:
            perf.set_live_monitoring(False)
        except RuntimeError:
            pass
        for sig, slot in (
            (perf.snapshot_updated, _apply_snapshot),
            (perf.worker_unloaded, _on_worker_unloaded),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    page.destroyed.connect(_disconnect_perf)

    _sync_auto_unload_controls()
    # Expose handles for tests / inspection
    page.mem_kpi = mem_kpi  # type: ignore[attr-defined]
    page.cpu_kpi = cpu_kpi  # type: ignore[attr-defined]
    page.workers_kpi = workers_kpi  # type: ignore[attr-defined]
    page.sparkline = sparkline  # type: ignore[attr-defined]
    page.workers_card = workers_card  # type: ignore[attr-defined]
    page.apply_snapshot = _apply_snapshot  # type: ignore[attr-defined]

    QTimer.singleShot(0, perf.refresh_now)
    return page
