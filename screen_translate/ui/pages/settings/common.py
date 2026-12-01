"""Shared widget-binding helpers for settings pages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from PyQt6.QtCore import QSize, pyqtSignal
from PyQt6.QtWidgets import QFormLayout, QSizePolicy, QStackedLayout, QWidget
from qfluentwidgets import CheckBox, ComboBox, LineEdit, MessageBox, SpinBox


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
    """Create a line edit pre-filled from settings and auto-save on change."""
    le = LineEdit()
    le.setText(str(settings.get(key, "")))
    le.setPlaceholderText(placeholder)
    le.textChanged.connect(lambda v: settings.set(key, v))
    return le


def bind_spin(
    key: str, settings: SettingsLike, min_val: int = 0, max_val: int = 9999
) -> SpinBox:
    """Create a spin box pre-filled from settings and auto-save on change."""
    sb = SpinBox()
    sb.setRange(min_val, max_val)
    sb.setValue(int(settings.get(key, 0)))
    sb.valueChanged.connect(lambda v: settings.set(key, v))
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
    """Create a line edit that persists immediately and also runs a callback."""
    le = LineEdit()
    le.setText(str(settings.get(key, "")))
    le.setPlaceholderText(placeholder)
    le.textChanged.connect(lambda v: settings.set(key, v))
    le.textChanged.connect(lambda _v: callback())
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
