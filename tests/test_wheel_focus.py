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


def test_fluent_table_list_and_plain_qt_scrolling_are_refresh_aware(app, monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QListWidgetItem, QPlainTextEdit, QScrollArea, QTableWidget, QTableWidgetItem
    from qfluentwidgets import ListWidget, ScrollArea, TableWidget

    from screen_translate.ui.widgets.smooth_scroll import attach_wheel_scroller, install_refresh_aware_scrolling

    install_refresh_aware_scrolling()
    install_refresh_aware_scrolling()  # idempotent

    def wheel(widget, dy=-120, dx=0):
        event = QWheelEvent(
            QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(dx, dy),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        app.sendEvent(widget.viewport(), event)

    tbl = TableWidget()
    tbl.setColumnCount(4)
    tbl.setRowCount(60)
    for r in range(60):
        for c in range(4):
            tbl.setItem(r, c, QTableWidgetItem(f"R{r}C{c}" * 4))
    lst = ListWidget()
    for i in range(40):
        lst.addItem(QListWidgetItem(f"Sidebar {i}"))
    fluent_sa = ScrollArea()
    sa_inner = QWidget()
    sa_inner.setFixedSize(800, 900)
    fluent_sa.setWidget(sa_inner)

    plain_tbl = QTableWidget(40, 2)
    attach_wheel_scroller(plain_tbl, enable_horizontal=True)
    plain_log = QPlainTextEdit()
    plain_log.setPlainText("\n".join(f"line {i}" for i in range(80)))
    attach_wheel_scroller(plain_log)
    plain_sa = QScrollArea()
    plain_sa_inner = QWidget()
    plain_sa_inner.setFixedSize(300, 900)
    plain_sa.setWidget(plain_sa_inner)
    attach_wheel_scroller(plain_sa)

    widgets = (tbl, lst, fluent_sa, plain_tbl, plain_log, plain_sa)
    try:
        for w in widgets:
            w.resize(260, 140)
            w.show()
            monkeypatch.setattr(w, "screen", lambda: SimpleNamespace(refreshRate=lambda: 250.0))
        app.processEvents()

        # Fluent widgets use refresh-aware WheelScroller through SmoothScrollDelegate.
        for w in (tbl, lst, fluent_sa):
            delegate = getattr(w, "scrollDelegate", None) or getattr(w, "scrollDelagate", None)
            assert delegate is not None
            wheel(w, dy=-120)
            timer = delegate._st_v_scroller.timer
            assert timer.isActive() and timer.interval() == 4
            QTest.qWait(230)
            assert w.verticalScrollBar().value() > 0

        # Horizontal scrolling on Fluent table also uses 4 ms interval.
        tbl.horizontalScrollBar().setValue(0)
        if tbl.horizontalScrollBar().maximum() > 0:
            wheel(tbl, dy=0, dx=-120)
            h_timer = tbl.scrollDelagate._st_h_scroller.timer
            assert h_timer.isActive() and h_timer.interval() == 4
            QTest.qWait(230)
            assert tbl.horizontalScrollBar().value() > 0

        # Plain QTableWidget switches to ScrollPerPixel and plain QPlainTextEdit scrolls by lines.
        assert plain_tbl.verticalScrollMode() == QTableWidget.ScrollMode.ScrollPerPixel
        for w in (plain_tbl, plain_log, plain_sa):
            wheel(w, dy=-120)
            timer = w._st_v_scroller.timer
            assert timer.isActive() and timer.interval() == 4
            QTest.qWait(230)
            assert w.verticalScrollBar().value() > 0
        assert plain_log.verticalScrollBar().value() <= max(1, app.wheelScrollLines())
    finally:
        for w in widgets:
            w.close()
            w.deleteLater()
        app.processEvents()


def test_preview_scroll_area_keeps_wheel_for_zoom(app):
    from screen_translate.ui.pages.ocr_images_page import _PreviewScrollArea
    from screen_translate.ui.widgets.smooth_scroll import install_refresh_aware_scrolling

    install_refresh_aware_scrolling()
    zoomed = []

    class _FakeDialog:
        def zoom_in(self, **_kwargs):
            zoomed.append(1)

        def zoom_out(self, **_kwargs):
            zoomed.append(-1)

    area = _PreviewScrollArea(_FakeDialog())
    content = QWidget()
    content.setFixedSize(600, 800)
    area.setWidget(content)
    try:
        area.resize(240, 160)
        area.show()
        app.processEvents()
        event = QWheelEvent(
            QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(0, -120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        app.sendEvent(area.viewport(), event)
        assert zoomed == [-1]
        assert area.verticalScrollBar().value() == 0
    finally:
        area.close()
        area.deleteLater()
        app.processEvents()
