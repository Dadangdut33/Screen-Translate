"""Shared UI utility helpers."""

from __future__ import annotations

import importlib.resources
import logging
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEvent, QObject, QPoint
from PyQt6.QtGui import QCursor, QIcon
from PyQt6.QtWidgets import QWidget

logger = logging.getLogger(__name__)

_TABLE_HOVER_PATCHED = False


class _TableCellHoverFilter(QObject):
    """Forward child cell-widget enter/leave events so Fluent row hover stays active."""

    def __init__(self, table: Any) -> None:
        super().__init__(table)
        self._table = table

    def eventFilter(self, watched: object, event: object) -> bool:  # type: ignore[override]
        if isinstance(watched, QWidget) and isinstance(event, QEvent):
            etype = event.type()
            if etype in (QEvent.Type.Enter, QEvent.Type.HoverEnter):
                vp = self._table.viewport()
                pos = vp.mapFromGlobal(watched.mapToGlobal(QPoint(1, 1)))
                row = self._table.rowAt(pos.y())
                if 0 <= row < self._table.rowCount():
                    self._table._setHoverRow(row)
            elif etype == QEvent.Type.Leave:
                vp = self._table.viewport()
                if not vp.rect().contains(vp.mapFromGlobal(QCursor.pos())):
                    self._table._setHoverRow(-1)
        return False


def install_table_cell_hover_fix() -> None:
    """Propagate hover over cell widgets (LineEdit, ComboBox, CheckBox, etc.) to TableWidget rows."""
    global _TABLE_HOVER_PATCHED
    if _TABLE_HOVER_PATCHED:
        return
    from qfluentwidgets import TableWidget

    orig_set_cell_widget = TableWidget.setCellWidget

    def _wrapped_set_cell_widget(self: Any, row: int, column: int, widget: QWidget | None) -> None:
        orig_set_cell_widget(self, row, column, widget)
        if widget is None:
            return
        flt = getattr(self, "_st_cell_hover_filter", None)
        if flt is None:
            flt = _TableCellHoverFilter(self)
            self._st_cell_hover_filter = flt
        for child in (widget, *widget.findChildren(QWidget)):
            if not getattr(child, "_st_hover_filter_installed", False):
                child.installEventFilter(flt)
                child._st_hover_filter_installed = True

    TableWidget.setCellWidget = _wrapped_set_cell_widget  # type: ignore[method-assign]
    _TABLE_HOVER_PATCHED = True


def load_icon() -> QIcon:
    """Load the application icon from bundled assets.

    Falls back to a null icon if the asset is not found.

    Returns:
        QIcon (may be null if asset unavailable).
    """
    try:
        asset = importlib.resources.files("screen_translate.assets").joinpath(
            "logo.ico"
        )
        with importlib.resources.as_file(asset) as path:
            if path.exists():
                return QIcon(str(path))
    except Exception:
        pass

    candidates = [
        Path(__file__).resolve().parents[2] / "assets" / "logo.ico",
        Path(__file__).resolve().parents[3] / "assets" / "logo.ico",
    ]

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend(
            [
                Path(meipass) / "screen_translate" / "assets" / "logo.ico",
                Path(meipass) / "assets" / "logo.ico",
            ]
        )

    for fallback in candidates:
        if fallback.exists():
            return QIcon(str(fallback))
    return QIcon()
