"""Categorized and filterable Marks sidebar (Bookmarks, Highlights, and Notes) for the Reader."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QContextMenuEvent, QMouseEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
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
    TransparentToolButton,
    TreeWidget,
)

from screen_translate.core.reader.models import (
    HIGHLIGHT_COLORS,
    ReaderBookmark,
    ReaderHighlight,
    ReaderNote,
    TOCEntry,
)
from screen_translate.ui.widgets import load_colored_qta_icon, load_qta_icon
from screen_translate.ui.widgets.reader_panels import dot_icon

HIGHLIGHT_COLOR_HEX: dict[str, str] = {
    "yellow": "#FACC15",
    "green": "#4ADE80",
    "blue": "#38BDF8",
    "pink": "#F472B6",
}


@dataclass(frozen=True, slots=True)
class MarkEntry:
    """Display/filter projection for a bookmark, highlight, or note row in MarksPanel."""

    kind: Literal["bookmark", "highlight", "note"]
    id: str
    unit_index: int
    sub_order: float
    sort_ts: str
    title: str
    subtitle: str
    tooltip: str
    search_blob: str
    group_key: str
    group_label: str
    color: str
    pane_tag: str  # "", "orig", "tr"
    item_obj: ReaderBookmark | ReaderHighlight | ReaderNote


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


class _MarkRowWidget(QWidget):
    """Compact Fluent row inside the categorized Marks tree with inline action button."""

    def __init__(
        self,
        entry: MarkEntry,
        on_activate: Callable[[MarkEntry], None],
        on_menu: Callable[[MarkEntry, QPoint], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.entry = entry
        self._on_activate = on_activate
        self._on_menu = on_menu
        self.setStyleSheet("background: transparent;")
        self.setToolTip(entry.tooltip)

        row = QHBoxLayout(self)
        row.setContentsMargins(2, 4, 2, 4)
        row.setSpacing(8)

        icon_lbl = QLabel(self)
        icon_lbl.setFixedSize(18, 18)
        icon_lbl.setStyleSheet("background: transparent;")
        icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if entry.kind == "bookmark":
            icon = load_colored_qta_icon("mdi6.bookmark", "#60A5FA")
        elif entry.kind == "highlight":
            icon = dot_icon(HIGHLIGHT_COLOR_HEX.get(entry.color, HIGHLIGHT_COLOR_HEX["yellow"]))
        else:
            icon = load_qta_icon("mdi6.note-text-outline")
        icon_lbl.setPixmap(icon.pixmap(16, 16))
        row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self.title_lbl = BodyLabel(entry.title, self)
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setStyleSheet("background: transparent;")
        self.title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(self.title_lbl)

        if entry.subtitle:
            self.meta_lbl = CaptionLabel(entry.subtitle, self)
            self.meta_lbl.setWordWrap(True)
            self.meta_lbl.setStyleSheet("background: transparent;")
            self.meta_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            text_col.addWidget(self.meta_lbl)
        else:
            self.meta_lbl = None
        row.addLayout(text_col, 1)

        self.more_btn = TransparentToolButton(load_qta_icon("mdi6.dots-horizontal"), self)
        self.more_btn.setFixedSize(26, 26)
        self.more_btn.setIconSize(QSize(15, 15))
        self.more_btn.setToolTip("Mark actions…")
        self.more_btn.setAccessibleName(f"Actions for {entry.title}")
        self.more_btn.clicked.connect(
            lambda _c=False: self._on_menu(
                self.entry, self.more_btn.mapToGlobal(QPoint(0, self.more_btn.height()))
            )
        )
        row.addWidget(self.more_btn, 0, Qt.AlignmentFlag.AlignTop)

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            if not self.more_btn.geometry().contains(event.position().toPoint()):
                self._on_activate(self.entry)
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent | None) -> None:
        if event is not None:
            self._on_menu(self.entry, event.globalPos())
            event.accept()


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

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText("Search marks, quotes, notes…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("Search marks")
        self.search_edit.textChanged.connect(lambda _t: self._rebuild_tree())
        root.addWidget(self.search_edit)

        cat_host = QWidget(self)
        cat_host.setStyleSheet("background: transparent;")
        cat_flow = FlowLayout(cat_host, needAni=False)
        cat_flow.setContentsMargins(0, 0, 0, 0)
        cat_flow.setHorizontalSpacing(4)
        cat_flow.setVerticalSpacing(4)
        self._cat_group = QButtonGroup(self)
        self._cat_group.setExclusive(True)
        self.cat_buttons: dict[str, PillPushButton] = {}
        for key, label in (
            ("all", "All"),
            ("bookmarks", "Bookmarks"),
            ("highlights", "Highlights"),
            ("notes", "Notes"),
        ):
            btn = PillPushButton(cat_host)
            btn.setText(f"{label} (0)")
            btn.setCheckable(True)
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _c=False, k=key: self._set_category(k))
            self._cat_group.addButton(btn)
            cat_flow.addWidget(btn)
            self.cat_buttons[key] = btn
        self.cat_buttons["all"].setChecked(True)
        root.addWidget(cat_host)

        self.hl_filter_row = QWidget(self)
        self.hl_filter_row.setStyleSheet("background: transparent;")
        hl_flow = FlowLayout(self.hl_filter_row, needAni=False)
        hl_flow.setContentsMargins(0, 0, 0, 0)
        hl_flow.setHorizontalSpacing(4)
        hl_flow.setVerticalSpacing(4)
        self._color_group = QButtonGroup(self)
        self._color_group.setExclusive(True)
        self.color_buttons: dict[str, PillPushButton] = {}
        all_col = PillPushButton(self.hl_filter_row)
        all_col.setText("All colors")
        all_col.setCheckable(True)
        all_col.setChecked(True)
        all_col.setFixedHeight(24)
        all_col.clicked.connect(lambda _c=False: self._set_color_filter(""))
        self._color_group.addButton(all_col)
        hl_flow.addWidget(all_col)
        self.color_buttons[""] = all_col

        for color in HIGHLIGHT_COLORS:
            cb = PillPushButton(self.hl_filter_row)
            cb.setText(color.title())
            cb.setIcon(dot_icon(HIGHLIGHT_COLOR_HEX[color]))
            cb.setCheckable(True)
            cb.setFixedHeight(24)
            cb.clicked.connect(lambda _c=False, col=color: self._set_color_filter(col))
            self._color_group.addButton(cb)
            hl_flow.addWidget(cb)
            self.color_buttons[color] = cb

        self.pane_combo = ComboBox(self.hl_filter_row)
        self.pane_combo.addItem("All panes", userData="all")
        self.pane_combo.addItem("Original", userData="orig")
        self.pane_combo.addItem("Translated (all)", userData="tr")
        self.pane_combo.setFixedHeight(26)
        self.pane_combo.setToolTip("Filter highlights by pane or language")
        self.pane_combo.setAccessibleName("Highlight pane filter")
        self.pane_combo.currentIndexChanged.connect(lambda _i: self._on_pane_changed())
        hl_flow.addWidget(self.pane_combo)
        root.addWidget(self.hl_filter_row)

        sort_row = QHBoxLayout()
        sort_row.setContentsMargins(0, 0, 0, 0)
        sort_row.setSpacing(6)
        sort_lbl = CaptionLabel("Sort:", self)
        sort_row.addWidget(sort_lbl)
        self.sort_combo = ComboBox(self)
        self.sort_combo.addItem("Position", userData="position")
        self.sort_combo.addItem("Newest first", userData="newest")
        self.sort_combo.setFixedHeight(26)
        self.sort_combo.setAccessibleName("Sort marks")
        self.sort_combo.currentIndexChanged.connect(lambda _i: self._on_sort_changed())
        sort_row.addWidget(self.sort_combo, 1)

        self.export_btn = TransparentToolButton(load_qta_icon("mdi6.export-variant"), self)
        self.export_btn.setFixedSize(28, 26)
        self.export_btn.setToolTip("Export filtered marks…")
        self.export_btn.setAccessibleName("Export filtered marks")
        self.export_btn.clicked.connect(self.export_requested.emit)
        sort_row.addWidget(self.export_btn)
        root.addLayout(sort_row)

        self.tree_stack = QStackedWidget(self)
        self.tree_stack.setStyleSheet("background: transparent;")

        self.tree = TreeWidget(self.tree_stack)
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(12)
        self.tree.setAnimated(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setStyleSheet("QTreeWidget { background: transparent; border: none; }")
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        self.tree.itemClicked.connect(self._on_tree_item_clicked)
        self.tree.itemActivated.connect(self._on_tree_item_clicked)
        self.tree.itemExpanded.connect(self._on_group_expanded)
        self.tree.itemCollapsed.connect(self._on_group_collapsed)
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
        self._rebuild_tree()

    def _on_pane_changed(self) -> None:
        self._pane_filter = str(self.pane_combo.currentData() or "all")
        self._rebuild_tree()

    def _on_sort_changed(self) -> None:
        self._sort_mode = str(self.sort_combo.currentData() or "position")
        self._rebuild_tree()

    def _update_hl_filter_visibility(self) -> None:
        self.hl_filter_row.setVisible(self._category in {"all", "highlights"})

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
            title = bm.label.strip() or f"Bookmark · {loc}"
            bm_parts = [loc, pct] if bm.label.strip() else [pct]
            if bm.created_at:
                bm_parts.append(bm.created_at[:10])
            subtitle = " · ".join(bm_parts)
            entries.append(
                MarkEntry(
                    kind="bookmark",
                    id=bm.id,
                    unit_index=bm.unit_index,
                    sub_order=bm.scroll_ratio,
                    sort_ts=bm.created_at,
                    title=title,
                    subtitle=subtitle,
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
            if len(snippet) > 90:
                snippet = snippet[:89].rstrip() + "…"
            if hl.target_lang == "":
                pane_tag = "orig"
                pane_name = "Original"
            elif hl.target_lang == "*":
                pane_tag = ""
                pane_name = "Saved"
            else:
                pane_tag = "tr"
                pane_name = f"Translated ({hl.target_lang})"
            parts = [hl.color.title(), pane_name]
            if hl.note_id and hl.note_id in note_by_id:
                linked = note_by_id[hl.note_id]
                parts.append(f"Note: {linked.title or 'Note'}")
            if hl.created_at:
                parts.append(hl.created_at[:10])
            entries.append(
                MarkEntry(
                    kind="highlight",
                    id=hl.id,
                    unit_index=hl.unit_index,
                    sub_order=max(0.0, float(hl.start_offset)) / 1_000_000.0,
                    sort_ts=hl.created_at,
                    title=snippet or "(Empty highlight)",
                    subtitle=" · ".join(parts),
                    tooltip=f"[{hl.color.title()}] {hl.selected_text}",
                    search_blob=f"{hl.selected_text} {hl.color} {pane_name} {glabel}".lower(),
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
            if len(body_preview) > 85:
                body_preview = body_preview[:84].rstrip() + "…"
            title = note.title.strip() or ("Book Note" if note.unit_index < 0 else glabel)
            quote_preview = " ".join(note.quote_text.split())
            note_summary = body_preview or (f'"{quote_preview[:70]}"' if quote_preview else "Empty note")
            note_date = (note.updated_at or note.created_at)[:10]
            subtitle = f"{note_summary} · {note_date}" if note_date else note_summary
            entries.append(
                MarkEntry(
                    kind="note",
                    id=note.id,
                    unit_index=note.unit_index,
                    sub_order=0.0,
                    sort_ts=note.updated_at or note.created_at,
                    title=title,
                    subtitle=subtitle,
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

        # Category counts always reflect non-category search/pane/color filters so users can switch tabs cleanly.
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
            g_item.setData(0, Qt.ItemDataRole.UserRole, ("group", gkey))
            g_item.setToolTip(0, glabel)
            f = g_item.font(0)
            f.setBold(True)
            g_item.setFont(0, f)

            for entry in items:
                c_item = QTreeWidgetItem(g_item)
                c_item.setData(0, Qt.ItemDataRole.UserRole, (entry.kind, entry.id))
                c_item.setData(0, Qt.ItemDataRole.UserRole + 1, entry.title)
                c_item.setToolTip(0, entry.tooltip)
                row_w = _MarkRowWidget(entry, self._activate_entry, self._open_entry_menu, self.tree)
                hint = row_w.sizeHint()
                c_item.setSizeHint(0, QSize(max(120, hint.width()), max(40, hint.height() + 4)))
                self.tree.setItemWidget(c_item, 0, row_w)

            g_item.setExpanded(gkey not in self._collapsed_groups)

        self.tree.blockSignals(False)
        self.tree_stack.setCurrentWidget(self.tree)

    def _on_group_expanded(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "group":
            self._collapsed_groups.discard(str(data[1]))

    def _on_group_collapsed(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "group":
            self._collapsed_groups.add(str(data[1]))

    def _entry_for_tree_item(self, item: QTreeWidgetItem | None) -> MarkEntry | None:
        if item is None:
            return None
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2 and data[0] != "group":
            return self._entries_by_id.get((str(data[0]), str(data[1])))
        return None

    def _on_tree_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "group":
            item.setExpanded(not item.isExpanded())
            return
        if entry := self._entry_for_tree_item(item):
            self._activate_entry(entry)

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
            self._open_entry_menu(entry, self.tree.viewport().mapToGlobal(pos))

    def _open_entry_menu(self, entry: MarkEntry, global_pos: QPoint) -> None:
        menu = RoundMenu(parent=self)
        if isinstance(entry.item_obj, ReaderBookmark):
            bm = entry.item_obj
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.arrow-right-circle-outline"),
                    "Jump to bookmark",
                    menu,
                    triggered=lambda _c=False, b=bm: self.bookmark_jump_requested.emit(b),
                )
            )
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.pencil-outline"),
                    "Rename label…",
                    menu,
                    triggered=lambda _c=False, b=bm: self.prompt_rename_bookmark(b),
                )
            )
            menu.addSeparator()
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.delete-outline"),
                    "Delete bookmark",
                    menu,
                    triggered=lambda _c=False, bid=bm.id: self.bookmark_delete_requested.emit(bid),
                )
            )
        elif isinstance(entry.item_obj, ReaderHighlight):
            hl = entry.item_obj
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.arrow-right-circle-outline"),
                    "Jump to highlight",
                    menu,
                    triggered=lambda _c=False, h=hl: self.highlight_jump_requested.emit(h),
                )
            )
            color_menu = RoundMenu("Change color", menu)
            color_menu.setIcon(load_qta_icon("mdi6.palette-outline"))
            for col in HIGHLIGHT_COLORS:
                label = f"{col.title()} (current)" if col == hl.color else col.title()
                color_menu.addAction(
                    Action(
                        dot_icon(HIGHLIGHT_COLOR_HEX[col]),
                        label,
                        color_menu,
                        triggered=lambda _c=False, hid=hl.id, c=col: self.highlight_recolor_requested.emit(hid, c),
                    )
                )
            menu.addMenu(color_menu)
            note_action_label = "Open linked note" if hl.note_id else "Add & link note…"
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.note-plus-outline"),
                    note_action_label,
                    menu,
                    triggered=lambda _c=False, h=hl: self.highlight_link_note_requested.emit(h),
                )
            )
            menu.addSeparator()
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.delete-outline"),
                    "Delete highlight",
                    menu,
                    triggered=lambda _c=False, hid=hl.id: self.highlight_delete_requested.emit(hid),
                )
            )
        elif isinstance(entry.item_obj, ReaderNote):
            note = entry.item_obj
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.note-edit-outline"),
                    "Open in Notes panel",
                    menu,
                    triggered=lambda _c=False, n=note: self.note_open_requested.emit(n),
                )
            )
            if note.unit_index >= 0:
                menu.addAction(
                    Action(
                        load_qta_icon("mdi6.arrow-right-circle-outline"),
                        "Jump to passage",
                        menu,
                        triggered=lambda _c=False, n=note: self.note_jump_requested.emit(n),
                    )
                )
            menu.addSeparator()
            menu.addAction(
                Action(
                    load_qta_icon("mdi6.delete-outline"),
                    "Delete note",
                    menu,
                    triggered=lambda _c=False, nid=note.id: self.note_delete_requested.emit(nid),
                )
            )
        menu.exec(global_pos)
        menu.deleteLater()

    def prompt_rename_bookmark(self, bm: ReaderBookmark) -> None:
        dlg = _BookmarkLabelDialog(bm.label, self.window())
        if dlg.exec():
            self.bookmark_rename_requested.emit(bm.id, dlg.label_edit.text().strip())
        dlg.deleteLater()
