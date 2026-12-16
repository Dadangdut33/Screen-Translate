"""In-app Fluent storage upgrader dialog with automatic backup and failsafe fallback."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QApplication, QDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
    qconfig,
)

from screen_translate.config.database import SCHEMA_VERSION, StorageUpgradeReport
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.widgets.icons import (
    load_colored_qta_icon,
    load_primary_qta_icon,
    load_qta_icon,
)

if TYPE_CHECKING:
    from screen_translate.config.settings import SettingsManager


class StorageUpgradeDialog(QDialog):
    """Guides users through the one-time legacy INI/JSON → SQLite storage upgrade."""

    def __init__(
        self,
        settings: SettingsManager,
        parent: QWidget | None = None,
        *,
        auto_start: bool = True,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._report: StorageUpgradeReport | None = settings.storage_upgrade_report
        self.setWindowTitle("Upgrade Application Storage")
        self.setModal(True)
        self.resize(600, 450)
        self.setMinimumSize(560, 420)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        self._build_ui()
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.destroyed.connect(self._disconnect_theme)

        if self._report is not None and not self._report.ok and self._report.fallback_active:
            self._apply_report(self._report)
        elif auto_start:
            QTimer.singleShot(50, self.run_upgrade)

    def _disconnect_theme(self, *_args: object) -> None:
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (TypeError, RuntimeError):
            pass

    def _on_theme_changed(self, *_args: object) -> None:
        if self._report is not None:
            self._apply_report(self._report)

    @property
    def report(self) -> StorageUpgradeReport | None:
        """Return the latest upgrade report."""
        return self._report

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        self._hdr_icon = BodyLabel(self)
        self._hdr_icon.setFixedSize(28, 28)
        self._hdr_icon.setPixmap(load_qta_icon("mdi6.database-arrow-up-outline").pixmap(26, 26))
        hdr.addWidget(self._hdr_icon)
        hdr.addWidget(SubtitleLabel(f"Storage Upgrade (SQLite v{SCHEMA_VERSION})", self), 1)
        root.addLayout(hdr)

        self._desc = BodyLabel(
            "Screen Translate is upgrading presets, hotkeys, toolbars, Anki decks/cards, "
            "profiles, and translation history to SQLite for stronger data integrity and faster search. "
            "A full backup of your existing settings is created first.",
            self,
        )
        self._desc.setWordWrap(True)
        root.addWidget(self._desc)

        self._status_card = CardWidget(self)
        st_vl = QVBoxLayout(self._status_card)
        st_vl.setContentsMargins(16, 14, 16, 14)
        st_vl.setSpacing(8)

        self._lbl_stage = StrongBodyLabel("Preparing backup & database upgrade…", self._status_card)
        self._lbl_stage.setWordWrap(True)
        self._progress = ProgressBar(self._status_card, useAni=False)
        self._progress.setRange(0, 5)
        self._progress.setValue(0)
        self._lbl_details = CaptionLabel("Step 0 of 5", self._status_card)
        self._lbl_details.setWordWrap(True)
        self._lbl_backup = CaptionLabel("", self._status_card)
        self._lbl_backup.setWordWrap(True)
        self._lbl_backup.hide()

        st_vl.addWidget(self._lbl_stage)
        st_vl.addWidget(self._progress)
        st_vl.addWidget(self._lbl_details)
        st_vl.addWidget(self._lbl_backup)
        root.addWidget(self._status_card)

        root.addStretch(1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._btn_open_backup = PushButton("Open Backup", self)
        self._btn_open_backup.setIcon(load_qta_icon("mdi6.folder-open-outline"))
        self._btn_open_backup.clicked.connect(self._open_backup_dir)
        self._btn_open_backup.hide()

        self._btn_retry = PushButton("Retry", self)
        self._btn_retry.setIcon(load_qta_icon("mdi6.refresh"))
        self._btn_retry.clicked.connect(self.run_upgrade)
        self._btn_retry.hide()

        self._btn_safe_mode = PushButton("Continue in Safe Mode", self)
        self._btn_safe_mode.setToolTip("Keep using legacy settings.ini and history.json without SQLite")
        self._btn_safe_mode.clicked.connect(self._accept_safe_mode)
        self._btn_safe_mode.hide()

        self._btn_continue = PrimaryPushButton("Continue", self)
        self._btn_continue.setIcon(load_primary_qta_icon("mdi6.check"))
        self._btn_continue.clicked.connect(self.accept)
        self._btn_continue.setEnabled(False)

        footer.addWidget(self._btn_open_backup)
        footer.addStretch(1)
        footer.addWidget(self._btn_retry)
        footer.addWidget(self._btn_safe_mode)
        footer.addWidget(self._btn_continue)
        root.addLayout(footer)

    def _on_progress(self, step: int, total: int, message: str) -> None:
        self._progress.setRange(0, max(1, total))
        self._progress.setValue(max(0, min(total, step)))
        self._lbl_stage.setText(message)
        self._lbl_details.setText(f"Step {step} of {total}")
        QApplication.processEvents()

    def run_upgrade(self) -> StorageUpgradeReport:
        """Execute or retry the safe legacy -> SQLite upgrade and update UI status."""
        self._btn_continue.setEnabled(False)
        self._btn_retry.hide()
        self._btn_safe_mode.hide()
        self._btn_open_backup.hide()
        self._progress.setRange(0, 5)
        self._progress.setValue(0)
        self._lbl_stage.setText("Starting fail-safe storage upgrade…")
        self._lbl_details.setText("Creating backup before migrating data…")
        QApplication.processEvents()

        report = self._settings.retry_storage_upgrade(progress_callback=self._on_progress)
        self._report = report
        self._apply_report(report)
        return report

    def _apply_report(self, report: StorageUpgradeReport) -> None:
        dark = isDarkTheme()
        if report.backup_dir:
            self._lbl_backup.setText(f"Safety backup: {report.backup_dir}")
            self._lbl_backup.show()
            self._btn_open_backup.show()
        else:
            self._lbl_backup.hide()
            self._btn_open_backup.hide()

        if report.ok and not report.fallback_active:
            ok_hex = "#4ade80" if dark else "#16a34a"
            self._hdr_icon.setPixmap(
                load_colored_qta_icon("mdi6.database-check-outline", ok_hex).pixmap(26, 26)
            )
            self._progress.setRange(0, 5)
            self._progress.setValue(5)
            self._lbl_stage.setText("Upgrade completed & verified")
            counts = report.counts
            self._lbl_details.setText(
                f"Migrated safely: Presets {counts.get('capture_presets', 0)} · "
                f"Hotkeys {counts.get('hotkey_bindings', 0)} · "
                f"Custom Tasks {counts.get('custom_actions', 0)} · "
                f"Anki Cards {counts.get('anki_cards', 0)} · "
                f"History {counts.get('history_entries', 0)}"
            )
            self._btn_retry.hide()
            self._btn_safe_mode.hide()
            self._btn_continue.setVisible(True)
            self._btn_continue.setEnabled(True)
            self._btn_continue.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            warn_hex = "#fbbf24" if dark else "#d97706"
            self._hdr_icon.setPixmap(
                load_colored_qta_icon("mdi6.alert-circle-outline", warn_hex).pixmap(26, 26)
            )
            self._progress.setRange(0, 5)
            self._progress.setValue(0)
            self._lbl_stage.setText("Failsafe Activated — Legacy Settings Preserved")
            err = report.error or "Upgrade did not complete."
            self._lbl_details.setText(
                f"Your original settings.ini and history.json were not modified.\nDetails: {err}"
            )
            self._btn_continue.setVisible(False)
            self._btn_retry.show()
            self._btn_safe_mode.show()
            self._btn_safe_mode.setFocus(Qt.FocusReason.OtherFocusReason)

    def _open_backup_dir(self) -> None:
        if self._report and self._report.backup_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._report.backup_dir))

    def _accept_safe_mode(self) -> None:
        if self._settings.storage_mode != "legacy_fallback":
            self._settings.activate_legacy_fallback(
                self._report.error if self._report else "User selected safe mode"
            )
        self.accept()
