"""Shared widget-binding helpers for settings pages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from PyQt6.QtCore import QEvent, QObject, QSize, QTimer, pyqtSignal
from PyQt6.QtWidgets import QFormLayout, QHBoxLayout, QSizePolicy, QStackedLayout, QWidget
from qfluentwidgets import CheckBox, ComboBox, LineEdit, MessageBox, SegmentedWidget, SpinBox


class Debouncer(QObject):
    """Single-shot timer helper that coalesces rapid calls and supports immediate flush."""

    def __init__(
        self,
        parent: QObject | None,
        interval_ms: int,
        callback: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._callback = callback
        self._pending = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(0, int(interval_ms)))
        self._timer.timeout.connect(self._fire)

    def _fire(self) -> None:
        if not self._pending:
            return
        self._pending = False
        self._callback()

    def trigger(self, *_args: object) -> None:
        """Schedule (or reschedule) the callback after the debounce interval."""
        self._pending = True
        self._timer.start()

    def flush(self) -> None:
        """Invoke the callback immediately if a trigger is pending."""
        if self._pending:
            self._timer.stop()
            self._pending = False
            self._callback()

    def cancel(self) -> None:
        """Cancel any pending callback without firing it."""
        self._pending = False
        self._timer.stop()


class SettingsLike(Protocol):
    """Minimal settings interface used by settings binding helpers."""

    def get(self, key: str, default: object = None) -> object: ...

    def set(self, key: str, value: object) -> None: ...


def bind_check(key: str, label: str, settings: SettingsLike) -> CheckBox:
    """Create a checkbox pre-filled from settings and auto-save on toggle."""
    cb = CheckBox(label)
    cb.setChecked(bool(settings.get(key, False)))
    cb.toggled.connect(lambda v: settings.set(key, v))
    return cb


def bind_line(key: str, settings: SettingsLike, placeholder: str = "") -> LineEdit:
    """Create a line edit pre-filled from settings and debounced auto-save on change."""
    le = LineEdit()
    le.setText(str(settings.get(key, "")))
    le.setPlaceholderText(placeholder)
    debouncer = Debouncer(le, 250, lambda: settings.set(key, le.text()))
    le.textChanged.connect(debouncer.trigger)
    le.editingFinished.connect(debouncer.flush)
    return le


def bind_spin(
    key: str, settings: SettingsLike, min_val: int = 0, max_val: int = 9999
) -> SpinBox:
    """Create a spin box pre-filled from settings and debounced auto-save on change."""
    sb = SpinBox()
    sb.setRange(min_val, max_val)
    raw_val = settings.get(key, 0)
    sb.setValue(int(raw_val) if isinstance(raw_val, int | float | str) else 0)
    debouncer = Debouncer(sb, 250, lambda: settings.set(key, sb.value()))
    sb.valueChanged.connect(debouncer.trigger)
    sb.editingFinished.connect(debouncer.flush)
    return sb


def bind_combo(key: str, items: list[str], settings: SettingsLike) -> ComboBox:
    """Create a combo box pre-filled from settings and auto-save on change."""
    cb = ComboBox()
    cb.addItems(items)
    saved = settings.get(key, "")
    idx = cb.findText(str(saved))
    cb.setCurrentIndex(max(0, idx))
    cb.currentTextChanged.connect(lambda v: settings.set(key, v))
    return cb


def bind_check_with_callback(
    key: str,
    label: str,
    settings: SettingsLike,
    callback: Callable[[], None],
) -> CheckBox:
    """Create a checkbox that persists immediately and also runs a callback."""
    cb = CheckBox(label)
    cb.setChecked(bool(settings.get(key, False)))
    cb.toggled.connect(lambda v: settings.set(key, v))
    cb.toggled.connect(lambda _v: callback())
    return cb


def bind_line_with_callback(
    key: str,
    settings: SettingsLike,
    callback: Callable[[], None],
    placeholder: str = "",
) -> LineEdit:
    """Create a line edit that debounces persistence and runs a callback."""
    le = LineEdit()
    le.setText(str(settings.get(key, "")))
    le.setPlaceholderText(placeholder)

    def _apply() -> None:
        settings.set(key, le.text())
        callback()

    debouncer = Debouncer(le, 250, _apply)
    le.textChanged.connect(debouncer.trigger)
    le.editingFinished.connect(debouncer.flush)
    return le


def bind_combo_with_callback(
    key: str,
    items: list[str],
    settings: SettingsLike,
    callback: Callable[[], None],
) -> ComboBox:
    """Create a combo box that persists immediately and also runs a callback."""
    cb = ComboBox()
    cb.addItems(items)
    saved = settings.get(key, "")
    idx = cb.findText(str(saved))
    cb.setCurrentIndex(max(0, idx))
    cb.currentTextChanged.connect(lambda v: settings.set(key, v))
    cb.currentTextChanged.connect(lambda _v: callback())
    return cb


def configure_form_layout(form: QFormLayout) -> None:
    """Make settings forms shrink and wrap more gracefully in narrow viewports."""
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)


def confirm_action(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    yes_text: str = "Confirm",
    cancel_text: str = "Cancel",
    box_cls: type[MessageBox] | None = None,
) -> bool:
    """Prompt the user with a full-window modal confirmation before a destructive action."""
    modal_parent = parent.window() if isinstance(parent, QWidget) else parent
    dialog_cls = box_cls if box_cls is not None else MessageBox
    box = dialog_cls(title, message, modal_parent)
    box.yesButton.setText(yes_text)
    box.cancelButton.setText(cancel_text)
    return bool(box.exec())


def confirm_reset_defaults(
    parent: QWidget | None,
    title: str = "Reset to defaults?",
    message: str = "Are you sure you want to restore these settings to their default values?",
    *,
    box_cls: type[MessageBox] | None = None,
) -> bool:
    """Prompt the user with a modal confirmation before resetting settings."""
    return confirm_action(
        parent,
        title,
        message,
        yes_text="Reset",
        cancel_text="Cancel",
        box_cls=box_cls,
    )


class _CurrentPageStackedLayout(QStackedLayout):
    """Stacked layout that computes size and height-for-width from the current page only."""

    def sizeHint(self) -> QSize:
        current = self.currentWidget()
        if current is not None:
            return current.sizeHint()
        return super().sizeHint()

    def minimumSize(self) -> QSize:
        current = self.currentWidget()
        if current is not None:
            return current.minimumSizeHint()
        return super().minimumSize()

    def hasHeightForWidth(self) -> bool:
        current = self.currentWidget()
        if current is not None:
            return current.hasHeightForWidth()
        return False

    def heightForWidth(self, width: int) -> int:
        current = self.currentWidget()
        if current is not None:
            if current.hasHeightForWidth():
                return current.heightForWidth(width)
            return current.sizeHint().height()
        return super().heightForWidth(width)


class CurrentPageStackedWidget(QWidget):
    """Stacked container whose size hints and height-for-width follow only the current page."""

    currentChanged = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._stack = _CurrentPageStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.currentChanged.connect(self._on_current_changed)
        self._saved_policies: dict[int, QSizePolicy] = {}

    def count(self) -> int:
        return self._stack.count()

    def currentIndex(self) -> int:
        return self._stack.currentIndex()

    def currentWidget(self) -> QWidget | None:
        return self._stack.currentWidget()

    def widget(self, index: int) -> QWidget | None:
        return self._stack.widget(index)

    def indexOf(self, widget: QWidget | None) -> int:
        return self._stack.indexOf(widget)

    def setCurrentIndex(self, index: int) -> None:
        self._stack.setCurrentIndex(index)

    def setCurrentWidget(self, widget: QWidget | None) -> None:
        if widget is not None:
            self._stack.setCurrentWidget(widget)

    def addWidget(self, widget: QWidget | None) -> int:
        if widget is None:
            return -1
        self._saved_policies[id(widget)] = widget.sizePolicy()
        idx = self._stack.addWidget(widget)
        self._sync_policies()
        return idx

    def insertWidget(self, index: int, widget: QWidget | None) -> int:
        if widget is None:
            return -1
        self._saved_policies[id(widget)] = widget.sizePolicy()
        idx = self._stack.insertWidget(index, widget)
        self._sync_policies()
        return idx

    def removeWidget(self, widget: QWidget | None) -> None:
        if widget is not None:
            self._saved_policies.pop(id(widget), None)
        self._stack.removeWidget(widget)
        self._sync_policies()

    def _on_current_changed(self, index: int) -> None:
        self._sync_policies()
        self._stack.invalidate()
        self.updateGeometry()
        self.currentChanged.emit(index)

    def _sync_policies(self) -> None:
        current = self._stack.currentWidget()
        for i in range(self._stack.count()):
            w = self._stack.widget(i)
            if w is None:
                continue
            if w is current:
                saved = self._saved_policies.get(id(w))
                if saved is not None:
                    w.setSizePolicy(saved)
            else:
                if id(w) not in self._saved_policies:
                    self._saved_policies[id(w)] = w.sizePolicy()
                w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def sizeHint(self) -> QSize:
        return self._stack.sizeHint()

    def minimumSizeHint(self) -> QSize:
        return self._stack.minimumSize()

    def hasHeightForWidth(self) -> bool:
        return self._stack.hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        return self._stack.heightForWidth(width)


class ScrollableSegmentedWidget(QWidget):
    """Responsive Fluent tab bar: native SegmentedWidget when wide, native ComboBox when narrow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._callbacks: dict[str, Callable[..., object]] = {}
        self._current_key: str = ""
        self._watched_window: QWidget | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._inner = SegmentedWidget(self)
        self._combo = ComboBox(self)
        self._combo.hide()
        self._combo.currentIndexChanged.connect(self._on_combo_changed)

        layout.addWidget(self._inner, 1)
        layout.addWidget(self._combo, 1)

    def sizeHint(self) -> QSize:
        h = max(self._inner.sizeHint().height(), self._combo.sizeHint().height(), 34)
        return QSize(120, h)

    def minimumSizeHint(self) -> QSize:
        h = max(self._inner.sizeHint().height(), self._combo.sizeHint().height(), 34)
        return QSize(0, h)

    def _attach_window_watcher(self) -> None:
        win = self.window()
        if win is not None and win is not self and win is not self._watched_window:
            if self._watched_window is not None:
                try:
                    self._watched_window.removeEventFilter(self)
                except RuntimeError:
                    pass
            self._watched_window = win
            win.installEventFilter(self)

    def eventFilter(self, watched: object, event: QEvent | None) -> bool:  # type: ignore[override]
        if watched is self._watched_window and event is not None and event.type() == QEvent.Type.Resize:
            self._update_mode()
        return super().eventFilter(watched, event)  # type: ignore[arg-type]

    def showEvent(self, event: object) -> None:  # type: ignore[override]
        super().showEvent(event)  # type: ignore[arg-type]
        self._attach_window_watcher()
        self._update_mode()

    @property
    def items(self) -> dict[str, object]:
        return self._inner.items

    def addItem(
        self,
        routeKey: str,
        text: str,
        onClick: Callable[..., object] | None = None,
        icon: object = None,
    ) -> None:
        if onClick is not None:
            self._callbacks[routeKey] = onClick

        def _wrapped(_checked: bool = False, key: str = routeKey, cb: Callable[..., object] | None = onClick) -> None:
            self._current_key = key
            self._sync_combo_selection(key)
            if cb is not None:
                cb()

        self._inner.addItem(routeKey=routeKey, text=text, onClick=_wrapped, icon=icon)
        self._combo.blockSignals(True)
        self._combo.addItem(text, userData=routeKey)
        self._combo.blockSignals(False)
        self._update_mode()

    def setCurrentItem(self, routeKey: str) -> None:
        self._current_key = routeKey
        self._inner.setCurrentItem(routeKey)
        self._sync_combo_selection(routeKey)

    def currentItem(self) -> object:
        return self._inner.currentItem()

    def _sync_combo_selection(self, routeKey: str) -> None:
        idx = self._combo.findData(routeKey)
        if idx >= 0 and self._combo.currentIndex() != idx:
            self._combo.blockSignals(True)
            self._combo.setCurrentIndex(idx)
            self._combo.blockSignals(False)

    def _on_combo_changed(self, index: int) -> None:
        key = self._combo.itemData(index)
        if not isinstance(key, str) or not key or key == self._current_key:
            return
        self._current_key = key
        self._inner.setCurrentItem(key)
        cb = self._callbacks.get(key)
        if cb is not None:
            cb()

    def _update_mode(self) -> None:
        needed_w = self._inner.sizeHint().width()
        avail_w = self.width()
        # Account for outer scroll area inflating self.width() beyond the actual visible window
        win = self.window()
        if win is not None and win is not self and win.isVisible():
            # MainWindow nav rail + Settings sidebar + margins
            win_avail = max(120, win.width() - (130 if win.width() < 880 else 280))
            avail_w = min(avail_w, win_avail) if avail_w > 0 else win_avail
        use_combo = avail_w > 0 and needed_w > 0 and avail_w < needed_w
        self._inner.setVisible(not use_combo)
        self._combo.setVisible(use_combo)

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._update_mode()
