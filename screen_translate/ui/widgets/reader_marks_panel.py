"""Categorized and filterable Marks sidebar (Bookmarks, Highlights, and Notes) for the Reader."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from PyQt6.QtCore import QEvent, QModelIndex, QObject, QPoint, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPaintEvent, QPen, QTextLayout, QTextOption
from PyQt6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    ComboBox,
    FlowLayout,
    LineEdit,
    MessageBoxBase,
    PillPushButton,
    PushButton,
    RoundMenu,
    SearchLineEdit,
    StrongBodyLabel,
    SubtitleLabel,
    ToggleToolButton,
    TransparentToolButton,
    TreeWidget,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate.core.reader.models import (
    HIGHLIGHT_COLORS,
    ReaderBookmark,
    ReaderHighlight,
    ReaderNote,
    TOCEntry,
)
from screen_translate.ui.widgets import bind_toggle_qta_icon, load_qta_icon
from screen_translate.ui.widgets.reader_panels import dot_icon

HIGHLIGHT_COLOR_HEX: dict[str, str] = {
    "yellow": "#FACC15",
    "green": "#4ADE80",
    "blue": "#38BDF8",
    "pink": "#F472B6",
}

_KIND_ACCENT_HEX: dict[str, str] = {
    "bookmark": "#3B82F6",
    "note": "#A855F7",
}

_ROLE_KEY = Qt.ItemDataRole.UserRole
_ROLE_TITLE = Qt.ItemDataRole.UserRole + 1
_ROLE_ENTRY = Qt.ItemDataRole.UserRole + 2
_ROLE_GROUP_META = Qt.ItemDataRole.UserRole + 3  # (label, count)


@dataclass(frozen=True, slots=True)
class MarkEntry:
    """Display/filter projection for a bookmark, highlight, or note row in MarksPanel."""

    kind: Literal["bookmark", "highlight", "note"]
    id: str
    unit_index: int
    sub_order: float
    sort_ts: str
    kind_badge: str
    meta_line: str
    title: str
    subtitle: str
    tooltip: str
    search_blob: str
    group_key: str
    group_label: str
    color: str
    pane_tag: str  # "", "orig", "tr"
    item_obj: ReaderBookmark | ReaderHighlight | ReaderNote


def _wrap_lines(text: str, font: QFont, max_width: int, max_lines: int = 2) -> list[str]:
    """Wrap *text* cleanly to at most *max_lines* lines fitting *max_width*, eliding overflow."""
    cleaned = " ".join(text.split())
    if not cleaned or max_width <= 20:
        return [cleaned] if cleaned else []
    fm = QFontMetrics(font)
    opt = QTextOption(Qt.AlignmentFlag.AlignLeft)
    opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout = QTextLayout(cleaned, font)
    layout.setTextOption(opt)
    layout.beginLayout()
    lines: list[str] = []
    while len(lines) < max_lines:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(float(max_width))
        start = line.textStart()
        length = line.textLength()
        if len(lines) == max_lines - 1 and start + length < len(cleaned):
            remainder = cleaned[start:].strip()
            lines.append(fm.elidedText(remainder, Qt.TextElideMode.ElideRight, max_width))
            break
        lines.append(cleaned[start : start + length].rstrip())
    layout.endLayout()
    return lines or [fm.elidedText(cleaned, Qt.TextElideMode.ElideRight, max_width)]


class _ColorSwatchButton(QPushButton):
    """Crisp circular highlight color swatch with accent selection ring and checkmark."""

    def __init__(self, color_hex: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(color_hex)
        self.setCheckable(True)
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("QPushButton { background: transparent; border: none; padding: 0; }")

    def paintEvent(self, a0: QPaintEvent | None) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        dark = isDarkTheme()

        if self.isChecked():
            ring_pen = QPen(themeColor(), 2.0)
            painter.setPen(ring_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(cx - 11.0, cy - 11.0, 22.0, 22.0))
        elif self.underMouse():
            hover_col = QColor(255, 255, 255, 95) if dark else QColor(0, 0, 0, 75)
            painter.setPen(QPen(hover_col, 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(cx - 10.5, cy - 10.5, 21.0, 21.0))

        # Solid highlight color dot
        dot_r = 8.0
        border_col = QColor(255, 255, 255, 55) if dark else QColor(0, 0, 0, 45)
        painter.setPen(QPen(border_col, 1.0))
        painter.setBrush(self._color)
        painter.drawEllipse(QRectF(cx - dot_r, cy - dot_r, dot_r * 2.0, dot_r * 2.0))

        # High-contrast checkmark when selected
        if self.isChecked():
            check_pen = QPen(QColor("#18181B"), 2.0)
            check_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            check_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(check_pen)
            painter.drawLine(round(cx - 3.5), round(cy + 0.2), round(cx - 1.0), round(cy + 2.8))
            painter.drawLine(round(cx - 1.0), round(cy + 2.8), round(cx + 3.8), round(cy - 2.6))
        painter.end()


class _BookmarkLabelDialog(MessageBoxBase):
    """Compact Fluent dialog for editing a bookmark's custom label."""

    def __init__(self, current_label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.title_lbl = SubtitleLabel("Rename bookmark", self.widget)
        self.label_edit = LineEdit(self.widget)
        self.label_edit.setPlaceholderText("Optional bookmark label (leave blank to clear)…")
        self.label_edit.setClearButtonEnabled(True)
        self.label_edit.setText(current_label)
        self.label_edit.selectAll()
        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.label_edit)
        self.yesButton.setText("Save")
        self.cancelButton.setText("Cancel")
        self.widget.setMinimumWidth(340)


class _MarkItemDelegate(QStyledItemDelegate):
    """Custom delegate providing crisp 2-level hierarchy, zero clipping, and inline action hit-testing."""

    ACTION_BTN_SIZE = 24

    def __init__(self, tree: TreeWidget) -> None:
        super().__init__(tree)
        self._tree = tree

    def _viewport_width(self, option: QStyleOptionViewItem) -> int:
        vp = self._tree.viewport()
        w = vp.width() if vp is not None and vp.width() > 40 else option.rect.width()
        return max(130, w)

    @classmethod
    def action_rect_for(cls, item_rect: QRect) -> QRect:
        card = item_rect.adjusted(4, 2, -4, -3)
        sz = cls.ACTION_BTN_SIZE
        return QRect(card.right() - sz - 4, card.top() + 5, sz, sz)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        avail_w = self._viewport_width(option)
        group_meta = index.data(_ROLE_GROUP_META)
        if isinstance(group_meta, tuple):
            return QSize(avail_w, 32)

        entry = index.data(_ROLE_ENTRY)
        if not isinstance(entry, MarkEntry):
            return super().sizeHint(option, index)

        text_w = max(80, avail_w - 30)
        body_font = QFont(option.font)
        body_font.setPointSizeF(max(9.0, body_font.pointSizeF()))
        body_fm = QFontMetrics(body_font)
        title_lines = _wrap_lines(entry.title, body_font, text_w, max_lines=2)

        meta_h = 18
        title_h = max(1, len(title_lines)) * (body_fm.height() + 1)
        sub_h = 16 if entry.subtitle else 0
        total_h = 8 + meta_h + 4 + title_h + (3 + sub_h if sub_h else 0) + 10
        return QSize(avail_w, max(54, total_h))

    def paint(self, painter: QPainter | None, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if painter is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        accent = themeColor()

        group_meta = index.data(_ROLE_GROUP_META)
        if isinstance(group_meta, tuple) and len(group_meta) == 2:
            self._paint_group(painter, option, index, str(group_meta[0]), int(group_meta[1]), dark)
            painter.restore()
            return

        entry = index.data(_ROLE_ENTRY)
        if isinstance(entry, MarkEntry):
            self._paint_entry(painter, option, entry, dark, accent)
        else:
            super().paint(painter, option, index)
        painter.restore()

    def _paint_group(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
        label: str,
        count: int,
        dark: bool,
    ) -> None:
        rect = option.rect.adjusted(2, 4, -2, -2)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        bg = (
            QColor(255, 255, 255, 22 if hovered else 13)
            if dark
            else QColor(0, 0, 0, 18 if hovered else 10)
        )
        painter.setBrush(bg)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 6, 6)

        expanded = self._tree.isExpanded(index)
        chev_col = QColor(220, 220, 228, 190) if dark else QColor(60, 60, 70, 190)
        chev_font = QFont(option.font)
        chev_font.setPointSizeF(max(8.5, chev_font.pointSizeF() - 0.5))
        painter.setFont(chev_font)
        painter.setPen(chev_col)
        chev_rect = QRect(rect.left() + 6, rect.top(), 14, rect.height())
        painter.drawText(chev_rect, Qt.AlignmentFlag.AlignCenter, "▾" if expanded else "▸")

        count_text = str(count)
        badge_font = QFont(option.font)
        badge_font.setPointSizeF(max(7.5, badge_font.pointSizeF() - 1.5))
        badge_font.setBold(True)
        badge_fm = QFontMetrics(badge_font)
        badge_w = max(20, badge_fm.horizontalAdvance(count_text) + 12)
        badge_rect = QRect(rect.right() - badge_w - 6, rect.top() + (rect.height() - 18) // 2, badge_w, 18)
        badge_bg = QColor(255, 255, 255, 24) if dark else QColor(0, 0, 0, 16)
        painter.setBrush(badge_bg)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(badge_rect, 9, 9)
        painter.setFont(badge_font)
        painter.setPen(QColor("#E4E4E7") if dark else QColor("#27272A"))
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, count_text)

        title_font = QFont(option.font)
        title_font.setBold(True)
        title_font.setPointSizeF(max(8.5, title_font.pointSizeF() - 0.5))
        title_fm = QFontMetrics(title_font)
        title_rect = QRect(chev_rect.right() + 4, rect.top(), max(20, badge_rect.left() - chev_rect.right() - 10), rect.height())
        painter.setFont(title_font)
        painter.setPen(QColor("#F4F4F5") if dark else QColor("#18181B"))
        elided = title_fm.elidedText(label, Qt.TextElideMode.ElideRight, title_rect.width())
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

    def _paint_entry(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        entry: MarkEntry,
        dark: bool,
        accent: QColor,
    ) -> None:
        card = option.rect.adjusted(4, 2, -4, -3)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        if selected:
            bg = QColor(accent)
            bg.setAlpha(38 if dark else 26)
            border = QColor(accent)
            border.setAlpha(155 if dark else 135)
        elif hovered:
            bg = QColor(255, 255, 255, 16) if dark else QColor(0, 0, 0, 12)
            border = QColor(255, 255, 255, 28) if dark else QColor(0, 0, 0, 22)
        else:
            bg = QColor(255, 255, 255, 8) if dark else QColor(255, 255, 255, 195)
            border = QColor(255, 255, 255, 16) if dark else QColor(0, 0, 0, 16)

        painter.setBrush(bg)
        painter.setPen(border)
        painter.drawRoundedRect(card, 7, 7)

        # Left 3px category/highlight accent stripe
        stripe_hex = (
            HIGHLIGHT_COLOR_HEX.get(entry.color, HIGHLIGHT_COLOR_HEX["yellow"])
            if entry.kind == "highlight"
            else _KIND_ACCENT_HEX.get(entry.kind, "#3B82F6")
        )
        stripe_col = QColor(stripe_hex)
        painter.setBrush(stripe_col)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(card.left() + 1.0, card.top() + 6.0, 3.0, max(12.0, card.height() - 12.0)), 1.5, 1.5)

        act_rect = self.action_rect_for(option.rect)
        content_left = card.left() + 11
        content_right = card.right() - 8

        # Row 1: Type badge pill + inline metadata + top-right action button
        eyebrow_y = card.top() + 7
        pill_font = QFont(option.font)
        pill_font.setPointSizeF(max(7.0, pill_font.pointSizeF() - 2.0))
        pill_font.setBold(True)
        pill_fm = QFontMetrics(pill_font)
        pill_w = pill_fm.horizontalAdvance(entry.kind_badge) + 10
        pill_rect = QRect(content_left, eyebrow_y, pill_w, 16)

        pill_bg = QColor(stripe_col)
        pill_bg.setAlpha(46 if dark else 36)
        painter.setBrush(pill_bg)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(pill_rect, 4, 4)
        painter.setFont(pill_font)
        pill_fg = stripe_col.lighter(135) if dark else stripe_col.darker(155)
        painter.setPen(pill_fg)
        painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, entry.kind_badge)

        meta_left = pill_rect.right() + 6
        meta_w = max(10, act_rect.left() - meta_left - 4)
        if entry.meta_line and meta_w > 18:
            meta_font = QFont(option.font)
            meta_font.setPointSizeF(max(7.5, meta_font.pointSizeF() - 1.5))
            meta_fm = QFontMetrics(meta_font)
            painter.setFont(meta_font)
            painter.setPen(QColor(210, 210, 218, 175) if dark else QColor(82, 82, 91, 200))
            elided_meta = meta_fm.elidedText(entry.meta_line, Qt.TextElideMode.ElideRight, meta_w)
            painter.drawText(QRect(meta_left, eyebrow_y, meta_w, 16), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided_meta)

        # Action button "⋯"
        if hovered or selected:
            btn_bg = QColor(255, 255, 255, 22) if dark else QColor(0, 0, 0, 14)
            painter.setBrush(btn_bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(act_rect, 5, 5)
        dots_col = QColor(240, 240, 245, 220 if (hovered or selected) else 120) if dark else QColor(40, 40, 48, 220 if (hovered or selected) else 120)
        painter.setPen(dots_col)
        dots_font = QFont(option.font)
        dots_font.setBold(True)
        painter.setFont(dots_font)
        painter.drawText(act_rect, Qt.AlignmentFlag.AlignCenter, "⋯")

        # Row 2: Wrapped primary text (1-2 lines, never clipped)
        body_font = QFont(option.font)
        body_font.setPointSizeF(max(9.0, body_font.pointSizeF()))
        body_fm = QFontMetrics(body_font)
        text_w = max(40, content_right - content_left)
        lines = _wrap_lines(entry.title, body_font, text_w, max_lines=2)
        painter.setFont(body_font)
        painter.setPen(QColor("#F4F4F5") if dark else QColor("#18181B"))
        y = eyebrow_y + 20
        for line in lines:
            painter.drawText(QRect(content_left, y, text_w, body_fm.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, line)
            y += body_fm.height() + 1

        # Row 3: Optional secondary caption line (quote / note preview / linked note)
        if entry.subtitle:
            sub_font = QFont(option.font)
            sub_font.setPointSizeF(max(7.5, sub_font.pointSizeF() - 1.5))
            sub_fm = QFontMetrics(sub_font)
            painter.setFont(sub_font)
            painter.setPen(QColor(195, 195, 205, 175) if dark else QColor(100, 100, 110, 205))
            elided_sub = sub_fm.elidedText(entry.subtitle, Qt.TextElideMode.ElideRight, text_w)
            painter.drawText(QRect(content_left, y + 2, text_w, sub_fm.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_sub)


class MarksPanel(QWidget):
    """Categorized sidebar showing Bookmarks, Highlights, and Notes grouped by chapter/page."""

    bookmark_jump_requested = pyqtSignal(object)  # ReaderBookmark
    bookmark_rename_requested = pyqtSignal(str, str)  # bookmark_id, new_label
    bookmark_delete_requested = pyqtSignal(str)  # bookmark_id
    highlight_jump_requested = pyqtSignal(object)  # ReaderHighlight
    highlight_recolor_requested = pyqtSignal(str, str)  # highlight_id, color
    highlight_delete_requested = pyqtSignal(str)  # highlight_id
    highlight_link_note_requested = pyqtSignal(object)  # ReaderHighlight
    note_open_requested = pyqtSignal(object)  # ReaderNote
    note_jump_requested = pyqtSignal(object)  # ReaderNote
    note_delete_requested = pyqtSignal(str)  # note_id
    export_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")

        self._bookmarks: list[ReaderBookmark] = []
        self._highlights: list[ReaderHighlight] = []
        self._notes: list[ReaderNote] = []
        self._toc_entries: list[TOCEntry] = []
        self._is_pdf = False
        self._target_lang = ""

        self._category: str = "all"
        self._color_filter: str = ""
        self._pane_filter: str = "all"
        self._sort_mode: str = "position"
        self._collapsed_groups: set[str] = set()
        self._entries_by_id: dict[tuple[str, str], MarkEntry] = {}
        self._filtered_entries: list[MarkEntry] = []
        self._active_menu: RoundMenu | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # 1. Search bar
        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText("Search marks, quotes, notes…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("Search marks")
        self.search_edit.textChanged.connect(lambda _t: self._rebuild_tree())
        root.addWidget(self.search_edit)

        # 2. Structured 2x2 category tabs (zero wrapping chaos, never clips counts)
        cat_grid = QGridLayout()
        cat_grid.setContentsMargins(0, 0, 0, 0)
        cat_grid.setHorizontalSpacing(4)
        cat_grid.setVerticalSpacing(4)
        cat_grid.setColumnStretch(0, 1)
        cat_grid.setColumnStretch(1, 1)
        self._cat_group = QButtonGroup(self)
        self._cat_group.setExclusive(True)
        self.cat_buttons: dict[str, PillPushButton] = {}
        cat_specs = (
            (0, 0, "all", "All"),
            (0, 1, "bookmarks", "Bookmarks"),
            (1, 0, "highlights", "Highlights"),
            (1, 1, "notes", "Notes"),
        )
        for r, c, key, label in cat_specs:
            btn = PillPushButton(self)
            btn.setText(f"{label} (0)")
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _c=False, k=key: self._set_category(k))
            self._cat_group.addButton(btn)
            cat_grid.addWidget(btn, r, c)
            self.cat_buttons[key] = btn
        self.cat_buttons["all"].setChecked(True)
        root.addLayout(cat_grid)

        # 3. Clean single-line utility bar: Sort + collapsible Filters button + Export
        ctrl_row = QHBoxLayout()
        ctrl_row.setContentsMargins(0, 0, 0, 0)
        ctrl_row.setSpacing(4)
        self.sort_combo = ComboBox(self)
        self.sort_combo.addItem("Sort: Position", userData="position")
        self.sort_combo.addItem("Sort: Newest", userData="newest")
        self.sort_combo.setFixedHeight(28)
        self.sort_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.sort_combo.setAccessibleName("Sort marks")
        self.sort_combo.currentIndexChanged.connect(lambda _i: self._on_sort_changed())
        ctrl_row.addWidget(self.sort_combo, 1)

        self.filter_btn = ToggleToolButton(self)
        bind_toggle_qta_icon(self.filter_btn, "mdi6.filter-variant")
        self.filter_btn.setFixedSize(28, 28)
        self.filter_btn.setToolTip("Highlight color & pane filters")
        self.filter_btn.setAccessibleName("Toggle highlight filters")
        self.filter_btn.toggled.connect(self._update_hl_filter_visibility)
        ctrl_row.addWidget(self.filter_btn)

        self.export_btn = TransparentToolButton(load_qta_icon("mdi6.export-variant"), self)
        self.export_btn.setFixedSize(28, 28)
        self.export_btn.setToolTip("Export filtered marks…")
        self.export_btn.setAccessibleName("Export filtered marks")
        self.export_btn.clicked.connect(self.export_requested.emit)
        ctrl_row.addWidget(self.export_btn)
        root.addLayout(ctrl_row)

        # 4. Collapsible secondary filters card (hidden by default to keep sidebar uncluttered)
        self.hl_filter_row = QFrame(self)
        self.hl_filter_row.setObjectName("MarksFilterCard")
        flt_lay = QVBoxLayout(self.hl_filter_row)
        flt_lay.setContentsMargins(8, 6, 8, 8)
        flt_lay.setSpacing(6)

        col_lbl = CaptionLabel("Highlight color", self.hl_filter_row)
        flt_lay.addWidget(col_lbl)

        swatch_host = QWidget(self.hl_filter_row)
        swatch_host.setStyleSheet("background: transparent;")
        hl_flow = FlowLayout(swatch_host, needAni=False)
        hl_flow.setContentsMargins(0, 0, 0, 0)
        hl_flow.setHorizontalSpacing(4)
        hl_flow.setVerticalSpacing(4)
        self._color_group = QButtonGroup(self)
        self._color_group.setExclusive(True)
        self.color_buttons: dict[str, QAbstractButton] = {}
        all_col = PillPushButton(swatch_host)
        all_col.setText("Any")
        all_col.setCheckable(True)
        all_col.setChecked(True)
        all_col.setFixedHeight(26)
        all_col.clicked.connect(lambda _c=False: self._set_color_filter(""))
        self._color_group.addButton(all_col)
        hl_flow.addWidget(all_col)
        self.color_buttons[""] = all_col

        for color in HIGHLIGHT_COLORS:
            cb = _ColorSwatchButton(HIGHLIGHT_COLOR_HEX[color], swatch_host)
            cb.setToolTip(f"{color.title()} highlights")
            cb.setAccessibleName(f"{color.title()} highlights")
            cb.clicked.connect(lambda _c=False, col=color: self._set_color_filter(col))
            self._color_group.addButton(cb)
            hl_flow.addWidget(cb)
            self.color_buttons[color] = cb
        flt_lay.addWidget(swatch_host)

        pane_lbl = CaptionLabel("Pane & language", self.hl_filter_row)
        flt_lay.addWidget(pane_lbl)
        self.pane_combo = ComboBox(self.hl_filter_row)
        self.pane_combo.addItem("All panes", userData="all")
        self.pane_combo.addItem("Original", userData="orig")
        self.pane_combo.addItem("Translated (all)", userData="tr")
        self.pane_combo.setFixedHeight(26)
        self.pane_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.pane_combo.setToolTip("Filter highlights by pane or language")
        self.pane_combo.setAccessibleName("Highlight pane filter")
        self.pane_combo.currentIndexChanged.connect(lambda _i: self._on_pane_changed())
        flt_lay.addWidget(self.pane_combo)

        self.hl_filter_row.hide()
        root.addWidget(self.hl_filter_row)

        # Compact active-filter summary pill (shown when secondary filter active while drawer closed)
        self.active_filter_bar = QWidget(self)
        self.active_filter_bar.setStyleSheet("background: transparent;")
        af_lay = QHBoxLayout(self.active_filter_bar)
        af_lay.setContentsMargins(2, 0, 2, 0)
        af_lay.setSpacing(4)
        self.active_filter_lbl = CaptionLabel("", self.active_filter_bar)
        af_lay.addWidget(self.active_filter_lbl, 1)
        self.reset_subfilter_btn = TransparentToolButton(load_qta_icon("mdi6.close"), self.active_filter_bar)
        self.reset_subfilter_btn.setFixedSize(20, 20)
        self.reset_subfilter_btn.setToolTip("Clear highlight color & pane filters")
        self.reset_subfilter_btn.clicked.connect(lambda _c=False: self.set_filter(color="", pane="all"))
        af_lay.addWidget(self.reset_subfilter_btn)
        self.active_filter_bar.hide()
        root.addWidget(self.active_filter_bar)

        # 5. Hierarchical marks tree + empty states
        self.tree_stack = QStackedWidget(self)
        self.tree_stack.setStyleSheet("background: transparent;")

        self.tree = TreeWidget(self.tree_stack)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(6)
        self.tree.setAnimated(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setUniformRowHeights(False)
        self.tree.setMouseTracking(True)
        self.tree.setStyleSheet("QTreeWidget { background: transparent; border: none; outline: none; }")
        self._delegate = _MarkItemDelegate(self.tree)
        self.tree.setItemDelegate(self._delegate)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        self.tree.itemActivated.connect(self._on_tree_item_activated)
        self.tree.itemExpanded.connect(self._on_group_expanded)
        self.tree.itemCollapsed.connect(self._on_group_collapsed)
        if vp := self.tree.viewport():
            vp.installEventFilter(self)
        self.tree_stack.addWidget(self.tree)

        self.empty_widget = QWidget(self.tree_stack)
        self.empty_widget.setStyleSheet("background: transparent;")
        e_lay = QVBoxLayout(self.empty_widget)
        e_lay.setContentsMargins(14, 24, 14, 24)
        e_lay.setSpacing(6)
        e_lay.addStretch(1)
        self.empty_title_lbl = StrongBodyLabel("No marks yet", self.empty_widget)
        self.empty_title_lbl.setWordWrap(True)
        self.empty_title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_lay.addWidget(self.empty_title_lbl)
        self.empty_desc_lbl = CaptionLabel(
            "Add bookmarks from the toolbar, select text to highlight, or write notes.",
            self.empty_widget,
        )
        self.empty_desc_lbl.setWordWrap(True)
        self.empty_desc_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_lay.addWidget(self.empty_desc_lbl)
        self.clear_filters_btn = PushButton("Clear filters", self.empty_widget)
        self.clear_filters_btn.clicked.connect(self.clear_filters)
        self.clear_filters_btn.hide()
        e_lay.addWidget(self.clear_filters_btn, 0, Qt.AlignmentFlag.AlignCenter)
        e_lay.addStretch(1)
        self.tree_stack.addWidget(self.empty_widget)

        root.addWidget(self.tree_stack, 1)

        qconfig.themeChanged.connect(self._apply_theme_styles)
        self.destroyed.connect(self._disconnect_theme)
        self._apply_theme_styles()

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_theme_styles)
        except (RuntimeError, TypeError):
            pass

    def _apply_theme_styles(self) -> None:
        dark = isDarkTheme()
        card_bg = "rgba(255, 255, 255, 0.045)" if dark else "rgba(0, 0, 0, 0.035)"
        card_bd = "rgba(255, 255, 255, 0.10)" if dark else "rgba(0, 0, 0, 0.09)"
        self.hl_filter_row.setStyleSheet(
            f"QFrame#MarksFilterCard {{ background-color: {card_bg}; border: 1px solid {card_bd}; border-radius: 8px; }}"
        )
        if vp := self.tree.viewport():
            vp.update()

    def set_data(
        self,
        *,
        bookmarks: Sequence[ReaderBookmark],
        highlights: Sequence[ReaderHighlight],
        notes: Sequence[ReaderNote],
        toc_entries: Sequence[TOCEntry] = (),
        is_pdf: bool = False,
        target_lang: str = "",
    ) -> None:
        self._bookmarks = list(bookmarks)
        self._highlights = list(highlights)
        self._notes = list(notes)
        self._toc_entries = list(toc_entries)
        self._is_pdf = bool(is_pdf)
        self._target_lang = str(target_lang or "")

        prev_pane = self._pane_filter
        langs = sorted({hl.target_lang for hl in self._highlights if hl.target_lang and hl.target_lang != "*"})
        self.pane_combo.blockSignals(True)
        self.pane_combo.clear()
        self.pane_combo.addItem("All panes", userData="all")
        self.pane_combo.addItem("Original", userData="orig")
        self.pane_combo.addItem("Translated (all)", userData="tr")
        for lang in langs:
            self.pane_combo.addItem(f"Translated ({lang})", userData=f"lang:{lang}")
        idx = self.pane_combo.findData(prev_pane)
        if idx >= 0:
            self.pane_combo.setCurrentIndex(idx)
            self._pane_filter = prev_pane
        else:
            self.pane_combo.setCurrentIndex(0)
            self._pane_filter = "all"
        self.pane_combo.blockSignals(False)

        self._update_hl_filter_visibility()
        self._rebuild_tree()

    def set_filter(
        self,
        *,
        category: str | None = None,
        color: str | None = None,
        pane: str | None = None,
        sort_mode: str | None = None,
        query: str | None = None,
    ) -> None:
        if category is not None and category in self.cat_buttons:
            self._category = category
            self.cat_buttons[category].setChecked(True)
        if color is not None and color in self.color_buttons:
            self._color_filter = color
            self.color_buttons[color].setChecked(True)
        if pane is not None:
            idx = self.pane_combo.findData(pane)
            if idx >= 0:
                self._pane_filter = pane
                self.pane_combo.blockSignals(True)
                self.pane_combo.setCurrentIndex(idx)
                self.pane_combo.blockSignals(False)
        if sort_mode is not None:
            idx = self.sort_combo.findData(sort_mode)
            if idx >= 0:
                self._sort_mode = sort_mode
                self.sort_combo.blockSignals(True)
                self.sort_combo.setCurrentIndex(idx)
                self.sort_combo.blockSignals(False)
        if query is not None:
            self.search_edit.blockSignals(True)
            self.search_edit.setText(query)
            self.search_edit.blockSignals(False)
        self._update_hl_filter_visibility()
        self._rebuild_tree()

    def clear_filters(self) -> None:
        self.set_filter(category="all", color="", pane="all", query="")

    def filtered_marks(self) -> tuple[list[ReaderBookmark], list[ReaderHighlight], list[ReaderNote]]:
        bms: list[ReaderBookmark] = []
        hls: list[ReaderHighlight] = []
        notes: list[ReaderNote] = []
        for entry in self._filtered_entries:
            if isinstance(entry.item_obj, ReaderBookmark):
                bms.append(entry.item_obj)
            elif isinstance(entry.item_obj, ReaderHighlight):
                hls.append(entry.item_obj)
            elif isinstance(entry.item_obj, ReaderNote):
                notes.append(entry.item_obj)
        return (bms, hls, notes)

    def _set_category(self, category: str) -> None:
        self._category = category
        self._update_hl_filter_visibility()
        self._rebuild_tree()

    def _set_color_filter(self, color: str) -> None:
        self._color_filter = color
        self._update_hl_filter_visibility()
        self._rebuild_tree()

    def _on_pane_changed(self) -> None:
        self._pane_filter = str(self.pane_combo.currentData() or "all")
        self._update_hl_filter_visibility()
        self._rebuild_tree()

    def _on_sort_changed(self) -> None:
        self._sort_mode = str(self.sort_combo.currentData() or "position")
        self._rebuild_tree()

    def _update_hl_filter_visibility(self) -> None:
        supports_hl = self._category in {"all", "highlights"}
        self.filter_btn.setEnabled(supports_hl)
        drawer_open = supports_hl and self.filter_btn.isChecked()
        self.hl_filter_row.setVisible(drawer_open)

        active_parts: list[str] = []
        if supports_hl and self._color_filter:
            active_parts.append(self._color_filter.title())
        if supports_hl and self._pane_filter != "all":
            active_parts.append(self.pane_combo.currentText())
        if active_parts and not drawer_open:
            self.active_filter_lbl.setText("Filter: " + " · ".join(active_parts))
            self.active_filter_bar.show()
        else:
            self.active_filter_bar.hide()

    def _group_for_unit(self, unit_index: int) -> tuple[str, str]:
        if unit_index < 0:
            return ("book_notes", "Book Notes")
        if self._is_pdf:
            return (f"unit:{unit_index}", f"Page {unit_index + 1}")
        toc_title = ""
        for toc in self._toc_entries:
            if toc.unit_index <= unit_index and toc.title.strip():
                toc_title = toc.title.strip()
            elif toc.unit_index > unit_index:
                break
        if toc_title:
            return (f"unit:{unit_index}", f"Ch {unit_index + 1} · {toc_title}")
        return (f"unit:{unit_index}", f"Chapter {unit_index + 1}")

    def _build_all_entries(self) -> list[MarkEntry]:
        note_by_id = {n.id: n for n in self._notes}
        entries: list[MarkEntry] = []

        for bm in self._bookmarks:
            gkey, glabel = self._group_for_unit(bm.unit_index)
            pct = f"{round(max(0.0, min(1.0, bm.scroll_ratio)) * 100)}%"
            loc = f"Page {bm.unit_index + 1}" if self._is_pdf else f"Ch {bm.unit_index + 1}"
            title = bm.label.strip() or f"Saved position on {loc}"
            meta_parts = [pct]
            if bm.created_at:
                meta_parts.append(bm.created_at[:10])
            entries.append(
                MarkEntry(
                    kind="bookmark",
                    id=bm.id,
                    unit_index=bm.unit_index,
                    sub_order=bm.scroll_ratio,
                    sort_ts=bm.created_at,
                    kind_badge="BOOKMARK",
                    meta_line=" · ".join(meta_parts),
                    title=title,
                    subtitle="",
                    tooltip=f"{title}\n{loc} ({pct})",
                    search_blob=f"{title} {loc} {glabel}".lower(),
                    group_key=gkey,
                    group_label=glabel,
                    color="",
                    pane_tag="",
                    item_obj=bm,
                )
            )

        for hl in self._highlights:
            gkey, glabel = self._group_for_unit(hl.unit_index)
            snippet = " ".join(hl.selected_text.split())
            if hl.target_lang == "":
                pane_tag = "orig"
                pane_short = "Original"
            elif hl.target_lang == "*":
                pane_tag = ""
                pane_short = "Saved"
            else:
                pane_tag = "tr"
                pane_short = hl.target_lang.upper()
            meta_parts = [pane_short]
            if hl.created_at:
                meta_parts.append(hl.created_at[:10])
            sub = ""
            if hl.note_id and hl.note_id in note_by_id:
                linked = note_by_id[hl.note_id]
                sub = f"Note: {linked.title or 'Linked note'}"
            entries.append(
                MarkEntry(
                    kind="highlight",
                    id=hl.id,
                    unit_index=hl.unit_index,
                    sub_order=max(0.0, float(hl.start_offset)) / 1_000_000.0,
                    sort_ts=hl.created_at,
                    kind_badge=hl.color.upper(),
                    meta_line=" · ".join(meta_parts),
                    title=snippet or "(Empty highlight)",
                    subtitle=sub,
                    tooltip=f"[{hl.color.title()} · {pane_short}] {hl.selected_text}",
                    search_blob=f"{hl.selected_text} {hl.color} {pane_short} {glabel}".lower(),
                    group_key=gkey,
                    group_label=glabel,
                    color=hl.color,
                    pane_tag=pane_tag,
                    item_obj=hl,
                )
            )

        for note in self._notes:
            gkey, glabel = self._group_for_unit(note.unit_index)
            body_preview = " ".join(note.content_md.split())
            title = note.title.strip() or ("Book Note" if note.unit_index < 0 else glabel)
            quote_preview = " ".join(note.quote_text.split())
            note_summary = body_preview or (f'"{quote_preview}"' if quote_preview else "Empty note")
            meta_parts = ["Book-wide" if note.unit_index < 0 else ("Page" if self._is_pdf else "Chapter")]
            note_date = (note.updated_at or note.created_at)[:10]
            if note_date:
                meta_parts.append(note_date)
            entries.append(
                MarkEntry(
                    kind="note",
                    id=note.id,
                    unit_index=note.unit_index,
                    sub_order=0.0,
                    sort_ts=note.updated_at or note.created_at,
                    kind_badge="NOTE",
                    meta_line=" · ".join(meta_parts),
                    title=title,
                    subtitle=note_summary,
                    tooltip=f"{title}\n{note.content_md[:240]}".strip(),
                    search_blob=f"{note.title} {note.quote_text} {note.content_md} {glabel}".lower(),
                    group_key=gkey,
                    group_label=glabel,
                    color="",
                    pane_tag="",
                    item_obj=note,
                )
            )
        return entries

    def _matches_non_category_filters(self, entry: MarkEntry, query: str) -> bool:
        if query and query not in entry.search_blob:
            return False
        if entry.kind == "highlight" and self._category in {"all", "highlights"}:
            if self._color_filter and entry.color != self._color_filter:
                return False
            if self._pane_filter == "orig" and entry.pane_tag == "tr":
                return False
            if self._pane_filter == "tr" and entry.pane_tag == "orig":
                return False
            if self._pane_filter.startswith("lang:"):
                want_lang = self._pane_filter[5:]
                if not (isinstance(entry.item_obj, ReaderHighlight) and entry.item_obj.target_lang == want_lang):
                    return False
        return True

    def _rebuild_tree(self) -> None:
        all_entries = self._build_all_entries()
        self._entries_by_id = {(e.kind, e.id): e for e in all_entries}
        query = self.search_edit.text().strip().lower()

        eligible = [e for e in all_entries if self._matches_non_category_filters(e, query)]
        counts = {
            "all": len(eligible),
            "bookmarks": sum(1 for e in eligible if e.kind == "bookmark"),
            "highlights": sum(1 for e in eligible if e.kind == "highlight"),
            "notes": sum(1 for e in eligible if e.kind == "note"),
        }
        labels = {"all": "All", "bookmarks": "Bookmarks", "highlights": "Highlights", "notes": "Notes"}
        for key, btn in self.cat_buttons.items():
            btn.setText(f"{labels[key]} ({counts[key]})")

        if self._category == "bookmarks":
            visible = [e for e in eligible if e.kind == "bookmark"]
        elif self._category == "highlights":
            visible = [e for e in eligible if e.kind == "highlight"]
        elif self._category == "notes":
            visible = [e for e in eligible if e.kind == "note"]
        else:
            visible = eligible

        if self._sort_mode == "newest":
            visible.sort(key=lambda e: (e.sort_ts, -e.unit_index), reverse=True)
        else:
            kind_order = {"bookmark": 0, "highlight": 1, "note": 2}
            visible.sort(
                key=lambda e: (
                    1 if e.unit_index < 0 else 0,
                    e.unit_index,
                    kind_order[e.kind],
                    e.sub_order,
                    e.sort_ts,
                )
            )
        self._filtered_entries = visible

        self.tree.blockSignals(True)
        self.tree.clear()

        if not visible:
            self.tree.blockSignals(False)
            if not all_entries:
                self.empty_title_lbl.setText("No bookmarks, highlights, or notes yet")
                self.empty_desc_lbl.setText(
                    "Bookmark pages from the toolbar, select text to highlight, or add book notes."
                )
                self.clear_filters_btn.hide()
            else:
                self.empty_title_lbl.setText("No matching marks")
                self.empty_desc_lbl.setText("Try adjusting the search text, category, color, or pane filters.")
                self.clear_filters_btn.show()
            self.tree_stack.setCurrentWidget(self.empty_widget)
            return

        grouped: dict[str, tuple[str, list[MarkEntry]]] = {}
        for entry in visible:
            if entry.group_key not in grouped:
                grouped[entry.group_key] = (entry.group_label, [])
            grouped[entry.group_key][1].append(entry)

        group_items = list(grouped.items())
        if self._sort_mode == "newest":
            group_items.sort(key=lambda kv: max(e.sort_ts for e in kv[1][1]), reverse=True)
        else:
            group_items.sort(
                key=lambda kv: (
                    1 if kv[1][1][0].unit_index < 0 else 0,
                    kv[1][1][0].unit_index,
                )
            )

        for gkey, (glabel, items) in group_items:
            g_item = QTreeWidgetItem(self.tree)
            g_item.setText(0, f"{glabel} ({len(items)})")
            g_item.setData(0, _ROLE_KEY, ("group", gkey))
            g_item.setData(0, _ROLE_GROUP_META, (glabel, len(items)))
            g_item.setToolTip(0, f"{glabel} — {len(items)} item(s)")

            for entry in items:
                c_item = QTreeWidgetItem(g_item)
                c_item.setData(0, _ROLE_KEY, (entry.kind, entry.id))
                c_item.setData(0, _ROLE_TITLE, entry.title)
                c_item.setData(0, _ROLE_ENTRY, entry)
                c_item.setToolTip(0, entry.tooltip)

            g_item.setExpanded(gkey not in self._collapsed_groups)

        self.tree.blockSignals(False)
        self.tree.doItemsLayout()
        self.tree_stack.setCurrentWidget(self.tree)

    def _on_group_expanded(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, _ROLE_KEY)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "group":
            self._collapsed_groups.discard(str(data[1]))
            if vp := self.tree.viewport():
                vp.update()

    def _on_group_collapsed(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, _ROLE_KEY)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "group":
            self._collapsed_groups.add(str(data[1]))
            if vp := self.tree.viewport():
                vp.update()

    def _entry_for_tree_item(self, item: QTreeWidgetItem | None) -> MarkEntry | None:
        if item is None:
            return None
        entry = item.data(0, _ROLE_ENTRY)
        if isinstance(entry, MarkEntry):
            return entry
        data = item.data(0, _ROLE_KEY)
        if isinstance(data, tuple) and len(data) == 2 and data[0] != "group":
            return self._entries_by_id.get((str(data[0]), str(data[1])))
        return None

    def _on_tree_item_activated(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, _ROLE_KEY)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "group":
            item.setExpanded(not item.isExpanded())
            return
        if entry := self._entry_for_tree_item(item):
            self._activate_entry(entry)

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        vp = self.tree.viewport()
        if vp is not None and watched is vp and event is not None:
            if event.type() == QEvent.Type.Resize:
                self.tree.doItemsLayout()
            elif event.type() == QEvent.Type.MouseButtonRelease and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton:
                    pos = event.position().toPoint()
                    item = self.tree.itemAt(pos)
                    if item is not None:
                        data = item.data(0, _ROLE_KEY)
                        if isinstance(data, tuple) and len(data) == 2 and data[0] == "group":
                            item.setExpanded(not item.isExpanded())
                            return True
                        if entry := self._entry_for_tree_item(item):
                            rect = self.tree.visualItemRect(item)
                            if _MarkItemDelegate.action_rect_for(rect).contains(pos):
                                self._open_entry_menu(entry, event.globalPosition().toPoint())
                            else:
                                self._activate_entry(entry)
                            return True
        return super().eventFilter(watched, event)

    def _activate_entry(self, entry: MarkEntry) -> None:
        if isinstance(entry.item_obj, ReaderBookmark):
            self.bookmark_jump_requested.emit(entry.item_obj)
        elif isinstance(entry.item_obj, ReaderHighlight):
            self.highlight_jump_requested.emit(entry.item_obj)
        elif isinstance(entry.item_obj, ReaderNote):
            self.note_open_requested.emit(entry.item_obj)

    def _on_tree_context_menu(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        if entry := self._entry_for_tree_item(item):
            vp = self.tree.viewport()
            if vp is not None:
                self._open_entry_menu(entry, vp.mapToGlobal(pos))

    def _open_entry_menu(self, entry: MarkEntry, global_pos: QPoint) -> None:
        menu = RoundMenu(parent=self)
        if isinstance(entry.item_obj, ReaderBookmark):
            bm = entry.item_obj
            act_jump = Action(load_qta_icon("mdi6.arrow-right-circle-outline"), "Jump to bookmark", menu)
            act_jump.triggered.connect(lambda _c=False, b=bm: self.bookmark_jump_requested.emit(b))
            menu.addAction(act_jump)

            act_ren = Action(load_qta_icon("mdi6.pencil-outline"), "Rename label…", menu)
            act_ren.triggered.connect(lambda _c=False, b=bm: self.prompt_rename_bookmark(b))
            menu.addAction(act_ren)

            menu.addSeparator()
            act_del = Action(load_qta_icon("mdi6.delete-outline"), "Delete bookmark", menu)
            act_del.triggered.connect(lambda _c=False, bid=bm.id: self.bookmark_delete_requested.emit(bid))
            menu.addAction(act_del)
        elif isinstance(entry.item_obj, ReaderHighlight):
            hl = entry.item_obj
            act_jump = Action(load_qta_icon("mdi6.arrow-right-circle-outline"), "Jump to highlight", menu)
            act_jump.triggered.connect(lambda _c=False, h=hl: self.highlight_jump_requested.emit(h))
            menu.addAction(act_jump)

            color_menu = RoundMenu("Change color", menu)
            color_menu.setIcon(load_qta_icon("mdi6.palette-outline"))
            for col in HIGHLIGHT_COLORS:
                label = f"{col.title()} (current)" if col == hl.color else col.title()
                c_act = Action(dot_icon(HIGHLIGHT_COLOR_HEX[col]), label, color_menu)
                c_act.triggered.connect(
                    lambda _c=False, hid=hl.id, c=col: self.highlight_recolor_requested.emit(hid, c)
                )
                color_menu.addAction(c_act)
            menu.addMenu(color_menu)

            note_label = "Open linked note" if hl.note_id else "Add & link note…"
            act_note = Action(load_qta_icon("mdi6.note-plus-outline"), note_label, menu)
            act_note.triggered.connect(lambda _c=False, h=hl: self.highlight_link_note_requested.emit(h))
            menu.addAction(act_note)

            menu.addSeparator()
            act_del = Action(load_qta_icon("mdi6.delete-outline"), "Delete highlight", menu)
            act_del.triggered.connect(lambda _c=False, hid=hl.id: self.highlight_delete_requested.emit(hid))
            menu.addAction(act_del)
        elif isinstance(entry.item_obj, ReaderNote):
            note = entry.item_obj
            act_open = Action(load_qta_icon("mdi6.note-edit-outline"), "Open in Notes panel", menu)
            act_open.triggered.connect(lambda _c=False, n=note: self.note_open_requested.emit(n))
            menu.addAction(act_open)

            if note.unit_index >= 0:
                act_jump = Action(load_qta_icon("mdi6.arrow-right-circle-outline"), "Jump to passage", menu)
                act_jump.triggered.connect(lambda _c=False, n=note: self.note_jump_requested.emit(n))
                menu.addAction(act_jump)

            menu.addSeparator()
            act_del = Action(load_qta_icon("mdi6.delete-outline"), "Delete note", menu)
            act_del.triggered.connect(lambda _c=False, nid=note.id: self.note_delete_requested.emit(nid))
            menu.addAction(act_del)

        # RoundMenu.exec() is non-blocking; clean up only after it closes.
        menu.closedSignal.connect(menu.deleteLater)
        self._active_menu = menu
        menu.exec(global_pos)

    def prompt_rename_bookmark(self, bm: ReaderBookmark) -> None:
        dlg = _BookmarkLabelDialog(bm.label, self.window())
        if dlg.exec():
            self.bookmark_rename_requested.emit(bm.id, dlg.label_edit.text().strip())
        dlg.deleteLater()
