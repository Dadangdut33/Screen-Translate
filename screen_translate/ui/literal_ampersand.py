"""Application-wide style helper so literal ``&`` characters render instead of Qt mnemonics."""

from __future__ import annotations

import re
from typing import Any

from PyQt6.QtCore import QRect, QSize, Qt
from PyQt6.QtGui import QFontMetrics, QPainter, QPalette
from PyQt6.QtWidgets import (
    QApplication,
    QProxyStyle,
    QStyle,
    QStyleHintReturn,
    QStyleOption,
    QStyleOptionComplex,
    QStyleOptionMenuItem,
    QWidget,
)
from qfluentwidgets import ComboBox, PushButton

_SINGLE_AMP_RE = re.compile(r"(?<!&)&(?!&)")
_MNEMONIC_FLAG_MASK = ~(
    int(Qt.TextFlag.TextShowMnemonic) | int(Qt.TextFlag.TextHideMnemonic)
)
_PATCHED_ATTR = "_literal_ampersand_patched"


def _mnemonic_width_delta(fm: QFontMetrics, text: str) -> int:
    """Return extra pixel width lost when Qt strips mnemonic ``&`` markers."""
    if "&" not in text:
        return 0
    plain_w = fm.horizontalAdvance(text)
    mnem_w = fm.size(int(Qt.TextFlag.TextShowMnemonic), text).width()
    return max(0, plain_w - mnem_w)


class LiteralAmpersandProxyStyle(QProxyStyle):
    """Proxy style that disables Qt mnemonic parsing so single ``&`` displays literally."""

    def drawItemText(
        self,
        painter: QPainter | None,
        rect: QRect,
        flags: int,
        pal: QPalette,
        enabled: bool,
        text: str | None,
        textRole: QPalette.ColorRole = QPalette.ColorRole.NoRole,
    ) -> None:
        super().drawItemText(
            painter,
            rect,
            flags & _MNEMONIC_FLAG_MASK,
            pal,
            enabled,
            text,
            textRole,
        )

    def itemTextRect(
        self,
        fm: QFontMetrics,
        r: QRect,
        flags: int,
        enabled: bool,
        text: str | None,
    ) -> QRect:
        return super().itemTextRect(fm, r, flags & _MNEMONIC_FLAG_MASK, enabled, text)

    def sizeFromContents(
        self,
        ct: QStyle.ContentsType,
        opt: QStyleOption | None,
        size: QSize,
        widget: QWidget | None = None,
    ) -> QSize:
        result = super().sizeFromContents(ct, opt, size, widget)
        text = getattr(opt, "text", "") if opt is not None else ""
        if isinstance(text, str) and "&" in text:
            fm = (
                opt.fontMetrics
                if opt is not None
                else (widget.fontMetrics() if widget is not None else None)
            )
            if fm is not None:
                delta = _mnemonic_width_delta(fm, text)
                if delta > 0:
                    return QSize(result.width() + delta, result.height())
        return result

    def subControlRect(
        self,
        cc: QStyle.ComplexControl,
        opt: QStyleOptionComplex | None,
        sc: QStyle.SubControl,
        widget: QWidget | None = None,
    ) -> QRect:
        rect = super().subControlRect(cc, opt, sc, widget)
        if (
            cc == QStyle.ComplexControl.CC_GroupBox
            and sc == QStyle.SubControl.SC_GroupBoxLabel
            and opt is not None
        ):
            text = getattr(opt, "text", "")
            if isinstance(text, str) and "&" in text:
                delta = _mnemonic_width_delta(opt.fontMetrics, text)
                if delta > 0:
                    return rect.adjusted(0, 0, delta, 0)
        return rect

    def drawControl(
        self,
        element: QStyle.ControlElement,
        option: QStyleOption | None,
        painter: QPainter | None,
        widget: QWidget | None = None,
    ) -> None:
        if (
            element == QStyle.ControlElement.CE_MenuItem
            and isinstance(option, QStyleOptionMenuItem)
            and "&" in option.text
        ):
            opt_copy = QStyleOptionMenuItem(option)
            opt_copy.text = _SINGLE_AMP_RE.sub("&&", option.text)
            super().drawControl(element, opt_copy, painter, widget)
            return
        super().drawControl(element, option, painter, widget)

    def styleHint(
        self,
        hint: QStyle.StyleHint,
        option: QStyleOption | None = None,
        widget: QWidget | None = None,
        returnData: QStyleHintReturn | None = None,
    ) -> int:
        if hint == QStyle.StyleHint.SH_UnderlineShortcut:
            return 0
        return super().styleHint(hint, option, widget, returnData)


def _patch_fluent_button_size_hints() -> None:
    """Compensate ``sizeHint`` / ``minimumSizeHint`` on Fluent buttons & combos under QSS."""
    for cls in (ComboBox, PushButton):
        cls_any: Any = cls
        if getattr(cls_any, _PATCHED_ATTR, False):
            continue
        orig_size_hint = cls_any.sizeHint
        orig_min_size_hint = cls_any.minimumSizeHint

        def _make_wrapper(orig_fn: Any) -> Any:
            def _wrapped(self: Any) -> QSize:
                sz: QSize = orig_fn(self)
                text = self.text() if callable(getattr(self, "text", None)) else ""
                if isinstance(text, str) and "&" in text:
                    delta = _mnemonic_width_delta(self.fontMetrics(), text)
                    if delta > 0:
                        return QSize(sz.width() + delta, sz.height())
                return sz

            return _wrapped

        cls_any.sizeHint = _make_wrapper(orig_size_hint)
        cls_any.minimumSizeHint = _make_wrapper(orig_min_size_hint)
        setattr(cls_any, _PATCHED_ATTR, True)


def install_literal_ampersand_style(app: QApplication) -> None:
    """Configure *app* and Fluent controls so literal ``&`` renders without mnemonic stripping."""
    _patch_fluent_button_size_hints()
    current_style = app.style()
    if not isinstance(current_style, LiteralAmpersandProxyStyle):
        style_key = current_style.name() if current_style is not None else ""
        proxy = (
            LiteralAmpersandProxyStyle(style_key)
            if style_key
            else LiteralAmpersandProxyStyle()
        )
        app.setStyle(proxy)
