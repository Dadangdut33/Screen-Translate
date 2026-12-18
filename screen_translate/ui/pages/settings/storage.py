"""App-wide Storage usage chart and cleanup page for Settings."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    IconWidget,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    ToolButton,
)

from screen_translate.config.settings import resolve_settings_directory
from screen_translate.core.app_storage import (
    AppStorageSummary,
    CleanupTarget,
    clean_safe_caches,
    clean_storage_target,
    format_bytes,
    scan_app_storage,
)
from screen_translate.core.ocr.catalog import default_ocr_directory
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon
from screen_translate.ui.widgets.reader_storage import (
    StorageBreakdownBar,
    _ColorDot,
    _percent_text,
)
from screen_translate.ui.widgets.setting_cards import SettingsCardGroup, WidgetSettingCard

from .common import confirm_action

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage

logger = logging.getLogger(__name__)

_TARGET_ICONS: dict[str, str] = {
    "update_cache": "mdi6.download-circle-outline",
    "audio_cache": "mdi6.volume-high",
    "metadata_cache": "mdi6.file-code-outline",
    "logs": "mdi6.text-box-outline",
    "captured_images": "mdi6.image-multiple-outline",
    "migration_backups": "mdi6.backup-restore",
}


class _StorageTaskSignals(QObject):
    finished = pyqtSignal(object, str)


class _StorageTask(QRunnable):
    """Run storage scan or cleanup off the GUI thread."""

    def __init__(self, fn: Callable[[], object]) -> None:
        super().__init__()
        self._fn = fn
        self.signals = _StorageTaskSignals()

    def run(self) -> None:
        try:
            res = self._fn()
        except Exception as exc:
            self.signals.finished.emit(None, str(exc))
            return
        self.signals.finished.emit(res, "")


def _open_folder(path: Path | None) -> None:
    if path is None:
        return
    target = path if path.is_dir() else path.parent
    if not target.exists():
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))


class AppStorageOverviewCard(CardWidget):
    """Fluent card showing the app-wide stacked storage bar and 2-column legend."""

    refresh_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("AppStorageOverviewCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        title_lbl = StrongBodyLabel("Storage Usage", self)
        title_lbl.setStyleSheet("background: transparent;")
        hdr.addWidget(title_lbl)

        self.total_lbl = CaptionLabel("Scanning…", self)
        self.total_lbl.setStyleSheet("background: transparent;")
        hdr.addWidget(self.total_lbl)
        hdr.addStretch(1)

        self.spinner = IndeterminateProgressRing(self)
        self.spinner.setFixedSize(16, 16)
        self.spinner.setStrokeWidth(2)
        self.spinner.hide()
        hdr.addWidget(self.spinner)

        self.refresh_btn = ToolButton(load_qta_icon("mdi6.refresh"), self)
        self.refresh_btn.setToolTip("Rescan application storage")
        self.refresh_btn.setFixedSize(28, 28)
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)
        hdr.addWidget(self.refresh_btn)
        root.addLayout(hdr)

        self.chart_bar = StorageBreakdownBar(self)
        root.addWidget(self.chart_bar)

        self.legend_host = QWidget(self)
        self.legend_host.setStyleSheet("background: transparent;")
        self.legend_grid = QGridLayout(self.legend_host)
        self.legend_grid.setContentsMargins(0, 2, 0, 0)
        self.legend_grid.setHorizontalSpacing(20)
        self.legend_grid.setVerticalSpacing(8)
        self.legend_grid.setColumnStretch(0, 1)
        self.legend_grid.setColumnStretch(1, 1)
        root.addWidget(self.legend_host)

    def set_loading(self, loading: bool) -> None:
        self.spinner.setVisible(loading)
        self.refresh_btn.setEnabled(not loading)
        if loading:
            self.total_lbl.setText("Scanning…")

    def set_summary(self, summary: AppStorageSummary) -> None:
        self.set_loading(False)
        self.total_lbl.setText(f"{format_bytes(summary.total_bytes)} total")
        self.chart_bar.set_data(summary.categories, summary.total_bytes)

        while self.legend_grid.count():
            item = self.legend_grid.takeAt(0)
            if item is not None and (w := item.widget()) is not None:
                w.deleteLater()

        for idx, cat in enumerate(summary.categories):
            cell = QWidget(self.legend_host)
            cell.setStyleSheet("background: transparent;")
            row = QHBoxLayout(cell)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)

            row.addWidget(_ColorDot(cat.color, cell), 0, Qt.AlignmentFlag.AlignVCenter)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(0)
            name_lbl = BodyLabel(cat.label, cell)
            name_lbl.setTextFormat(Qt.TextFormat.PlainText)
            count_lbl = CaptionLabel(cat.count_text(), cell)
            count_lbl.setTextFormat(Qt.TextFormat.PlainText)
            text_col.addWidget(name_lbl)
            text_col.addWidget(count_lbl)
            row.addLayout(text_col, 1)

            val_col = QVBoxLayout()
            val_col.setContentsMargins(0, 0, 0, 0)
            val_col.setSpacing(0)
            size_lbl = StrongBodyLabel(format_bytes(cat.size_bytes), cell)
            size_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            pct_lbl = CaptionLabel(_percent_text(cat.size_bytes, summary.total_bytes), cell)
            pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val_col.addWidget(size_lbl)
            val_col.addWidget(pct_lbl)
            row.addLayout(val_col)

            self.legend_grid.addWidget(cell, idx // 2, idx % 2)


class AppStorageCleanupCard(CardWidget):
    """Fluent card listing cleanable caches and user data with one-click cleanup actions."""

    clean_target_requested = pyqtSignal(object)  # CleanupTarget
    clean_safe_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("AppStorageCleanupCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._busy = False
        self._targets: tuple[CleanupTarget, ...] = ()
        self._clean_buttons: list[tuple[PushButton, CleanupTarget]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 10)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 2)
        hdr.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        title_lbl = StrongBodyLabel("Cleanup & Caches", self)
        title_lbl.setStyleSheet("background: transparent;")
        self.subtitle_lbl = CaptionLabel("Scanning cleanable caches…", self)
        self.subtitle_lbl.setStyleSheet("background: transparent;")
        title_col.addWidget(title_lbl)
        title_col.addWidget(self.subtitle_lbl)
        hdr.addLayout(title_col, 1)

        self.btn_clean_safe = PrimaryPushButton(
            load_primary_qta_icon("mdi6.broom"),
            "Clean Safe Caches",
            self,
        )
        self.btn_clean_safe.setEnabled(False)
        self.btn_clean_safe.setToolTip(
            "Delete cached update downloads, audio/speech caches, catalog caches, and old log files"
        )
        self.btn_clean_safe.clicked.connect(self.clean_safe_requested.emit)
        hdr.addWidget(self.btn_clean_safe)
        root.addLayout(hdr)

        self.rows_host = QWidget(self)
        self.rows_host.setStyleSheet("background: transparent;")
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(0)
        root.addWidget(self.rows_host)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        safe_bytes = sum(t.size_bytes for t in self._targets if t.safe_auto)
        self.btn_clean_safe.setEnabled((not busy) and safe_bytes > 0)
        for btn, target in self._clean_buttons:
            btn.setEnabled((not busy) and target.size_bytes > 0)

    def set_summary(self, summary: AppStorageSummary) -> None:
        self._targets = summary.cleanup_targets
        safe_bytes = summary.safe_reclaimable_bytes
        if safe_bytes > 0:
            self.subtitle_lbl.setText(
                f"{format_bytes(safe_bytes)} reclaimable in safe caches"
            )
        else:
            self.subtitle_lbl.setText("All safe caches are clean")

        self._clean_buttons.clear()
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            if item is not None and (w := item.widget()) is not None:
                w.deleteLater()

        for idx, target in enumerate(summary.cleanup_targets):
            if idx > 0:
                sep = QFrame(self.rows_host)
                sep.setFrameShape(QFrame.Shape.HLine)
                sep.setFixedHeight(1)
                sep.setStyleSheet("background-color: rgba(128, 128, 128, 36); border: none;")
                self.rows_layout.addWidget(sep)

            row_w = QWidget(self.rows_host)
            row_w.setStyleSheet("background: transparent;")
            row_w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row = QHBoxLayout(row_w)
            row.setContentsMargins(2, 7, 2, 7)
            row.setSpacing(10)

            icon_w = IconWidget(load_qta_icon(_TARGET_ICONS.get(target.key, "mdi6.folder-outline")), row_w)
            icon_w.setFixedSize(16, 16)
            row.addWidget(icon_w, 0, Qt.AlignmentFlag.AlignVCenter)

            info_col = QVBoxLayout()
            info_col.setContentsMargins(0, 0, 0, 0)
            info_col.setSpacing(1)
            lbl = StrongBodyLabel(target.label, row_w)
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            desc = CaptionLabel(target.description, row_w)
            desc.setTextFormat(Qt.TextFormat.PlainText)
            desc.setWordWrap(True)
            info_col.addWidget(lbl)
            info_col.addWidget(desc)
            row.addLayout(info_col, 1)

            size_col = QVBoxLayout()
            size_col.setContentsMargins(0, 0, 4, 0)
            size_col.setSpacing(0)
            size_lbl = StrongBodyLabel(format_bytes(target.size_bytes), row_w)
            size_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            cnt_lbl = CaptionLabel(target.count_text(), row_w)
            cnt_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            size_col.addWidget(size_lbl)
            size_col.addWidget(cnt_lbl)
            row.addLayout(size_col)

            if target.primary_path is not None:
                open_btn = ToolButton(load_qta_icon("mdi6.folder-open-outline"), row_w)
                open_btn.setToolTip(f"Open {target.primary_path}")
                open_btn.setFixedSize(28, 28)
                open_btn.clicked.connect(lambda _c=False, p=target.primary_path: _open_folder(p))
                row.addWidget(open_btn)

            clean_btn = PushButton("Clean", row_w)
            clean_btn.setFixedWidth(72)
            clean_btn.setEnabled((not self._busy) and target.size_bytes > 0)
            clean_btn.clicked.connect(lambda _c=False, t=target: self.clean_target_requested.emit(t))
            row.addWidget(clean_btn)
            self._clean_buttons.append((clean_btn, target))

            self.rows_layout.addWidget(row_w)

        self.set_busy(self._busy)


def build_storage_page(dialog: SettingsPage) -> QWidget:
    """Build the Settings → Storage page with usage chart, cleanup actions, and shortcuts."""
    page = QWidget()
    page.setObjectName("SettingsStoragePage")
    page.setStyleSheet("QWidget#SettingsStoragePage { background: transparent; }")
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 12)
    layout.setSpacing(14)

    overview_card = AppStorageOverviewCard(page)
    cleanup_card = AppStorageCleanupCard(page)
    layout.addWidget(overview_card)
    layout.addWidget(cleanup_card)

    # Shortcuts for heavy managed runtimes/libraries
    manage_group = SettingsCardGroup("Manage Large Data & Locations", page)

    ocr_actions = QWidget(manage_group)
    ocr_actions.setStyleSheet("background: transparent;")
    ocr_row = QHBoxLayout(ocr_actions)
    ocr_row.setContentsMargins(0, 0, 0, 0)
    ocr_row.setSpacing(6)
    btn_ocr_folder = ToolButton(load_qta_icon("mdi6.folder-open-outline"), ocr_actions)
    btn_ocr_folder.setToolTip("Open OCR data folder")
    btn_ocr_folder.clicked.connect(lambda: _open_folder(default_ocr_directory()))
    btn_ocr_open = PushButton("OCR Settings", ocr_actions)
    btn_ocr_open.clicked.connect(lambda: dialog.open_page("OCR"))
    ocr_row.addWidget(btn_ocr_folder)
    ocr_row.addWidget(btn_ocr_open)
    manage_group.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.text-recognition"),
            "OCR Runtimes & Models",
            "Uninstall neural OCR runtimes or delete downloaded OCR language models.",
            ocr_actions,
            manage_group,
        )
    )

    btn_trans_open = PushButton("Translation Settings", manage_group)
    btn_trans_open.clicked.connect(lambda: dialog.open_page("Translation"))
    manage_group.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.translate"),
            "Translation Runtimes & Models",
            "Manage offline Argos Translate packages and local LibreTranslate environments.",
            btn_trans_open,
            manage_group,
        )
    )

    loc_actions = QWidget(manage_group)
    loc_actions.setStyleSheet("background: transparent;")
    loc_row = QHBoxLayout(loc_actions)
    loc_row.setContentsMargins(0, 0, 0, 0)
    loc_row.setSpacing(6)
    btn_data_folder = ToolButton(load_qta_icon("mdi6.folder-open-outline"), loc_actions)
    btn_data_folder.setToolTip("Open active settings & database folder")
    btn_data_folder.clicked.connect(lambda: _open_folder(resolve_settings_directory()))
    btn_loc_open = PushButton("General Settings", loc_actions)
    btn_loc_open.clicked.connect(lambda: dialog.open_page("General"))
    loc_row.addWidget(btn_data_folder)
    loc_row.addWidget(btn_loc_open)
    manage_group.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.folder-cog-outline"),
            "Storage Locations",
            "Configure custom directories for settings, saved OCR images, and logs.",
            loc_actions,
            manage_group,
        )
    )

    btn_backup_open = PushButton("Backup & Import", manage_group)
    btn_backup_open.clicked.connect(lambda: dialog.open_page("Backup & Import"))
    manage_group.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.database-export-outline"),
            "Database & Backups",
            "Inspect SQLite database health, export settings, or import backups.",
            btn_backup_open,
            manage_group,
        )
    )

    layout.addWidget(manage_group)
    layout.addStretch(1)

    scan_seq = [0]
    active_tasks: set[_StorageTask] = set()

    def _start_scan() -> None:
        scan_seq[0] += 1
        seq = scan_seq[0]
        overview_card.set_loading(True)
        cleanup_card.set_busy(True)

        task = _StorageTask(lambda: scan_app_storage(dialog.controller.settings))
        active_tasks.add(task)

        def _done(res: object, err: str) -> None:
            active_tasks.discard(task)
            if seq != scan_seq[0]:
                return
            cleanup_card.set_busy(False)
            if err or not isinstance(res, AppStorageSummary):
                overview_card.set_loading(False)
                overview_card.total_lbl.setText("Scan failed")
                if err:
                    logger.warning("App storage scan failed: %s", err)
                return
            overview_card.set_summary(res)
            cleanup_card.set_summary(res)

        task.signals.finished.connect(_done)
        QThreadPool.globalInstance().start(task)

    def _run_cleanup(label: str, fn: Callable[[], tuple[int, int]]) -> None:
        overview_card.set_loading(True)
        cleanup_card.set_busy(True)
        task = _StorageTask(fn)
        active_tasks.add(task)

        def _done(res: object, err: str) -> None:
            active_tasks.discard(task)
            if err or not isinstance(res, tuple):
                cleanup_card.set_busy(False)
                overview_card.set_loading(False)
                InfoBar.error(
                    "Cleanup Failed",
                    err or f"Could not clean {label}.",
                    parent=dialog.window(),
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=4500,
                )
                return
            removed_files, freed_bytes = res
            InfoBar.success(
                "Storage Cleaned",
                f"Cleared {label}: freed {format_bytes(freed_bytes)} ({removed_files:,} files).",
                parent=dialog.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
            )
            _start_scan()

        task.signals.finished.connect(_done)
        QThreadPool.globalInstance().start(task)

    def _on_clean_target(target_obj: object) -> None:
        if not isinstance(target_obj, CleanupTarget):
            return
        if not target_obj.safe_auto and target_obj.confirm_message:
            if not confirm_action(
                dialog.window(),
                f"Clean {target_obj.label}?",
                target_obj.confirm_message,
                yes_text="Delete",
            ):
                return
        key = target_obj.key
        _run_cleanup(
            target_obj.label,
            lambda: clean_storage_target(key, dialog.controller.settings),
        )

    def _on_clean_safe() -> None:
        _run_cleanup("safe caches", lambda: clean_safe_caches(dialog.controller.settings))

    overview_card.refresh_requested.connect(_start_scan)
    cleanup_card.clean_target_requested.connect(_on_clean_target)
    cleanup_card.clean_safe_requested.connect(_on_clean_safe)

    # Expose helpers for tests / programmatic refresh
    page.overview_card = overview_card  # type: ignore[attr-defined]
    page.cleanup_card = cleanup_card  # type: ignore[attr-defined]
    page.refresh_storage = _start_scan  # type: ignore[attr-defined]

    QTimer.singleShot(0, _start_scan)
    return page
