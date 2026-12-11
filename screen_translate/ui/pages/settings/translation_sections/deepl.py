"""DeepL settings section."""

from __future__ import annotations

import uuid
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
    CheckBox,
    ComboBox,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
)

from screen_translate.config.llm_profiles import (
    RESERVED_TRANSLATION_NAMES,
    normalize_deepl_profiles,
    unique_profile_name,
)
from screen_translate.core.translation.deepl_official_backend import (
    DeepLOfficialBackend,
    format_deepl_quota_short,
)
from screen_translate.core.translation.proxy import (
    build_translation_proxies,
    translation_no_proxy,
)
from screen_translate.ui.widgets import InfoBannerCard, LLMProfileBar

from .shared import refresh_translation_runtime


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

    layout.addWidget(
        InfoBannerCard(
            "DeepL (official)",
            "Official DeepL API backend via deepl-python. You can add multiple account and chain them if needed.",
            page,
            icon_name="mdi6.translate",
        )
    )

    dialog._deepl_profile_bar = LLMProfileBar(
        "DeepL account profiles",
        empty_placeholder="No profiles yet (using single DeepL (official) account)",
        parent=page,
    )
    layout.addWidget(dialog._deepl_profile_bar)

    state: dict[str, Any] = {"idx": -1, "loading": False}

    def _profiles() -> list[dict[str, Any]]:
        return normalize_deepl_profiles(dialog.s.get("deepl_profiles", []))

    def _save_field(field: str, value: object, *, reload_runtime: bool = True) -> None:
        if state["loading"]:
            return
        rows = _profiles()
        idx = int(state["idx"])
        if 0 <= idx < len(rows):
            cur = dict(rows[idx])
            if cur.get(field) == value:
                return
            cur[field] = value
            rows[idx] = cur
            dialog.s.set("deepl_profiles", rows)
        else:
            if field != "api_key" or dialog.s.get("deepl_api_key") == value:
                return
            dialog.s.set("deepl_api_key", value)
        if reload_runtime:
            refresh_translation_runtime(dialog)

    grp_deepl, fl_deepl = dialog._group_form("DeepL Account")
    dialog._deepl_key = LineEdit(grp_deepl)
    dialog._deepl_key.setObjectName("deepl_api_key")
    dialog._deepl_key.setPlaceholderText("Enter DEEPL_API_KEY…")
    dialog._deepl_key.setEchoMode(LineEdit.EchoMode.Password)
    dialog._deepl_key.editingFinished.connect(
        lambda: _save_field("api_key", dialog._deepl_key.text().strip())
    )
    fl_deepl.addRow("API Key:", dialog._deepl_key)

    dialog._chk_deepl_enabled = CheckBox("Include in chain / random pool", grp_deepl)
    dialog._chk_deepl_enabled.setObjectName("deepl_profile_enabled")
    dialog._chk_deepl_enabled.toggled.connect(
        lambda checked: _save_field("enabled", bool(checked))
    )
    fl_deepl.addRow("", dialog._chk_deepl_enabled)
    layout.addWidget(grp_deepl)

    grp_routing, fl_routing = dialog._group_form("Multi-Account Routing")
    dialog._cb_deepl_account_mode = ComboBox(grp_routing)
    dialog._cb_deepl_account_mode.setObjectName("deepl_account_mode")
    dialog._cb_deepl_account_mode.addItem(
        "Single account (selected profile)", userData="single"
    )
    dialog._cb_deepl_account_mode.addItem(
        "Smart Chain (use in order, skip exhausted accounts)", userData="chain"
    )
    dialog._cb_deepl_account_mode.addItem(
        "Smart Random (pick randomly from accounts with quota)", userData="random"
    )
    saved_mode = (
        str(dialog.s.get("deepl_account_mode", "single") or "single").strip().lower()
    )
    mode_idx = dialog._cb_deepl_account_mode.findData(saved_mode)
    dialog._cb_deepl_account_mode.setCurrentIndex(max(0, mode_idx))

    def _on_account_mode_changed(_idx: int) -> None:
        if state["loading"]:
            return
        val = str(dialog._cb_deepl_account_mode.currentData() or "single")
        if dialog.s.get("deepl_account_mode") != val:
            dialog.s.set("deepl_account_mode", val)
            refresh_translation_runtime(dialog)

    dialog._cb_deepl_account_mode.currentIndexChanged.connect(_on_account_mode_changed)
    fl_routing.addRow("Pool mode:", dialog._cb_deepl_account_mode)

    dialog._chk_deepl_auto_switch = CheckBox(
        "Auto-switch to an account with remaining quota when limit is reached",
        grp_routing,
    )
    dialog._chk_deepl_auto_switch.setObjectName("deepl_auto_switch_quota")
    dialog._chk_deepl_auto_switch.setChecked(
        bool(dialog.s.get("deepl_auto_switch_quota", True))
    )

    def _on_auto_switch_toggled(checked: bool) -> None:
        if state["loading"]:
            return
        if bool(dialog.s.get("deepl_auto_switch_quota", True)) != bool(checked):
            dialog.s.set("deepl_auto_switch_quota", bool(checked))
            refresh_translation_runtime(dialog)

    dialog._chk_deepl_auto_switch.toggled.connect(_on_auto_switch_toggled)
    fl_routing.addRow("", dialog._chk_deepl_auto_switch)
    routing_hint = QLabel(
        "When Smart Chain or Smart Random is active with 2+ enabled accounts, an extra "
        "'DeepL (official · Chain)' or 'DeepL (official · Random)' entry is added to the engine list.",
        grp_routing,
    )
    routing_hint.setWordWrap(True)
    fl_routing.addRow(routing_hint)
    layout.addWidget(grp_routing)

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

    def _refresh_cached_quota_for_active() -> None:
        from screen_translate.core.translation.deepl_official_backend import (
            _USAGE_CACHE,
        )

        active_key = dialog._deepl_key.text().strip()
        cached_usage: dict[str, Any] | None = None
        if active_key:
            proxies = build_translation_proxies(dialog.s)
            no_proxy = translation_no_proxy(dialog.s)
            raw_cached = _USAGE_CACHE.get(
                (active_key, tuple(sorted(proxies.items())), no_proxy)
            )
            if isinstance(raw_cached, dict):
                cached_usage = raw_cached
        if cached_usage is None:
            backends_map = getattr(dialog.controller, "_backends", None)
            if isinstance(backends_map, dict):
                for b in backends_map.values():
                    if getattr(b, "_api_key", None) == active_key and isinstance(
                        getattr(b, "_last_usage", None), dict
                    ):
                        cached_usage = b._last_usage
                        break
        if isinstance(cached_usage, dict):
            _apply_quota_display(cached_usage)
        else:
            dialog._lbl_deepl_quota.hide()
            dialog._pb_deepl_quota.hide()

    def _sync_ui(*, initial: bool = False) -> None:
        rows = _profiles()
        if initial and rows:
            active_name = str(dialog.s.get("engine", "")).strip()
            state["idx"] = next(
                (
                    i
                    for i, p in enumerate(rows)
                    if str(p.get("name", "")).strip() == active_name
                ),
                0,
            )
        elif not rows:
            state["idx"] = -1
        else:
            state["idx"] = max(0, min(int(state["idx"]), len(rows) - 1))

        idx = int(state["idx"])
        dialog._deepl_profile_bar.set_profiles([str(p["name"]) for p in rows], idx)

        state["loading"] = True
        try:
            if 0 <= idx < len(rows):
                src = rows[idx]
                dialog._deepl_key.setText(str(src.get("api_key", "")))
                dialog._chk_deepl_enabled.setChecked(bool(src.get("enabled", True)))
                dialog._chk_deepl_enabled.setEnabled(True)
            else:
                dialog._deepl_key.setText(str(dialog.s.get("deepl_api_key", "")))
                dialog._chk_deepl_enabled.setChecked(True)
                dialog._chk_deepl_enabled.setEnabled(False)
        finally:
            state["loading"] = False
        dialog._lbl_deepl_status.hide()
        _refresh_cached_quota_for_active()

    def _on_select_profile(index: int) -> None:
        state["idx"] = index
        _sync_ui()

    def _on_add_profile() -> None:
        rows = _profiles()
        new_name = unique_profile_name(
            "DeepL Account", rows, reserved=RESERVED_TRANSLATION_NAMES
        )
        src_key = dialog._deepl_key.text().strip() if not rows else ""
        rows.append(
            {
                "id": uuid.uuid4().hex[:12],
                "name": new_name,
                "api_key": src_key,
                "enabled": True,
            }
        )
        dialog.s.set("deepl_profiles", rows)
        state["idx"] = len(rows) - 1
        _sync_ui()
        refresh_translation_runtime(dialog)
        dialog._deepl_profile_bar.focus_name_editor()

    def _on_duplicate_profile() -> None:
        rows = _profiles()
        idx = int(state["idx"])
        if 0 <= idx < len(rows):
            src = dict(rows[idx])
            base_name = f"{src.get('name', 'DeepL')} Copy"
        else:
            src = {"api_key": dialog._deepl_key.text().strip(), "enabled": True}
            base_name = "DeepL Copy"
        unique_name = unique_profile_name(
            base_name, rows, reserved=RESERVED_TRANSLATION_NAMES
        )
        rows.append({**src, "id": uuid.uuid4().hex[:12], "name": unique_name})
        dialog.s.set("deepl_profiles", rows)
        state["idx"] = len(rows) - 1
        _sync_ui()
        refresh_translation_runtime(dialog)
        dialog._deepl_profile_bar.focus_name_editor()

    def _on_rename_profile(raw_name: str) -> None:
        rows = _profiles()
        idx = int(state["idx"])
        if not (0 <= idx < len(rows)):
            return
        old_name = str(rows[idx]["name"])
        unique_name = unique_profile_name(
            raw_name or old_name,
            rows,
            reserved=RESERVED_TRANSLATION_NAMES,
            exclude_id=str(rows[idx].get("id", "")),
        )
        if unique_name == old_name:
            if dialog._deepl_profile_bar.ed_name.text() != old_name:
                _sync_ui()
            return
        rows[idx] = {**rows[idx], "name": unique_name}
        dialog.s.set("deepl_profiles", rows)
        if str(dialog.s.get("engine", "")).strip() == old_name:
            dialog.s.set("engine", unique_name)
        _sync_ui()
        refresh_translation_runtime(dialog)

    def _on_delete_profile() -> None:
        rows = _profiles()
        idx = int(state["idx"])
        if not (0 <= idx < len(rows)):
            return
        removed_name = str(rows[idx].get("name", ""))
        rows.pop(idx)
        dialog.s.set("deepl_profiles", rows)
        if str(dialog.s.get("engine", "")).strip() == removed_name:
            fallback = str(rows[0]["name"]) if rows else "DeepL (official)"
            dialog.s.set("engine", fallback)
        state["idx"] = min(idx, len(rows) - 1) if rows else -1
        _sync_ui()
        refresh_translation_runtime(dialog)

    dialog._deepl_profile_bar.profile_selected.connect(_on_select_profile)
    dialog._deepl_profile_bar.add_requested.connect(_on_add_profile)
    dialog._deepl_profile_bar.duplicate_requested.connect(_on_duplicate_profile)
    dialog._deepl_profile_bar.name_changed.connect(_on_rename_profile)
    dialog._deepl_profile_bar.delete_requested.connect(_on_delete_profile)

    _sync_ui(initial=True)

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
        _save_field("api_key", api_key, reload_runtime=False)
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
