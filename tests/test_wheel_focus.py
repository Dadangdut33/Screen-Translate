"""Scrolling over a Fluent numeric input leaves its value alone until focused."""

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import DoubleSpinBox, LineEdit, SmoothScrollArea, SpinBox

from screen_translate.ui.wheel_focus import WheelFocusFilter


@pytest.mark.parametrize("area_type", [QScrollArea, SmoothScrollArea])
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
