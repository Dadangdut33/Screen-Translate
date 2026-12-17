"""Shared responsive sidebar for Settings and Reader preferences."""

from __future__ import annotations

import logging

import qtawesome as qta
from PyQt6.QtCore import QEvent, QSize, Qt, QTimer
from PyQt6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPalette
from PyQt6.QtWidgets import QHBoxLayout, QStyleOptionViewItem, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, ListWidget, TransparentToolButton, isDarkTheme
from qfluentwidgets.components.widgets.list_view import ListItemDelegate

from screen_translate.config.settings import SettingsManager
from screen_translate.ui.widgets.icons import load_qta_icon

logger = logging.getLogger(__name__)


class _SettingsNavDelegate(ListItemDelegate):
    """Draws compact icon-only items and muted category headers in the settings sidebar."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: object) -> None:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")  # type: ignore[attr-defined]
        if bool(index.data(_NAV_CATEGORY_ROLE)):  # type: ignore[attr-defined]
            row = int(index.row())  # type: ignore[attr-defined]
            rect = option.rect
            dark = isDarkTheme()
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if text:
                if row > 0:
                    sep_color = QColor(255, 255, 255, 20) if dark else QColor(0, 0, 0, 20)
                    painter.fillRect(rect.left() + 10, rect.top() + 5, max(0, rect.width() - 20), 1, sep_color)
                label_color = QColor(255, 255, 255, 118) if dark else QColor(0, 0, 0, 128)
                painter.setPen(label_color)
                font = QFont(painter.font())
                font.setPixelSize(10)
                font.setWeight(QFont.Weight.DemiBold)
                painter.setFont(font)
                text_rect = rect.adjusted(10, 8 if row > 0 else 2, -8, -2)
                painter.drawText(
                    text_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    text.upper(),
                )
            elif row > 0:
                sep_color = QColor(255, 255, 255, 32) if dark else QColor(0, 0, 0, 28)
                line_w = min(24, max(8, rect.width() - 16))
                lx = rect.x() + (rect.width() - line_w) // 2
                ly = rect.y() + rect.height() // 2
                painter.fillRect(lx, ly, line_w, 1, sep_color)
            painter.restore()
            return

        if text:
            super().paint(painter, option, index)  # type: ignore[arg-type]
            return

        # Compact icon-only mode: draw Fluent pill + indicator, then center icon dead-center
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipping(True)
        painter.setClipRect(option.rect)

        rect = option.rect.adjusted(0, self.margin, 0, -self.margin)
        opt_copy = QStyleOptionViewItem(option)
        opt_copy.rect = rect

        row = index.row()  # type: ignore[attr-defined]
        is_hover = self.hoverRow == row
        is_pressed = self.pressedRow == row

        c = 255 if isDarkTheme() else 0
        if row not in self.selectedRows:
            alpha = (9 if isDarkTheme() else 6) if is_pressed else (12 if is_hover else 0)
        else:
            alpha = (15 if isDarkTheme() else 9) if is_pressed else (25 if is_hover else 17)
        painter.setBrush(QColor(c, c, c, alpha))
        self._drawBackground(painter, opt_copy, index)  # type: ignore[arg-type]

        if row in self.selectedRows and index.column() == 0:  # type: ignore[attr-defined]
            self._drawIndicator(painter, opt_copy, index)  # type: ignore[arg-type]

        icon = index.data(Qt.ItemDataRole.DecorationRole)  # type: ignore[attr-defined]
        if isinstance(icon, QIcon) and not icon.isNull():
            icon_size = option.decorationSize if option.decorationSize.isValid() else QSize(18, 18)
            pm = icon.pixmap(icon_size)
            ix = rect.x() + (rect.width() - icon_size.width()) // 2
            iy = rect.y() + (rect.height() - icon_size.height()) // 2
            painter.drawPixmap(ix, iy, pm)
        painter.restore()


_NAV_CATEGORY_ROLE = Qt.ItemDataRole.UserRole + 1
_NAV_PAGE_INDEX_ROLE = Qt.ItemDataRole.UserRole + 2
_NAV_CATEGORY_TITLE_ROLE = Qt.ItemDataRole.UserRole + 3


class SettingsNavigation(QWidget):
    """A settings container with an outlined sidebar and a compact icon mode."""

    def __init__(
        self, settings: SettingsManager, icons: dict[str, str], preference: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.s = settings
        self._icons = icons
        self._preference = preference
        self._nav_refresh_timer = QTimer(self)
        self._nav_refresh_timer.setSingleShot(True)
        self._nav_refresh_timer.timeout.connect(self._refresh_nav_style)
        self._nav_resize_timer = QTimer(self)
        self._nav_resize_timer.setSingleShot(True)
        self._nav_resize_timer.timeout.connect(self._update_responsive_nav)
        self._watched_window: QWidget | None = None
        raw_mode = str(self.s.get(self._preference, "auto") or "auto").strip().lower()
        self._nav_sidebar_mode: str = "collapsed" if raw_mode == "collapsed" else "auto"
        self._nav_manual_override: bool | None = None
        self._nav_last_auto_compact: bool | None = None
        self._nav_compact: bool = self._nav_sidebar_mode == "collapsed"
        self._nav_panel = QWidget(self)
        self._nav_panel.setObjectName("SettingsNavPanel")
        self._nav_panel.setFixedWidth(210)
        nav_layout = QVBoxLayout(self._nav_panel)
        nav_layout.setContentsMargins(6, 8, 6, 8)
        nav_layout.setSpacing(4)

        self._nav_header_layout = QHBoxLayout()
        self._nav_header_layout.setContentsMargins(6, 0, 2, 2)
        self._nav_header_layout.setSpacing(4)
        self._nav_header_label = CaptionLabel("Settings", self._nav_panel)
        self._nav_header_label.setObjectName("SettingsNavHeaderLabel")
        self._btn_toggle_nav = TransparentToolButton(self._nav_panel)
        self._btn_toggle_nav.setObjectName("btn_toggle_settings_nav")
        self._btn_toggle_nav.setFixedSize(32, 32)
        self._btn_toggle_nav.setIconSize(QSize(16, 16))
        self._btn_toggle_nav.clicked.connect(self._toggle_nav_collapsed)
        self._nav_header_layout.addWidget(self._nav_header_label, 1)
        self._nav_header_layout.addWidget(
            self._btn_toggle_nav, 0, Qt.AlignmentFlag.AlignRight
        )
        nav_layout.addLayout(self._nav_header_layout)

        self._nav_list = ListWidget(self._nav_panel)
        self._nav_list.setIconSize(QSize(18, 18))
        self._nav_list.setSpacing(2)
        self._nav_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._nav_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._nav_list.setItemDelegate(_SettingsNavDelegate(self._nav_list))
        self._nav_list.setObjectName("SettingsNavList")
        nav_layout.addWidget(self._nav_list, 1)

        self._nav_list.currentRowChanged.connect(self._sync_nav_item_colors)
        self._schedule_nav_style_refresh()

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
            self._nav_resize_timer.start(0)
        return super().eventFilter(watched, event)  # type: ignore[arg-type]

    def showEvent(self, event: object) -> None:  # type: ignore[override]
        super().showEvent(event)  # type: ignore[arg-type]
        self._attach_window_watcher()
        self._nav_resize_timer.start(0)

    def _effective_container_width(self) -> int:
        """Measure the real visible container width (viewport or top-level window)."""
        win = self.window()
        win_w = win.width() if win is not None and win.isVisible() else self.width()
        # Subtract MainWindow's left Fluent navigation rail (~48px) when embedded
        if win is not None and win is not self:
            return max(0, win_w - 56)
        return self.width()

    def _toggle_nav_collapsed(self) -> None:
        """Toggle the settings sidebar between collapsed and expanded modes on demand."""
        new_compact = not self._nav_compact
        self._nav_manual_override = new_compact
        w = self._effective_container_width()
        if not self.isVisible() or w <= 0 or w >= 820:
            self._nav_sidebar_mode = "collapsed" if new_compact else "auto"
            self.s.set(self._preference, self._nav_sidebar_mode)
        self._update_responsive_nav()

    def _update_nav_toggle_button(self) -> None:
        if self._nav_header_label is not None:
            self._nav_header_label.setVisible(not self._nav_compact)
        if self._nav_header_layout is not None:
            if self._nav_compact:
                self._nav_header_layout.setContentsMargins(6, 0, 6, 2)
            else:
                self._nav_header_layout.setContentsMargins(6, 0, 2, 2)
        if self._btn_toggle_nav is not None:
            self._btn_toggle_nav.setIcon(
                load_qta_icon("mdi6.menu" if self._nav_compact else "mdi6.menu-open")
            )
            self._btn_toggle_nav.setToolTip(
                "Expand settings sidebar" if self._nav_compact else "Collapse settings sidebar"
            )

    def _update_responsive_nav(self) -> None:
        """Apply manual collapse override or auto-shrink the settings sidebar on narrow windows."""
        if self._nav_panel is None or self._nav_list is None:
            return
        w = self._effective_container_width()
        auto_compact = bool(self.isVisible() and w > 0 and w < 820)
        if self._nav_last_auto_compact is not None and auto_compact != self._nav_last_auto_compact:
            self._nav_manual_override = None
        self._nav_last_auto_compact = auto_compact

        if self._nav_manual_override is not None:
            compact = self._nav_manual_override
            target_w = 56 if compact else (176 if (self.isVisible() and 0 < w < 960) else 210)
        elif auto_compact or self._nav_sidebar_mode == "collapsed":
            compact = True
            target_w = 56
        elif self.isVisible() and 0 < w < 960:
            compact = False
            target_w = 176
        else:
            compact = False
            target_w = 210

        compact_changed = compact != self._nav_compact
        self._nav_compact = compact
        nav_layout = self._nav_panel.layout()
        if nav_layout is not None:
            nav_layout.setContentsMargins(6, 8, 6, 8)
        if self._nav_panel.width() != target_w:
            self._nav_panel.setFixedWidth(target_w)
        self._update_nav_toggle_button()
        for row in range(self._nav_list.count()):
            item = self._nav_list.item(row)
            if item is None:
                continue
            if bool(item.data(_NAV_CATEGORY_ROLE)):
                cat_title = str(item.data(_NAV_CATEGORY_TITLE_ROLE) or "")
                desired_cat = "" if compact else cat_title
                if item.text() != desired_cat:
                    item.setText(desired_cat)
                desired_h = (12 if row > 0 else 4) if compact else (28 if row > 0 else 22)
                if item.sizeHint().height() != desired_h:
                    item.setSizeHint(QSize(0, desired_h))
                continue
            label = str(item.data(Qt.ItemDataRole.UserRole) or item.text())
            desired = "" if compact else label
            if item.text() != desired:
                item.setText(desired)
        if compact_changed:
            self._schedule_nav_style_refresh(0)

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._nav_resize_timer.start(0)

    def changeEvent(self, event: QEvent) -> None:
        """Refresh palette-aware styling when the active theme changes."""
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self._schedule_nav_style_refresh(25)

    def _schedule_nav_style_refresh(self, delay_ms: int = 0) -> None:
        """Coalesce repeated sidebar restyles during palette/theme changes."""
        self._nav_refresh_timer.start(max(0, delay_ms))

    def _refresh_nav_style(self) -> None:
        """Apply sidebar colors aligned with the active Fluent theme."""
        if self._nav_panel is None or self._nav_list is None:
            return

        is_dark_theme = isDarkTheme()
        if is_dark_theme:
            panel_bg = "rgba(39, 39, 39, 0.90)"
            border_color = "rgba(255, 255, 255, 0.08)"
            text_color = QColor(244, 244, 244)
            active_text = QColor(255, 255, 255)
            highlight_bg = QColor(255, 255, 255, 20)
        else:
            panel_bg = "rgba(255, 255, 255, 0.92)"
            border_color = "rgba(0, 0, 0, 0.08)"
            text_color = QColor(28, 28, 28)
            active_text = QColor(28, 28, 28)
            highlight_bg = QColor(0, 0, 0, 18)

        for row in range(self._nav_list.count()):
            item = self._nav_list.item(row)
            if item is not None and not bool(item.data(_NAV_CATEGORY_ROLE)):
                label = str(item.data(Qt.ItemDataRole.UserRole) or item.text())
                item.setIcon(self._nav_icon(label))
        self._update_nav_toggle_button()

        nav_palette = self._nav_list.palette()
        nav_palette.setColor(QPalette.ColorRole.Text, text_color)
        nav_palette.setColor(QPalette.ColorRole.WindowText, text_color)
        nav_palette.setColor(QPalette.ColorRole.Highlight, highlight_bg)
        nav_palette.setColor(QPalette.ColorRole.HighlightedText, active_text)
        self._nav_list.setPalette(nav_palette)
        self._sync_nav_item_colors(text_color=text_color, active_text=active_text)
        self._nav_panel.setStyleSheet(
            f"""
            QWidget#SettingsNavPanel {{
                background-color: {panel_bg};
                border: 1px solid {border_color};
                border-radius: 10px;
            }}
            QListWidget#SettingsNavList {{
                background-color: transparent;
                border: 0;
                outline: 0;
                padding: 0;
                color: {text_color.name(QColor.NameFormat.HexArgb)};
                selection-color: {active_text.name(QColor.NameFormat.HexArgb)};
            }}
            QListWidget#SettingsNavList::item {{
                border: 0;
                border-radius: 6px;
                padding: {"8px 4px" if self._nav_compact else "8px 10px"};
                margin: 0 0 2px 0;
                color: {text_color.name(QColor.NameFormat.HexArgb)};
                background-color: transparent;
            }}
            QListWidget#SettingsNavList::item:selected {{
                background-color: transparent;
                color: {active_text.name(QColor.NameFormat.HexArgb)};
                font-weight: 600;
            }}
            QListWidget#SettingsNavList::item:hover {{
                background-color: transparent;
                color: {text_color.name(QColor.NameFormat.HexArgb)};
            }}
            """
        )

    def _sync_nav_item_colors(
        self,
        *,
        text_color: QColor | None = None,
        active_text: QColor | None = None,
    ) -> None:
        """Force nav item foreground colors so selected text stays readable."""
        if self._nav_list is None:
            return
        dark = isDarkTheme()
        if text_color is None:
            text_color = QColor(244, 244, 244) if dark else QColor(28, 28, 28)
        if active_text is None:
            active_text = QColor(255, 255, 255) if dark else QColor(28, 28, 28)

        current_row = self._nav_list.currentRow()
        for row in range(self._nav_list.count()):
            item = self._nav_list.item(row)
            if item is None or bool(item.data(_NAV_CATEGORY_ROLE)):
                continue
            item.setForeground(
                QBrush(active_text if row == current_row else text_color)
            )

    def _nav_icon(
        self,
        label: str,
    ) -> QIcon:
        """Return a sidebar icon for the given settings section label."""
        if qta is None:
            return QIcon()
        icon_name = self._icons.get(label)
        if not icon_name:
            return QIcon()
        try:
            icon = load_qta_icon(icon_name)
            return icon
        except Exception as exc:
            logger.debug(
                "Could not load qtawesome icon %s for %s: %s",
                icon_name,
                label,
                exc,
            )
            return QIcon()
