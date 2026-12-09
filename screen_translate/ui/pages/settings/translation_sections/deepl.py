"""DeepL settings section."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
)

from screen_translate.core.translation.deepl_official_backend import (
    DeepLOfficialBackend,
    format_deepl_quota_short,
)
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
    """Verify the DeepL API key or fetch quota off the GUI thread."""

    def __init__(
        self,
        api_key: str,
        proxies: dict[str, str],
        no_proxy: str,
        *,
        usage_only: bool = False,
    ) -> None:
        super().__init__()
        self._api_key = api_key
        self._proxies = proxies
        self._no_proxy = no_proxy
        self._usage_only = usage_only
        self.signals = _DeepLTestSignals()

    @pyqtSlot()
    def run(self) -> None:
        try:
            backend = DeepLOfficialBackend(
                api_key=self._api_key,
                proxies=self._proxies,
                no_proxy=self._no_proxy,
            )
            info = (
                backend.get_usage_info()
                if self._usage_only
                else backend.test_connection()
            )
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
    layout.addWidget(grp_deepl)

    grp_status = QGroupBox("Connection && Quota", page)
    status_layout = QVBoxLayout(grp_status)
    status_layout.setContentsMargins(14, 18, 14, 14)
    status_layout.setSpacing(8)

    btn_row = QWidget(grp_status)
    btn_layout = QHBoxLayout(btn_row)
    btn_layout.setContentsMargins(0, 0, 0, 0)
    btn_layout.setSpacing(8)
    dialog._btn_deepl_test = PrimaryPushButton("Test connection", btn_row)
    dialog._btn_deepl_test.setObjectName("deepl_test_connection")
    dialog._btn_deepl_quota = PushButton("Refresh quota", btn_row)
    dialog._btn_deepl_quota.setObjectName("deepl_refresh_quota")
    btn_layout.addWidget(dialog._btn_deepl_test)
    btn_layout.addWidget(dialog._btn_deepl_quota)
    btn_layout.addStretch(1)
    status_layout.addWidget(btn_row)

    dialog._pb_deepl_test = IndeterminateProgressBar(grp_status)
    dialog._pb_deepl_test.setFixedHeight(4)
    dialog._pb_deepl_test.hide()
    status_layout.addWidget(dialog._pb_deepl_test)

    dialog._lbl_deepl_status = QLabel("", grp_status)
    dialog._lbl_deepl_status.setObjectName("deepl_test_status")
    dialog._lbl_deepl_status.setWordWrap(True)
    dialog._lbl_deepl_status.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
    )
    dialog._lbl_deepl_status.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse
    )
    dialog._lbl_deepl_status.hide()
    status_layout.addWidget(dialog._lbl_deepl_status)

    dialog._lbl_deepl_quota = QLabel("", grp_status)
    dialog._lbl_deepl_quota.setObjectName("deepl_quota_label")
    dialog._lbl_deepl_quota.setWordWrap(True)
    dialog._lbl_deepl_quota.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
    )
    dialog._lbl_deepl_quota.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse
    )
    dialog._lbl_deepl_quota.hide()
    status_layout.addWidget(dialog._lbl_deepl_quota)

    dialog._pb_deepl_quota = ProgressBar(grp_status)
    dialog._pb_deepl_quota.setObjectName("deepl_quota_bar")
    dialog._pb_deepl_quota.setFixedHeight(6)
    dialog._pb_deepl_quota.setRange(0, 1000)
    dialog._pb_deepl_quota.setValue(0)
    dialog._pb_deepl_quota.hide()
    status_layout.addWidget(dialog._pb_deepl_quota)

    page._active_deepl_worker = None  # type: ignore[attr-defined]

    def _relayout() -> None:
        grp_status.updateGeometry()
        page.updateGeometry()
        if hasattr(dialog, "_sync_scroll_geometry"):
            dialog._sync_scroll_geometry()

    def _set_busy(busy: bool) -> None:
        dialog._btn_deepl_test.setEnabled(not busy)
        dialog._btn_deepl_quota.setEnabled(not busy)
        dialog._pb_deepl_test.setVisible(busy)
        _relayout()

    def _apply_quota_display(info: dict[str, Any]) -> None:
        _compact, detailed, severity = format_deepl_quota_short(info)
        percent_used = info.get("percent_used")
        if severity == "error":
            dialog._lbl_deepl_quota.setStyleSheet("color: #ef4444; font-weight: 600;")
        elif severity == "warning":
            dialog._lbl_deepl_quota.setStyleSheet("color: #f59e0b; font-weight: 600;")
        else:
            dialog._lbl_deepl_quota.setStyleSheet("")
        dialog._lbl_deepl_quota.setText(detailed)
        dialog._lbl_deepl_quota.show()
        if isinstance(percent_used, (int, float)):
            dialog._pb_deepl_quota.setValue(
                max(0, min(1000, round(float(percent_used) * 10)))
            )
            dialog._pb_deepl_quota.show()
        else:
            dialog._pb_deepl_quota.hide()
        _relayout()

    backends_map = getattr(dialog.controller, "_backends", None)
    if isinstance(backends_map, dict):
        cached_usage = getattr(
            backends_map.get("DeepL (official)"), "_last_usage", None
        )
        if isinstance(cached_usage, dict):
            _apply_quota_display(cached_usage)

    def _on_worker_success(info: dict[str, Any], *, usage_only: bool) -> None:
        summary = _format_usage_summary(info)
        try:
            page._active_deepl_worker = None  # type: ignore[attr-defined]
            _set_busy(False)
            _apply_quota_display(info)
            if not usage_only:
                dialog._lbl_deepl_status.setStyleSheet(
                    "color: #16a34a; font-weight: 600;"
                )
                dialog._lbl_deepl_status.setText(summary)
                dialog._lbl_deepl_status.show()
            elif dialog._lbl_deepl_status.text() == "Refreshing DeepL quota…":
                dialog._lbl_deepl_status.hide()
            _relayout()
        except RuntimeError:
            return
        if not usage_only:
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
            _set_busy(False)
            dialog._lbl_deepl_status.setStyleSheet("color: #ef4444; font-weight: 600;")
            dialog._lbl_deepl_status.setText(error_message)
            dialog._lbl_deepl_status.show()
            _relayout()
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

    def _start_worker(*, usage_only: bool) -> None:
        api_key = dialog._deepl_key.text().strip()
        dialog.s.set("deepl_api_key", api_key)
        proxies = build_translation_proxies(dialog.s)
        no_proxy = translation_no_proxy(dialog.s)

        _set_busy(True)
        dialog._lbl_deepl_status.setStyleSheet("")
        dialog._lbl_deepl_status.setText(
            "Refreshing DeepL quota…" if usage_only else "Testing DeepL connection…"
        )
        dialog._lbl_deepl_status.show()
        _relayout()

        worker = _DeepLTestWorker(api_key, proxies, no_proxy, usage_only=usage_only)
        page._active_deepl_worker = worker  # type: ignore[attr-defined]
        worker.signals.finished.connect(
            lambda info, u=usage_only: _on_worker_success(info, usage_only=u)
        )
        worker.signals.error.connect(_on_test_error)
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(worker)

    dialog._btn_deepl_test.clicked.connect(lambda: _start_worker(usage_only=False))
    dialog._btn_deepl_quota.clicked.connect(lambda: _start_worker(usage_only=True))
    layout.addWidget(grp_status)
    layout.addStretch()
    return page
