"""Reusable icon picker button and dialog supporting all MDI6 icons and custom image files."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import qtawesome as qta
from PyQt6.QtCore import QSize, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import LineEdit, PushButton, ToolButton

from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets.icons import load_qta_icon
from screen_translate.ui.widgets.smooth_scroll import attach_wheel_scroller

MDI_LIBRARY_URL = "https://pictogrammers.com/library/mdi/"
_MAX_SEARCH_RESULTS = 120

CURATED_ICONS: tuple[tuple[str, str], ...] = (
    ("mdi6.crop", "Crop / Snip"),
    ("mdi6.crop-free", "Crop Free"),
    ("mdi6.selection-drag", "Selection Drag"),
    ("mdi6.select-drag", "Select Drag"),
    ("mdi6.select-all", "Select All"),
    ("mdi6.focus-field", "Focus Region"),
    ("mdi6.translate", "Translate"),
    ("mdi6.google-translate", "Google Translate"),
    ("mdi6.google-lens", "Lens Overlay"),
    ("mdi6.text-recognition", "OCR Text"),
    ("mdi6.ocr", "OCR"),
    ("mdi6.clipboard-text-outline", "Grab Result"),
    ("mdi6.clipboard-check-outline", "Clipboard Check"),
    ("mdi6.clipboard-arrow-down-outline", "Clipboard Grab"),
    ("mdi6.clipboard-edit-outline", "Clipboard Edit"),
    ("mdi6.content-copy", "Copy"),
    ("mdi6.content-paste", "Paste"),
    ("mdi6.content-cut", "Cut"),
    ("mdi6.content-save-outline", "Save"),
    ("mdi6.content-save-all-outline", "Save All"),
    ("mdi6.camera-outline", "Capture Window"),
    ("mdi6.camera-iris", "Camera"),
    ("mdi6.monitor", "Screen"),
    ("mdi6.monitor-screenshot", "Screenshot"),
    ("mdi6.monitor-eye", "Monitor View"),
    ("mdi6.monitor-multiple", "Multi-Monitor"),
    ("mdi6.application-outline", "Window"),
    ("mdi6.window-restore", "Restore Window"),
    ("mdi6.window-maximize", "Maximize"),
    ("mdi6.window-minimize", "Minimize"),
    ("mdi6.dock-window", "Dock Window"),
    ("mdi6.eye-outline", "Show / View"),
    ("mdi6.eye-off-outline", "Hide"),
    ("mdi6.pin-outline", "Pin"),
    ("mdi6.pin-off-outline", "Unpin"),
    ("mdi6.layers-outline", "Overlay Layers"),
    ("mdi6.keyboard-outline", "Hotkey"),
    ("mdi6.cog-outline", "Task Settings"),
    ("mdi6.tune-variant", "Tune"),
    ("mdi6.wrench-outline", "Wrench"),
    ("mdi6.tools", "Tools"),
    ("mdi6.lightning-bolt-outline", "Quick Action"),
    ("mdi6.flash-outline", "Flash"),
    ("mdi6.rocket-launch-outline", "Launch"),
    ("mdi6.auto-fix", "Auto Fix"),
    ("mdi6.magic-staff", "Magic"),
    ("mdi6.star-outline", "Favorite"),
    ("mdi6.heart-outline", "Heart"),
    ("mdi6.bookmark-outline", "Bookmark"),
    ("mdi6.flag-outline", "Flag"),
    ("mdi6.tag-outline", "Tag"),
    ("mdi6.magnify", "Inspect / Search"),
    ("mdi6.magnify-plus-outline", "Zoom In"),
    ("mdi6.magnify-scan", "Scan"),
    ("mdi6.qrcode-scan", "Scan Frame"),
    ("mdi6.barcode-scan", "Barcode Scan"),
    ("mdi6.image-outline", "Image"),
    ("mdi6.image-edit-outline", "Edit Image"),
    ("mdi6.image-search-outline", "Search Image"),
    ("mdi6.image-text", "Image Text"),
    ("mdi6.palette-outline", "Colors"),
    ("mdi6.file-document-outline", "Document"),
    ("mdi6.file-export-outline", "Export"),
    ("mdi6.file-image-outline", "Image File"),
    ("mdi6.folder-open-outline", "Open Folder"),
    ("mdi6.download-outline", "Download"),
    ("mdi6.format-text", "Text"),
    ("mdi6.format-letter-case", "Letter Case"),
    ("mdi6.alphabetical", "Alphabetical"),
    ("mdi6.ideogram-cjk", "CJK Language"),
    ("mdi6.syllabary-hiragana", "Japanese"),
    ("mdi6.swap-horizontal", "Swap"),
    ("mdi6.swap-vertical", "Swap Vertical"),
    ("mdi6.refresh", "Refresh"),
    ("mdi6.sync", "Sync"),
    ("mdi6.history", "History"),
    ("mdi6.play-outline", "Run"),
    ("mdi6.pause", "Pause"),
    ("mdi6.stop", "Stop"),
    ("mdi6.check", "Confirm"),
    ("mdi6.close", "Cancel / Close"),
    ("mdi6.robot-outline", "AI / Bot"),
    ("mdi6.brain", "Neural / AI"),
    ("mdi6.cloud-outline", "Cloud"),
    ("mdi6.web", "Web"),
    ("mdi6.earth", "Globe"),
    ("mdi6.bell-outline", "Alert"),
    ("mdi6.volume-high", "Audio"),
    ("mdi6.microphone-outline", "Microphone"),
    ("mdi6.chat-outline", "Chat"),
    ("mdi6.comment-text-outline", "Comment"),
    ("mdi6.arrow-up", "Up"),
    ("mdi6.arrow-down", "Down"),
    ("mdi6.arrow-left", "Left"),
    ("mdi6.arrow-right", "Right"),
    ("mdi6.open-in-new", "Open External"),
)


@lru_cache(maxsize=1)
def available_mdi6_icon_names() -> tuple[str, ...]:
    """Return all Material Design Icons v6 names bundled in qtawesome."""
    try:
        charmap = qta._instance().charmap.get("mdi6", {})
        return tuple(sorted(str(name) for name in charmap))
    except Exception:
        return tuple(name.removeprefix("mdi6.") for name, _lbl in CURATED_ICONS)


class IconPickerDialog(QDialog):
    """Dialog for picking any bundled MDI6 icon, browsing on the web, or selecting a custom image."""

    def __init__(
        self,
        current_icon: str,
        default_icon: str = "mdi6.crop",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose Icon")
        self.resize(540, 480)
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        self._selected_icon = current_icon or default_icon
        self._default_icon = default_icon
        self._all_mdi6 = available_mdi6_icon_names()

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._rebuild_grid)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        self._search = LineEdit(self)
        self._search.setPlaceholderText(
            f"Search all {len(self._all_mdi6):,} MDI6 icons (e.g. camera, robot, translate) or paste mdi6.name…"
        )
        self._search.textChanged.connect(lambda _t: self._search_timer.start())
        top_row.addWidget(self._search, 1)

        self._btn_web = PushButton("Browse all on Web", self)
        self._btn_web.setIcon(load_qta_icon("mdi6.open-in-new"))
        self._btn_web.setToolTip(f"Open the full Material Design Icons catalog ({MDI_LIBRARY_URL})")
        self._btn_web.clicked.connect(self._open_web_catalog)
        top_row.addWidget(self._btn_web)
        layout.addLayout(top_row)

        self._count_label = QLabel(self)
        layout.addWidget(self._count_label)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        attach_wheel_scroller(self._scroll)
        self._host = QWidget(self._scroll)
        self._grid = QGridLayout(self._host)
        self._grid.setContentsMargins(6, 6, 6, 6)
        self._grid.setSpacing(6)
        self._scroll.setWidget(self._host)
        layout.addWidget(self._scroll, 1)

        self._current_label = QLabel(self._format_icon_label(self._selected_icon), self)
        self._current_label.setWordWrap(True)
        layout.addWidget(self._current_label)

        footer = QHBoxLayout()
        btn_browse = PushButton("Browse image…", self)
        btn_browse.clicked.connect(self._browse_file)
        btn_default = PushButton("Default", self)
        btn_default.clicked.connect(lambda: self._pick(self._default_icon))
        btn_cancel = PushButton("Cancel", self)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_browse)
        footer.addWidget(btn_default)
        footer.addStretch(1)
        footer.addWidget(btn_cancel)
        layout.addLayout(footer)

        self._rebuild_grid()

    def selected_icon(self) -> str:
        return self._selected_icon

    @staticmethod
    def _format_icon_label(icon_name: str) -> str:
        path = Path(icon_name)
        if path.is_file():
            return f"Custom file: {path.name}"
        return f"Current icon: {icon_name}"

    def _clear_grid(self) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

    def _rebuild_grid(self) -> None:
        self._clear_grid()
        query = self._search.text().strip().lower()
        normalized_query = query.removeprefix("mdi6.").removeprefix("mdi:")

        entries: list[tuple[str, str]]
        total_matches: int
        if not normalized_query:
            entries = list(CURATED_ICONS)
            total_matches = len(entries)
            self._count_label.setText(
                f"Showing {len(entries)} curated icons · {len(self._all_mdi6):,} MDI6 icons available via search"
            )
        else:
            # Rank curated matches first, then search the full 7,300+ MDI6 catalog
            seen: set[str] = set()
            matched: list[tuple[str, str]] = []
            for full_name, label in CURATED_ICONS:
                short = full_name.removeprefix("mdi6.")
                if normalized_query in short or normalized_query in label.lower():
                    matched.append((full_name, label))
                    seen.add(short)
            for short in self._all_mdi6:
                if short in seen:
                    continue
                if normalized_query in short:
                    matched.append((f"mdi6.{short}", short.replace("-", " ").title()))
            total_matches = len(matched)
            entries = matched[:_MAX_SEARCH_RESULTS]
            if total_matches == 0:
                self._count_label.setText(
                    f"No MDI6 icons matched '{query}' (out of {len(self._all_mdi6):,} icons)."
                )
            elif total_matches > len(entries):
                self._count_label.setText(
                    f"Showing first {len(entries)} of {total_matches:,} matches (out of {len(self._all_mdi6):,} MDI6 icons) — refine search to narrow."
                )
            else:
                self._count_label.setText(
                    f"Showing {total_matches} match(es) out of {len(self._all_mdi6):,} MDI6 icons."
                )

        cols = 8
        for idx, (icon_name, label) in enumerate(entries):
            btn = ToolButton(load_qta_icon(icon_name), self._host)
            btn.setFixedSize(48, 48)
            btn.setIconSize(QSize(22, 22))
            btn.setToolTip(f"{label}\n{icon_name}")
            btn.setCheckable(True)
            btn.setChecked(icon_name == self._selected_icon)
            btn.clicked.connect(lambda _checked=False, name=icon_name: self._pick(name))
            self._grid.addWidget(btn, idx // cols, idx % cols)

    def closeEvent(self, event: object) -> None:  # type: ignore[override]
        self._search_timer.stop()
        super().closeEvent(event)  # type: ignore[arg-type]

    def _open_web_catalog(self) -> None:
        QDesktopServices.openUrl(QUrl(MDI_LIBRARY_URL))

    def _pick(self, icon_name: str) -> None:
        self._selected_icon = icon_name
        self.accept()

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Custom Icon",
            "",
            "Images (*.png *.svg *.ico *.jpg *.jpeg *.webp)",
        )
        if path:
            self._pick(path)


class IconPickerButton(PushButton):
    """Labeled button displaying an icon preview that opens IconPickerDialog when clicked."""

    icon_changed = pyqtSignal(str)

    def __init__(
        self,
        icon_name: str = "mdi6.crop",
        *,
        default_icon: str = "mdi6.crop",
        show_label: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name or default_icon
        self._default_icon = default_icon
        self._show_label = show_label
        self.setIconSize(QSize(18, 18))
        self.clicked.connect(self._open_picker)
        self._refresh_display()

    def icon_name(self) -> str:
        return self._icon_name

    def set_icon_name(self, icon_name: str) -> None:
        self._icon_name = icon_name or self._default_icon
        self._refresh_display()

    def set_default_icon(self, default_icon: str) -> None:
        self._default_icon = default_icon
        self._refresh_display()

    def _refresh_display(self) -> None:
        self.setIcon(load_qta_icon(self._icon_name, fallback=self._default_icon))
        if self._show_label:
            path = Path(self._icon_name)
            text = path.name if path.is_file() else self._icon_name.removeprefix("mdi6.")
            self.setText(text)
        else:
            self.setText("")
        self.setToolTip(f"Icon: {self._icon_name} (click to customize)")

    def _open_picker(self) -> None:
        dlg = IconPickerDialog(self._icon_name, self._default_icon, self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            chosen = dlg.selected_icon()
            if chosen != self._icon_name:
                self._icon_name = chosen
                self._refresh_display()
                self.icon_changed.emit(chosen)


class IconPickerToolButton(ToolButton):
    """Compact centered icon button for table cells that opens IconPickerDialog."""

    icon_changed = pyqtSignal(str)

    def __init__(
        self,
        icon_name: str = "mdi6.crop",
        *,
        default_icon: str = "mdi6.crop",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name or default_icon
        self._default_icon = default_icon
        self.setFixedSize(34, 34)
        self.setIconSize(QSize(18, 18))
        self.clicked.connect(self._open_picker)
        self._refresh_display()

    def icon_name(self) -> str:
        return self._icon_name

    def set_icon_name(self, icon_name: str) -> None:
        self._icon_name = icon_name or self._default_icon
        self._refresh_display()

    def set_default_icon(self, default_icon: str) -> None:
        self._default_icon = default_icon
        self._refresh_display()

    def _refresh_display(self) -> None:
        self.setIcon(load_qta_icon(self._icon_name, fallback=self._default_icon))
        self.setToolTip(f"Icon: {self._icon_name} (click to customize)")

    def _open_picker(self) -> None:
        dlg = IconPickerDialog(self._icon_name, self._default_icon, self)
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            chosen = dlg.selected_icon()
            if chosen != self._icon_name:
                self._icon_name = chosen
                self._refresh_display()
                self.icon_changed.emit(chosen)
