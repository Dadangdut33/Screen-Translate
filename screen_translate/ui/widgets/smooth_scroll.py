"""Refresh-aware vertical and horizontal wheel scrolling for Fluent and Qt widgets."""

from __future__ import annotations

from PyQt6.QtCore import QElapsedTimer, QEvent, QObject, Qt, QTimer
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QFrame,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)
from qfluentwidgets import SmoothScrollArea as FluentScrollArea

_SCROLL_DELEGATE_PATCHED = False


def frame_interval_ms(widget: QWidget) -> int:
    """Return the frame interval in milliseconds for *widget*'s active display."""
    win = widget.window()
    screen = win.screen() if win is not None else widget.screen()
    if screen is None:
        screen = widget.screen()
    hz = screen.refreshRate() if screen is not None else 0
    return max(4, round(1000 / (hz if hz > 1 else 60)))


def default_scroll_step(
    area: QAbstractScrollArea,
    orient: Qt.Orientation = Qt.Orientation.Vertical,
) -> int:
    """Pick a wheel notch step matched to the scroll bar unit (lines vs pixels)."""
    if orient == Qt.Orientation.Vertical and isinstance(area, QPlainTextEdit):
        return max(1, QApplication.wheelScrollLines())
    if orient == Qt.Orientation.Vertical and isinstance(area, QTextEdit):
        bar = area.verticalScrollBar()
        if bar is not None:
            return max(48, bar.singleStep() * QApplication.wheelScrollLines())
    return 120


class WheelScroller(QObject):
    """Use elapsed time so a delayed repaint never queues a backlog of frames."""

    def __init__(
        self,
        area: QAbstractScrollArea,
        *,
        filter_wheel: bool = False,
        orient: Qt.Orientation = Qt.Orientation.Vertical,
        step: int | None = None,
    ) -> None:
        super().__init__(area)
        self.area = area
        self.filter_wheel = filter_wheel
        self.orient = orient
        self._step = step
        bar = (
            area.verticalScrollBar()
            if orient == Qt.Orientation.Vertical
            else area.horizontalScrollBar()
        )
        assert bar is not None
        self.bar = bar
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._advance)
        self.elapsed = QElapsedTimer()
        self.start = self.target = self.position = 0
        self.bar.valueChanged.connect(self._on_position)
        vp = area.viewport()
        if vp is not None:
            vp.installEventFilter(self)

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
            if getattr(self.area, "_st_disable_wheel_scroll", False):
                return False
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                return False
            return self.scroll(event, self._step)
        return False

    def scroll(self, event: QWheelEvent, step: int | None = None) -> bool:
        if getattr(self.area, "_st_disable_wheel_scroll", False):
            return False
        pixels = event.pixelDelta()
        if self.orient == Qt.Orientation.Vertical:
            delta = pixels.y() if not pixels.isNull() else event.angleDelta().y()
        else:
            delta = pixels.x() if not pixels.isNull() else event.angleDelta().x()
        if not delta:
            return False

        resolved_step = default_scroll_step(self.area, self.orient) if step is None else step
        current = self.bar.value()
        base = current
        if pixels.isNull() and self.timer.isActive() and (current - self.target) * delta > 0:
            base = self.target
        distance = delta if not pixels.isNull() or abs(delta) < 120 else round(resolved_step * delta / 120)
        target = max(self.bar.minimum(), min(self.bar.maximum(), base - distance))
        if target == current:
            self.timer.stop()
            return False  # Allow a containing page to scroll at the boundary.

        if not pixels.isNull() or abs(delta) < 120:
            # Trackpads and precision wheels already supply intermediate positions.
            self.timer.stop()
            self.position = target
            self.bar.setValue(target)
        else:
            self.start = self.position = current
            self.target = target
            self.elapsed.start()
            interval = frame_interval_ms(self.area)
            if not self.timer.isActive() or self.timer.interval() != interval:
                self.timer.start(interval)
        event.accept()
        return True

    def _advance(self) -> None:
        progress = min(1.0, self.elapsed.elapsed() / 180)
        self.position = round(self.target + (self.start - self.target) * (1 - progress) ** 3)
        self.bar.setValue(self.position)
        if self.position == self.target:
            self.timer.stop()


def attach_wheel_scroller(
    area: QAbstractScrollArea,
    *,
    step: int | None = None,
    enable_horizontal: bool = False,
) -> WheelScroller:
    """Attach refresh-aware scrolling to a plain Qt scroll area, view, or editor."""
    if isinstance(area, QAbstractItemView):
        area.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        if enable_horizontal:
            area.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    for attr in ("scrollDelegate", "scrollDelagate", "delegate"):
        delegate = getattr(area, attr, None)
        delegated = getattr(delegate, "_st_v_scroller", None)
        if isinstance(delegated, WheelScroller):
            return delegated
    existing = getattr(area, "_st_v_scroller", None)
    if isinstance(existing, WheelScroller):
        return existing
    scroller = WheelScroller(area, filter_wheel=True, orient=Qt.Orientation.Vertical, step=step)
    area._st_v_scroller = scroller  # type: ignore[attr-defined]
    if enable_horizontal:
        h_scroller = WheelScroller(area, filter_wheel=True, orient=Qt.Orientation.Horizontal, step=step)
        area._st_h_scroller = h_scroller  # type: ignore[attr-defined]
    return scroller


def install_refresh_aware_scrolling() -> None:
    """Route qfluentwidgets SmoothScrollDelegate wheel events through refresh-aware WheelScroller."""
    global _SCROLL_DELEGATE_PATCHED
    if _SCROLL_DELEGATE_PATCHED:
        return
    from qfluentwidgets.components.widgets.scroll_bar import SmoothScrollDelegate

    orig_init = SmoothScrollDelegate.__init__
    orig_event_filter = SmoothScrollDelegate.eventFilter

    def _wrapped_init(self: object, parent: QAbstractScrollArea, useAni: bool = False) -> None:
        orig_init(self, parent, useAni)
        if isinstance(parent, QAbstractScrollArea):
            self._st_v_scroller = WheelScroller(  # type: ignore[attr-defined]
                parent, filter_wheel=False, orient=Qt.Orientation.Vertical
            )
            self._st_h_scroller = WheelScroller(  # type: ignore[attr-defined]
                parent, filter_wheel=False, orient=Qt.Orientation.Horizontal
            )

    def _wrapped_event_filter(self: object, obj: object, e: QEvent | None) -> bool:
        if e is not None and e.type() == QEvent.Type.Wheel and isinstance(e, QWheelEvent):
            parent = self.parent()  # type: ignore[attr-defined]
            if isinstance(parent, QAbstractScrollArea) and getattr(parent, "_st_disable_wheel_scroll", False):
                return False
            if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
                return False
            v_scroller = getattr(self, "_st_v_scroller", None)
            if isinstance(v_scroller, WheelScroller) and v_scroller.scroll(e):
                return True
            h_scroller = getattr(self, "_st_h_scroller", None)
            if isinstance(h_scroller, WheelScroller) and h_scroller.scroll(e):
                return True
            return False
        return bool(orig_event_filter(self, obj, e))

    SmoothScrollDelegate.__init__ = _wrapped_init  # type: ignore[method-assign]
    SmoothScrollDelegate.eventFilter = _wrapped_event_filter  # type: ignore[method-assign]
    _SCROLL_DELEGATE_PATCHED = True


class SmoothScrollArea(FluentScrollArea):
    """Keep Fluent scrollbars and handle vertical wheel input before their animation."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.enableTransparentBackground()
        self.setFrameShape(QFrame.Shape.NoFrame)
        delegated = getattr(getattr(self, "delegate", None), "_st_v_scroller", None)
        self._wheel_scroller = (
            delegated if isinstance(delegated, WheelScroller) else WheelScroller(self, filter_wheel=True)
        )

    def setWidget(self, widget: QWidget | None) -> None:
        super().setWidget(widget)
        if widget is not None:
            widget.setAutoFillBackground(False)
