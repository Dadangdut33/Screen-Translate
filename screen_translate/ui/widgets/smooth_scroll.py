"""Refresh-aware vertical wheel scrolling for Fluent pages."""

from __future__ import annotations

from PyQt6.QtCore import QElapsedTimer, QEvent, QObject, Qt, QTimer
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QAbstractScrollArea, QFrame, QWidget
from qfluentwidgets import SmoothScrollArea as FluentScrollArea


def frame_interval_ms(widget: QWidget) -> int:
    screen = widget.screen()
    hz = screen.refreshRate() if screen is not None else 0
    return max(4, round(1000 / (hz if hz > 1 else 60)))


class WheelScroller(QObject):
    """Use elapsed time so a delayed repaint never queues a backlog of frames."""

    def __init__(self, area: QAbstractScrollArea, *, filter_wheel: bool = False) -> None:
        super().__init__(area)
        self.area = area
        self.filter_wheel = filter_wheel
        bar = area.verticalScrollBar()
        assert bar is not None
        self.bar = bar
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._advance)
        self.elapsed = QElapsedTimer()
        self.start = self.target = self.position = 0
        self.bar.valueChanged.connect(self._on_position)
        area.viewport().installEventFilter(self)

    def _on_position(self, value: int) -> None:
        if value != self.position:
            # A keyboard jump, scrollbar drag or page reset takes precedence.
            self.timer.stop()

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if event is None:
            return False
        if event.type() == QEvent.Type.Hide:
            self.timer.stop()
        if self.filter_wheel and isinstance(event, QWheelEvent):
            return self.scroll(event)
        return False

    def scroll(self, event: QWheelEvent, step: int = 120) -> bool:
        pixels = event.pixelDelta()
        delta = pixels.y() if not pixels.isNull() else event.angleDelta().y()
        if not delta:
            return False

        current = self.bar.value()
        base = current
        if pixels.isNull() and self.timer.isActive() and (current - self.target) * delta > 0:
            base = self.target
        distance = delta if not pixels.isNull() or abs(delta) < 120 else round(step * delta / 120)
        target = max(self.bar.minimum(), min(self.bar.maximum(), base - distance))
        if target == current:
            self.timer.stop()
            return False  # Allow a containing page to scroll at the boundary.

        if not pixels.isNull() or abs(delta) < 120:
            # Trackpads and precision wheels already supply intermediate positions.
            self.timer.stop()
            self.bar.setValue(target)
        else:
            self.start = self.position = current
            self.target = target
            self.elapsed.start()
            if not self.timer.isActive():
                self.timer.start(frame_interval_ms(self.area))
        event.accept()
        return True

    def _advance(self) -> None:
        progress = min(1.0, self.elapsed.elapsed() / 180)
        self.position = round(self.target + (self.start - self.target) * (1 - progress) ** 3)
        self.bar.setValue(self.position)
        if self.position == self.target:
            self.timer.stop()


class SmoothScrollArea(FluentScrollArea):
    """Keep Fluent scrollbars and handle vertical wheel input before their animation."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.enableTransparentBackground()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._wheel_scroller = WheelScroller(self, filter_wheel=True)

    def setWidget(self, widget: QWidget | None) -> None:
        super().setWidget(widget)
        if widget is not None:
            widget.setAutoFillBackground(False)
