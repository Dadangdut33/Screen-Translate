"""Keep wheel gestures on the page when the pointer crosses an unfocused input."""

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox, QScrollBar


class WheelFocusFilter(QObject):
    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if event is None or not isinstance(watched, (QAbstractSpinBox, QComboBox, QAbstractSlider)):
            return False
        if isinstance(watched, QScrollBar):
            return False
        if event.type() == QEvent.Type.Polish and watched.focusPolicy() == Qt.FocusPolicy.WheelFocus:
            watched.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if isinstance(event, QWheelEvent):
            focus = QApplication.focusWidget()
            if not watched.hasFocus() and (focus is None or not watched.isAncestorOf(focus)):
                parent = watched.parentWidget()
                while parent is not None and not isinstance(parent, QAbstractScrollArea):
                    parent = parent.parentWidget()
                if isinstance(parent, QAbstractScrollArea):
                    viewport = parent.viewport()
                    forwarded = QWheelEvent(
                        viewport.mapFromGlobal(event.globalPosition()), event.globalPosition(),
                        event.pixelDelta(), event.angleDelta(), event.buttons(), event.modifiers(),
                        event.phase(), event.inverted(), device=event.pointingDevice(),
                    )
                    QApplication.sendEvent(viewport, forwarded)
                    event.accept()
                else:
                    event.ignore()
                return True
        return False
