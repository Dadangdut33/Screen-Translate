"""Scrolling over a Fluent numeric input leaves its value alone until focused."""

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import DoubleSpinBox, LineEdit, SmoothScrollArea, SpinBox

from screen_translate.ui.wheel_focus import WheelFocusFilter
from screen_translate.ui.widgets.smooth_scroll import SmoothScrollArea as PageScrollArea


@pytest.mark.parametrize("area_type", [QScrollArea, SmoothScrollArea, PageScrollArea])
def test_wheel_scrolls_page_over_unfocused_spin_boxes(app, area_type):
    area = area_type()
    area.resize(250, 140)
    content = QWidget()
    content.setFixedHeight(600)
    layout = QVBoxLayout(content)
    other_input = LineEdit()
    layout.addWidget(other_input)
    controls = (SpinBox(), DoubleSpinBox())
    for control in controls:
        control.setRange(0, 100)
        control.setValue(50)
        layout.addWidget(control)
    layout.addStretch()
    area.setWidget(content)
    guard = WheelFocusFilter()
    app.installEventFilter(guard)

    def wheel_down(widget: QWidget) -> None:
        local_pos = widget.rect().center()
        event = QWheelEvent(
            QPointF(local_pos), QPointF(widget.mapToGlobal(local_pos)), QPoint(), QPoint(0, -120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        app.sendEvent(widget, event)

    try:
        area.show()
        area.activateWindow()
        app.processEvents()
        scroll_bar = area.verticalScrollBar()
        for control in controls:
            scroll_bar.setValue(0)
            other_input.setFocus()
            wheel_down(control)
            if isinstance(area, SmoothScrollArea):
                QTest.qWait(350)
            assert control.value() == 50
            assert scroll_bar.value() > 0
            assert other_input.hasFocus()

            scroll_bar.setValue(0)
            control.setFocus()
            wheel_down(control)
            assert control.value() < 50
            assert scroll_bar.value() == 0
    finally:
        app.removeEventFilter(guard)
        area.close()


@pytest.mark.parametrize("hz,interval", [(0, 17), (144, 7), (250, 4)])
def test_page_wheel_scroll_timing_and_interrupts(app, monkeypatch, hz, interval):
    from types import SimpleNamespace

    area = PageScrollArea()
    area.resize(300, 160)
    content = QWidget()
    content.resize(280, 1200)
    area.setWidget(content)
    area.show()
    app.processEvents()
    monkeypatch.setattr(area, "screen", lambda: SimpleNamespace(refreshRate=lambda: hz))
    bar = area.verticalScrollBar()

    def wheel(angle, pixels=0):
        event = QWheelEvent(
            QPointF(20, 20), QPointF(20, 20), QPoint(0, pixels), QPoint(0, angle),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        app.sendEvent(area.viewport(), event)

    try:
        wheel(-120)
        wheel(-120)
        timer = area._wheel_scroller.timer
        assert timer.isActive() and timer.interval() == interval
        QTest.qWait(250)
        assert not timer.isActive() and bar.value() == 240
        wheel(120)
        wheel(-120, -11)
        assert not timer.isActive() and bar.value() == 251
        wheel(120)
        bar.setValue(9)
        assert not timer.isActive()
        wheel(120)
        area.hide()
        assert not timer.isActive()
    finally:
        area.close()
        area.deleteLater()


@pytest.mark.parametrize("dark", [True, False])
def test_reader_wheel_scroll_and_zoom(app, dark):
    from PyQt6.QtGui import QImage
    from qfluentwidgets import Theme, qconfig, setTheme

    from screen_translate.ui.windows.reader_window import _ReaderTextPane, _VirtualPdfView

    previous = qconfig.theme
    setTheme(Theme.DARK if dark else Theme.LIGHT, save=False, lazy=False)
    text = _ReaderTextPane()
    pdf = _VirtualPdfView()
    try:
        text.setPlainText("Example content\n" * 100)
        image = QImage(320, 450, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)
        pdf.set_document([(320, 450)] * 3, lambda *_args: (image, None, []))
        for pane in (text, pdf):
            pane.resize(450, 240)
            pane.show()
            app.processEvents()
            bar = pane.verticalScrollBar()
            bar.setValue(0)
            zoom = []
            pane.zoom_requested.connect(zoom.append)
            for modifier in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier):
                event = QWheelEvent(
                    QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(0, -120),
                    Qt.MouseButton.NoButton, modifier, Qt.ScrollPhase.NoScrollPhase, False,
                )
                app.sendEvent(pane.viewport(), event)
                QTest.qWait(230)
                assert bar.value() > 0
            assert zoom == [-1]
    finally:
        pdf.dispose()
        for pane in (text, pdf):
            pane.close()
            pane.deleteLater()
        app.processEvents()
        setTheme(previous, save=False, lazy=False)
