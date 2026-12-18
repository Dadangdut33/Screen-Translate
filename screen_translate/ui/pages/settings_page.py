"""Settings page - every widget writes immediately via QSettings."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from screen_translate.ui.pages.settings import (
    build_appearance_page,
    build_backup_page,
    build_capture_page,
    build_capture_toolbar_page,
    build_dictionary_page,
    build_general_page,
    build_hotkeys_page,
    build_monitor_debug_page,
    build_ocr_overrides_page,
    build_ocr_page,
    build_performance_page,
    build_proxy_page,
    build_snip_menu_page,
    build_sound_page,
    build_storage_page,
    build_translation_page,
)
from screen_translate.ui.pages.settings.common import CurrentPageStackedWidget, configure_form_layout
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets.settings_navigation import (
    _NAV_CATEGORY_ROLE,
    _NAV_CATEGORY_TITLE_ROLE,
    _NAV_PAGE_INDEX_ROLE,
    SettingsNavigation,
)

if TYPE_CHECKING:
    from typing import Any

    from qfluentwidgets import BodyLabel, CheckBox, ComboBox, LineEdit, SegmentedWidget, TableWidget

    from screen_translate.ui.controller import AppController
    from screen_translate.ui.pages.settings.ocr_overrides import _OverrideDelegate, _OverrideLoader

logger = logging.getLogger(__name__)


_SETTINGS_NAV_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Core", ("General", "Appearance", "Sound")),
    ("Capture & OCR", ("Capture", "OCR", "OCR Key Override")),
    ("Translation & Lookup", ("Translation", "Dictionary")),
    ("Network", ("Proxy",)),
    ("Shortcuts & Menus", ("Hotkeys", "Quick Menu", "Capture Toolbar")),
    ("Data & Diagnostics", ("Performance", "Storage", "Backup & Import", "Monitor Debug")),
)

_SETTINGS_NAV_ICONS: dict[str, str] = {
    "General": "mdi6.cog-outline",
    "Capture": "mdi6.camera-outline",
    "OCR": "mdi6.text-recognition",
    "OCR Key Override": "mdi6.key-variant",
    "Translation": "mdi6.translate",
    "Proxy": "mdi6.server-network",
    "Dictionary": "mdi6.book-open-variant",
    "Hotkeys": "mdi6.keyboard-outline",
    "Quick Menu": "mdi6.menu",
    "Capture Toolbar": "mdi6.dock-top",
    "Sound": "mdi6.volume-high",
    "Appearance": "mdi6.palette-outline",
    "Performance": "mdi6.speedometer",
    "Storage": "mdi6.harddisk",
    "Backup & Import": "mdi6.database-export-outline",
    "Monitor Debug": "mdi6.monitor-dashboard",
}


class SettingsPage(SettingsNavigation):
    """Embedded settings page that persists changes immediately."""

    # Created by the OCR section builders; declared here for their shared typed interface.
    _ocr_sections: SegmentedWidget
    _ocr_stack: CurrentPageStackedWidget
    _cb_ocr_backend: ComboBox
    _override_ocr_engine: str
    _override_ocr_sections: SegmentedWidget
    _tbl_ocr_overrides: TableWidget
    _cb_override_backend: ComboBox
    _le_ocr_override_search: LineEdit
    _chk_show_incompatible: CheckBox
    _override_status: BodyLabel
    _override_delegate: _OverrideDelegate
    _override_loader: _OverrideLoader

    if TYPE_CHECKING:
        def __getattr__(self, name: str) -> Any: ...

    def __init__(
        self, controller: AppController, parent: QWidget | None = None
    ) -> None:
        """Create the settings page.

        Args:
            controller: Application controller.
            parent: Optional Qt parent for the embedded widget.
        """
        super().__init__(controller.settings, _SETTINGS_NAV_ICONS, "settings_sidebar_mode", parent)
        self.controller = controller
        self._lazy_page_builders: dict[int, Callable[[], QWidget]] = {}
        self._lazy_page_labels: dict[int, str] = {}

        self.setWindowTitle("Settings")
        self.setObjectName("SettingsPage")
        StyleSheet.SETTINGS_DIALOG.apply(self)
        self._build_ui()

    # ------------------------------------------------------------------

    def open_page(self, label: str) -> None:
        """Select a settings subpage by sidebar label."""
        if self._nav_list is None:
            return
        for row in range(self._nav_list.count()):
            item = self._nav_list.item(row)
            if item is None or bool(item.data(_NAV_CATEGORY_ROLE)):
                continue
            if item.data(Qt.ItemDataRole.UserRole) == label or item.text() == label:
                self._nav_list.setCurrentRow(row)
                break

    def open_ocr_setup(self, engine: str) -> None:
        """Open setup without activating an engine that is still being installed."""
        from screen_translate.core.ocr.catalog import OCR_ENGINES

        self.open_page("OCR")
        if engine in OCR_ENGINES:
            idx = OCR_ENGINES.index(engine)
            self._ocr_sections.setCurrentItem(engine)
            if hasattr(self, "_select_ocr_tab"):
                self._select_ocr_tab(idx)
            else:
                self._ocr_stack.setCurrentIndex(idx)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        content_row = QHBoxLayout()  # content
        content_row.setContentsMargins(0, 0, 0, 0)
        content_row.setSpacing(12)

        self._pages = CurrentPageStackedWidget()
        self._pages.setContentsMargins(0, 0, 0, 0)
        self._pages.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._pages.setMinimumWidth(0)
        page_builders: dict[str, QWidget | Callable[[], QWidget]] = {
            "General": build_general_page(self),
            "Capture": lambda: build_capture_page(self),
            "OCR": lambda: build_ocr_page(self),
            "OCR Key Override": build_ocr_overrides_page(self),
            "Translation": lambda: build_translation_page(self),
            "Proxy": lambda: build_proxy_page(self),
            "Dictionary": build_dictionary_page(self),
            "Hotkeys": lambda: build_hotkeys_page(self),
            "Quick Menu": lambda: build_snip_menu_page(self),
            "Capture Toolbar": lambda: build_capture_toolbar_page(self),
            "Sound": lambda: build_sound_page(self),
            "Appearance": lambda: build_appearance_page(self),
            "Performance": lambda: build_performance_page(self),
            "Storage": lambda: build_storage_page(self),
            "Backup & Import": lambda: build_backup_page(self),
            "Monitor Debug": lambda: build_monitor_debug_page(self),
        }

        for cat_idx, (category_title, labels) in enumerate(_SETTINGS_NAV_GROUPS):
            cat_item = QListWidgetItem(category_title)
            cat_item.setFlags(Qt.ItemFlag.NoItemFlags)
            cat_item.setData(Qt.ItemDataRole.UserRole, "")
            cat_item.setData(_NAV_CATEGORY_ROLE, True)
            cat_item.setData(_NAV_PAGE_INDEX_ROLE, -1)
            cat_item.setData(_NAV_CATEGORY_TITLE_ROLE, category_title)
            cat_item.setSizeHint(QSize(0, 28 if cat_idx > 0 else 22))
            self._nav_list.addItem(cat_item)

            for label in labels:
                page_or_builder = page_builders[label]
                if callable(page_or_builder):
                    page = self._create_lazy_placeholder_page(label)
                    page_index = self._pages.count()
                    self._lazy_page_builders[page_index] = page_or_builder
                    self._lazy_page_labels[page_index] = label
                else:
                    page = page_or_builder
                    self._prepare_settings_subpage(page)
                    page_index = self._pages.count()
                self._pages.addWidget(page)
                item = QListWidgetItem(self._nav_icon(label), label)
                item.setToolTip(label)
                item.setData(Qt.ItemDataRole.UserRole, label)
                item.setData(_NAV_CATEGORY_ROLE, False)
                item.setData(_NAV_PAGE_INDEX_ROLE, page_index)
                item.setSizeHint(QSize(0, 38))
                self._nav_list.addItem(item)

        self._nav_list.currentRowChanged.connect(self._on_nav_row_changed)
        self.open_page("General")

        content_row.addWidget(self._nav_panel)
        content_row.addWidget(self._pages, 1)
        layout.addLayout(content_row, 1)
        self._update_responsive_nav()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _prepare_settings_subpage(self, page: QWidget) -> QWidget:
        """Apply consistent sizing/layout rules to a settings subpage."""
        page_layout = page.layout()
        if page_layout is not None:
            page_layout.setContentsMargins(0, 0, 0, 0)
            page_layout.setSpacing(12)
        page.setMinimumWidth(0)
        page.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        return page

    def _create_lazy_placeholder_page(self, label: str) -> QWidget:
        """Create a lightweight placeholder for an expensive settings subpage."""
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        hint = QWidget(page)
        hint_layout = QVBoxLayout(hint)
        hint_layout.setContentsMargins(12, 12, 12, 12)
        hint_layout.setSpacing(6)
        title = QLabel(label, hint)
        title.setObjectName("LazySettingsTitle")
        body = QLabel(
            "This section will be prepared when you open it.",
            hint,
        )
        body.setWordWrap(True)
        hint_layout.addWidget(title)
        hint_layout.addWidget(body)
        layout.addWidget(hint)
        layout.addStretch(1)
        return self._prepare_settings_subpage(page)

    def _on_nav_row_changed(self, row: int) -> None:
        """Switch page and lazily build expensive sections on first open."""
        if row < 0 or self._nav_list is None:
            return
        item = self._nav_list.item(row)
        if item is None or bool(item.data(_NAV_CATEGORY_ROLE)):
            return
        raw_page_idx = item.data(_NAV_PAGE_INDEX_ROLE)
        if raw_page_idx is None:
            return
        page_index = int(raw_page_idx)
        if page_index < 0:
            return
        self._ensure_page_built(page_index)
        self._pages.setCurrentIndex(page_index)
        self._sync_scroll_geometry()
        if item.data(Qt.ItemDataRole.UserRole) == "OCR Key Override" and hasattr(self, "_override_loader"):
            self._override_loader.refresh_if_dirty()

    def _sync_scroll_geometry(self) -> None:
        """Ensure the outer scroll area fits only the currently selected settings page."""
        if hasattr(self, "_pages"):
            self._pages.updateGeometry()
        self.updateGeometry()
        parent = self.parentWidget()
        while parent is not None:
            parent.updateGeometry()
            if parent.objectName() == "ContentScrollContainer":
                break
            parent = parent.parentWidget()

    def _ensure_page_built(self, row: int) -> None:
        """Build a lazy settings subpage if it has not been created yet."""
        builder = self._lazy_page_builders.get(row)
        if builder is None:
            return
        placeholder = self._pages.widget(row)
        try:
            built_page = self._prepare_settings_subpage(builder())
        except Exception:
            logger.exception(
                "Failed to build lazy settings page: %s",
                self._lazy_page_labels.get(row, row),
            )
            return
        self._pages.removeWidget(placeholder)
        if placeholder is not None:
            placeholder.deleteLater()
        self._pages.insertWidget(row, built_page)
        del self._lazy_page_builders[row]
        self._lazy_page_labels.pop(row, None)

    def _group_form(self, title: str) -> tuple[QGroupBox, QFormLayout]:
        """Create a titled group box with a ready-to-use form layout."""
        group = QGroupBox(title)
        form = QFormLayout(group)
        configure_form_layout(form)
        return group, form

    def show_and_raise(self) -> None:
        """Show and bring to front."""
        host = self.window()
        if host is not None and host is not self and hasattr(host, "_open_settings"):
            if hasattr(host, "show_and_raise"):
                host.show_and_raise()
            host._open_settings()
            return


SettingsDialog = SettingsPage
