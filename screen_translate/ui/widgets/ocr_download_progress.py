"""OCR setup progress presented with the same card as app updates."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import pyqtSlot
from PyQt6.QtWidgets import QWidget

from screen_translate.core.ocr.download_progress import DownloadProgress
from screen_translate.ui.widgets.update_dialog import DownloadProgressCard

if TYPE_CHECKING:
    from screen_translate.ui.ocr_controller import OCRController

_DOWNLOAD_ACTIONS = {"download", "download_all", "download_selected", "install"}


class OCRDownloadProgressCard(DownloadProgressCard):
    def __init__(self, engine: str, service: OCRController, parent: QWidget) -> None:
        super().__init__(parent)
        self.engine = engine
        self.service = service
        self._title = ""
        self._has_metrics = False
        self.hide()
        service.busy_changed.connect(self._sync_operation)
        service.progress.connect(self._on_progress)
        service.download_progress.connect(self._on_download)
        service.operation_finished.connect(self._on_finished)
        self._sync_operation(service.busy)

    def is_active(self) -> bool:
        return self.service.busy and self.service.active_engine == self.engine and (
            self.service.active_action in _DOWNLOAD_ACTIONS
        )

    @pyqtSlot(bool)
    def _sync_operation(self, busy: bool) -> None:
        if busy and self.is_active():
            self._has_metrics = False
            self._title = (
                f"Installing {self.engine} runtime…"
                if self.service.active_action == "install"
                else f"Downloading {self.engine} models…"
            )
            self.begin(self._title)
            self.show()
        elif busy and self.service.active_engine == self.engine:
            self.hide()

    @pyqtSlot(str, str)
    def _on_progress(self, engine: str, message: str) -> None:
        if engine == self.engine and self.is_active() and not self._has_metrics:
            self._detail_label.setText(message)

    @pyqtSlot(str, object)
    def _on_download(self, engine: str, update: object) -> None:
        if engine == self.engine and self.is_active() and isinstance(update, DownloadProgress):
            self._has_metrics = True
            self._detail_label.setText(update.detail)
            self.show_download(self._title, update.completed, update.total, update.speed_bps, unit=update.unit)

    @pyqtSlot(str, str, str)
    def _on_finished(self, engine: str, action: str, error: str) -> None:
        if engine != self.engine or action not in _DOWNLOAD_ACTIONS:
            return
        task = "Installation" if action == "install" else "Download"
        if "cancelled" in error.casefold():
            self.end(f"{task} cancelled", "Cancelled", error, success=False, cancelled=True)
        elif error:
            self.end(f"{task} failed", "Failed", error, success=False)
        else:
            self.end(f"{task} complete", "Complete", "", success=True)
        self.show()
