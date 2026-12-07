"""DeepL settings section."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
)

from screen_translate.core.translation.deepl_official_backend import DeepLOfficialBackend
from screen_translate.core.translation.proxy import (
    build_translation_proxies,
    translation_no_proxy,
)

from .shared import make_reload_line_edit, refresh_translation_runtime


class _DeepLTestSignals(QObject):
    """Qt signals emitted by the DeepL connection test worker."""

    finished = pyqtSignal(dict)
    error = pyqtSignal(str)


class _DeepLTestWorker(QRunnable):
    """Verify the DeepL API key and fetch usage off the GUI thread."""

    def __init__(
        self,
        api_key: str,
        proxies: dict[str, str],
        no_proxy: str,
    ) -> None:
        super().__init__()
        self._api_key = api_key
        self._proxies = proxies
        self._no_proxy = no_proxy
        self.signals = _DeepLTestSignals()

    @pyqtSlot()
    def run(self) -> None:
        try:
            backend = DeepLOfficialBackend(
                api_key=self._api_key,
                proxies=self._proxies,
                no_proxy=self._no_proxy,
            )
            info = backend.test_connection()
        except Exception as exc:
            self.signals.error.emit(str(exc) or type(exc).__name__)
            return
        self.signals.finished.emit(info)


def _format_usage_summary(info: dict[str, Any]) -> str:
    """Build a concise human-readable connection summary from DeepL usage data."""
    plan = str(info.get("plan", "")).strip()
    source_count = info.get("source_count")
    target_count = info.get("target_count")
    char_count = info.get("character_count")
    char_limit = info.get("character_limit")

    parts = [f"Connected (DeepL {plan})" if plan else "Connected"]
    if isinstance(source_count, int) and isinstance(target_count, int):
        parts.append(f"{source_count} source / {target_count} target languages")
    if isinstance(char_count, int) and isinstance(char_limit, int) and char_limit > 0:
        parts.append(f"Usage: {char_count:,} / {char_limit:,} chars")
    elif isinstance(char_count, int):
        parts.append(f"Usage: {char_count:,} chars")
    if info.get("limit_reached"):
        parts.append("Quota limit reached")
    return " · ".join(parts)


def build_deepl_section(dialog: Any) -> QWidget:
    """Build the DeepL settings section."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(12)

    grp_deepl, fl_deepl = dialog._group_form("DeepL (official library)")
    lbl_deepl = QLabel(
        "These settings only apply to the dedicated DeepL official backend "
        "(select 'DeepL (official)' in the main window engine list), not the "
        "free 'translators-deepl' entry."
    )
    lbl_deepl.setWordWrap(True)
    fl_deepl.addRow(lbl_deepl)

    dialog._deepl_key = make_reload_line_edit(
        dialog,
        "deepl_api_key",
        "Enter DEEPL_API_KEY…",
        password=True,
    )
    dialog._deepl_key.setObjectName("deepl_api_key")
    fl_deepl.addRow("API Key:", dialog._deepl_key)

    btn_row = QWidget(grp_deepl)
    btn_layout = QHBoxLayout(btn_row)
    btn_layout.setContentsMargins(0, 0, 0, 0)
    dialog._btn_deepl_test = PrimaryPushButton("Test connection", btn_row)
    dialog._btn_deepl_test.setObjectName("deepl_test_connection")
    btn_layout.addWidget(dialog._btn_deepl_test)
    btn_layout.addStretch(1)
    fl_deepl.addRow("", btn_row)

    dialog._pb_deepl_test = IndeterminateProgressBar(grp_deepl)
    dialog._pb_deepl_test.hide()
    fl_deepl.addRow(dialog._pb_deepl_test)

    dialog._lbl_deepl_status = BodyLabel("", grp_deepl)
    dialog._lbl_deepl_status.setObjectName("deepl_test_status")
    dialog._lbl_deepl_status.setWordWrap(True)
    dialog._lbl_deepl_status.hide()
    fl_deepl.addRow(dialog._lbl_deepl_status)

    page._active_deepl_worker = None  # type: ignore[attr-defined]

    def _on_test_success(info: dict[str, Any]) -> None:
        summary = _format_usage_summary(info)
        try:
            page._active_deepl_worker = None  # type: ignore[attr-defined]
            dialog._btn_deepl_test.setEnabled(True)
            dialog._pb_deepl_test.hide()
            dialog._lbl_deepl_status.setStyleSheet("color: #16a34a; font-weight: 600;")
            dialog._lbl_deepl_status.setText(summary)
            dialog._lbl_deepl_status.show()
        except RuntimeError:
            return
        refresh_translation_runtime(dialog)
        win = page.window()
        if win is not None and win.isVisible():
            InfoBar.success(
                title="DeepL connected",
                content=summary,
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=win,
            )

    def _on_test_error(error_message: str) -> None:
        try:
            page._active_deepl_worker = None  # type: ignore[attr-defined]
            dialog._btn_deepl_test.setEnabled(True)
            dialog._pb_deepl_test.hide()
            dialog._lbl_deepl_status.setStyleSheet("color: #ef4444; font-weight: 600;")
            dialog._lbl_deepl_status.setText(error_message)
            dialog._lbl_deepl_status.show()
        except RuntimeError:
            return
        win = page.window()
        if win is not None and win.isVisible():
            InfoBar.error(
                title="DeepL connection failed",
                content=error_message,
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=7000,
                parent=win,
            )

    def _run_deepl_test() -> None:
        api_key = dialog._deepl_key.text().strip()
        dialog.s.set("deepl_api_key", api_key)
        proxies = build_translation_proxies(dialog.s)
        no_proxy = translation_no_proxy(dialog.s)

        dialog._btn_deepl_test.setEnabled(False)
        dialog._pb_deepl_test.show()
        dialog._lbl_deepl_status.setStyleSheet("")
        dialog._lbl_deepl_status.setText("Testing DeepL connection…")
        dialog._lbl_deepl_status.show()

        worker = _DeepLTestWorker(api_key, proxies, no_proxy)
        page._active_deepl_worker = worker  # type: ignore[attr-defined]
        worker.signals.finished.connect(_on_test_success)
        worker.signals.error.connect(_on_test_error)
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(worker)

    dialog._btn_deepl_test.clicked.connect(_run_deepl_test)
    layout.addWidget(grp_deepl)
    layout.addStretch()
    return page

