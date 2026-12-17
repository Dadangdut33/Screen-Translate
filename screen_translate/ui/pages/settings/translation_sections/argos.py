"""Argos Translate settings section and helpers."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QObject, QProcess, QRunnable, Qt, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QBrush, QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    LineEdit,
    MessageBox,
    PushButton,
    TableWidget,
    ToolButton,
    themeColor,
)

from screen_translate.config.llm_profiles import (
    RESERVED_TRANSLATION_NAMES,
    normalize_argos_profiles,
    unique_profile_name,
)
from screen_translate.core.ocr.catalog import read_cached_versions
from screen_translate.core.ocr.uv_runtime import find_uv, uv_directory
from screen_translate.core.translation.argos_backend import (
    ARGOS_VERSION,
    argos_package_dir_from_setting,
    argos_package_dir_size,
    argos_runtime_directory,
    argos_runtime_python,
    argos_runtime_ready,
    argos_worker_script,
    check_argos_runtime_update,
    configure_argos_package_dir,
    default_argos_package_dir,
    fetch_available_argos_versions,
    install_argos_runtime,
    installed_argos_runtime_version,
    normalize_argos_package_dir_setting,
    run_argos_operation,
    uninstall_argos_packages,
    uninstall_argos_runtime,
)
from screen_translate.ui.pages.settings.common import Debouncer
from screen_translate.ui.widgets import InfoBannerCard, LLMProfileBar, OCRSetupConsole, load_qta_icon

from .shared import (
    argos_install_dir,
    confirm_directory_move,
    directory_has_content,
    format_bytes,
    move_directory_contents,
    paths_equivalent,
    refresh_translation_runtime,
)

logger = logging.getLogger(__name__)


class _ArgosRuntimeSignals(QObject):
    progress = pyqtSignal(str)
    finished = pyqtSignal(str, str, object)


class _ArgosRuntimeWorker(QRunnable):
    def __init__(
        self,
        action: str,
        runtime_dir: str,
        uv_mode: str,
        uv_dir: str,
        *,
        version: str = "latest",
        package_dir: str = "",
        pairs: list[tuple[str, str]] | None = None,
        remove_all: bool = False,
    ) -> None:
        super().__init__()
        self.action = action
        self.runtime_dir = runtime_dir
        self.uv_mode = uv_mode
        self.uv_dir = uv_dir
        self.version = version
        self.package_dir = package_dir
        self.pairs = list(pairs or [])
        self.remove_all = remove_all
        self.cancel = threading.Event()
        self.signals = _ArgosRuntimeSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        error = ""
        payload: object = None
        try:
            if self.action == "install":
                install_argos_runtime(
                    self.cancel,
                    self.signals.progress.emit,
                    self.runtime_dir,
                    version=self.version,
                    uv_mode=self.uv_mode,
                    uv_directory=self.uv_dir,
                )
            elif self.action == "uninstall":
                uninstall_argos_runtime(self.runtime_dir)
            elif self.action == "check_updates":
                payload = check_argos_runtime_update(
                    self.cancel,
                    self.signals.progress.emit,
                    custom_directory=self.runtime_dir,
                    target_version=self.version,
                )
            elif self.action == "uninstall_packs":
                removed = uninstall_argos_packages(
                    self.pairs,
                    remove_all=self.remove_all,
                    package_dir=self.package_dir,
                    custom_directory=self.runtime_dir,
                )
                payload = {"removed": removed}
            else:
                raise ValueError(f"Unsupported Argos runtime operation: {self.action}")
        except Exception as exc:
            error = str(exc)
        self.signals.finished.emit(self.action, error, payload)

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage


def _argos_runtime_custom_dir(dialog: SettingsPage) -> str:
    return str(dialog.s.get("argos_runtime_directory", ""))


def _argos_package_dir(dialog: SettingsPage) -> str:
    return str(argos_install_dir(dialog))


def _collect_installed_pairs(
    dialog: SettingsPage,
) -> tuple[list[SimpleNamespace], set[tuple[str, str]]]:
    """Return installed languages and translation pairs from the isolated runtime."""
    result = run_argos_operation(
        "info",
        package_dir=_argos_package_dir(dialog),
        custom_directory=_argos_runtime_custom_dir(dialog),
    )
    languages = result.get("languages", [])
    pairs = result.get("pairs", [])
    langs = [SimpleNamespace(code=str(code)) for code in languages if isinstance(code, str)]
    installed_pairs = {
        (str(pair[0]), str(pair[1]))
        for pair in pairs
        if isinstance(pair, list) and len(pair) == 2
    }
    return langs, installed_pairs


def collect_argos_versions() -> dict[str, object]:
    """Collect compatible Argos Translate versions off the UI thread."""
    cached_versions, cached_latest, is_fresh = read_cached_versions("Argos Translate")
    if is_fresh and cached_versions:
        return {"versions": cached_versions, "latest": cached_latest}
    try:
        versions = fetch_available_argos_versions()
        return {"versions": versions, "latest": versions[0] if versions else ARGOS_VERSION}
    except Exception:
        if cached_versions:
            return {"versions": cached_versions, "latest": cached_latest}
        return {"versions": [ARGOS_VERSION], "latest": ARGOS_VERSION}


def _populate_argos_versions(
    dialog: SettingsPage, versions: list[str], latest_version: str = ""
) -> None:
    combo: ComboBox | None = getattr(dialog, "_cb_argos_version", None)
    if combo is None:
        return
    current = str(
        combo.currentData()
        or dialog.s.get("argos_runtime_version", "latest")
        or "latest"
    )
    combo.blockSignals(True)
    try:
        combo.clear()
        combo.addItem("Latest", userData="latest")
        seen: set[str] = {"latest"}
        for ver in versions:
            cleaned = ver.strip()
            if not cleaned or cleaned in seen:
                continue
            seen.add(cleaned)
            label = f"{cleaned} (latest)" if latest_version and cleaned == latest_version else cleaned
            combo.addItem(label, userData=cleaned)
        if current not in seen:
            combo.addItem(current, userData=current)
        combo.setCurrentIndex(max(0, combo.findData(current)))
    finally:
        combo.blockSignals(False)


def apply_argos_versions(dialog: SettingsPage, payload: dict[str, object]) -> None:
    """Apply fetched Argos Translate versions on the UI thread."""
    raw_versions = payload.get("versions", [])
    versions = [str(v) for v in raw_versions if isinstance(v, str)] if isinstance(raw_versions, list) else []
    latest = str(payload.get("latest", "")).strip()
    if versions:
        _populate_argos_versions(dialog, versions, latest_version=latest)


def _on_argos_version_changed(dialog: SettingsPage) -> None:
    combo: ComboBox | None = getattr(dialog, "_cb_argos_version", None)
    if combo is None:
        return
    selected = str(combo.currentData() or "latest")
    dialog.s.set("argos_runtime_version", selected)


def collect_argos_info(dialog: SettingsPage) -> dict[str, object]:
    """Collect Argos Translate informational data off the UI thread."""
    raw_configured_dir = normalize_argos_package_dir_setting(
        str(dialog.s.get("argos_package_dir", ""))
    )
    package_dir = argos_package_dir_from_setting(raw_configured_dir)
    custom_dir = _argos_runtime_custom_dir(dialog)
    runtime_ready = argos_runtime_ready(custom_dir)
    installed_version = installed_argos_runtime_version(custom_dir) if runtime_ready else ""
    installed_pairs: set[tuple[str, str]] = set()
    installed_count = 0
    if runtime_ready:
        installed_languages, installed_pairs = _collect_installed_pairs(dialog)
        installed_count = len(installed_languages)
    size_bytes = argos_package_dir_size(str(package_dir))

    return {
        "installed_count": installed_count,
        "configured_dir": raw_configured_dir,
        "package_dir": str(package_dir),
        "size_bytes": size_bytes,
        "installed_pairs": installed_pairs,
        "runtime_ready": runtime_ready,
        "installed_version": installed_version,
        "runtime_dir": str(argos_runtime_directory(custom_dir)),
    }


def apply_argos_info(dialog: SettingsPage, payload: dict[str, object]) -> None:
    """Apply Argos Translate informational data on the UI thread."""
    raw_count = payload.get("installed_count", 0)
    installed_count = int(raw_count) if isinstance(raw_count, int | float | str) else 0
    configured_dir = str(payload.get("configured_dir", "")).strip()
    package_dir = str(payload.get("package_dir", "") or argos_package_dir_from_setting(configured_dir))
    raw_size = payload.get("size_bytes", 0)
    size_bytes = int(raw_size) if isinstance(raw_size, int | float | str) else 0
    installed_pairs = payload.get("installed_pairs", set())
    if not isinstance(installed_pairs, set):
        installed_pairs = set()

    dialog._lbl_argos_status.setText(f"Installed language packs: {installed_count}")
    ready = bool(payload.get("runtime_ready", False))
    installed_version = str(payload.get("installed_version", "")).strip()
    if ready:
        dialog._argos_runtime_error = ""
    runtime_error = str(getattr(dialog, "_argos_runtime_error", "") or "").strip()
    if runtime_error:
        dialog._lbl_argos_runtime_status.setText(f"Error: {runtime_error}")
    elif ready and installed_version:
        dialog._lbl_argos_runtime_status.setText(f"Installed (v{installed_version})")
    else:
        dialog._lbl_argos_runtime_status.setText("Installed" if ready else "Not installed")
    dialog._lbl_argos_runtime_path.setText(str(payload.get("runtime_dir", "")))
    dialog._btn_argos_install_runtime.setText("Reinstall Runtime" if ready else "Install Runtime")
    dialog._btn_argos_uninstall_runtime.setEnabled(ready)
    dialog._btn_argos_load_index.setEnabled(ready)
    dialog._btn_argos_cancel.setEnabled(
        bool(getattr(dialog, "_argos_install_process", None))
    )
    if not ready:
        dialog._argos_packages = []
        apply_argos_package_index(
            dialog,
            {"available_packages": [], "count": 0, "installed_pairs": set(), "runtime_ready": False},
        )
    dialog._lbl_argos_dir.setText(package_dir)
    if getattr(dialog, "_argos_dir_edit", None) is not None:
        dialog._argos_dir_edit.blockSignals(True)
        dialog._argos_dir_edit.setText(configured_dir)
        dialog._argos_dir_edit.blockSignals(False)
    if getattr(dialog, "_lbl_argos_installed_codes", None) is not None:
        dialog._lbl_argos_installed_codes.setText(
            format_bytes(size_bytes) if installed_count or size_bytes else "0 B"
        )
    dialog._argos_installed_pairs = installed_pairs
    refresh_argos_table_install_state(dialog)
    if ready and not getattr(dialog, "_argos_packages", []):
        loading: set[str] = getattr(dialog, "_translation_section_loading", set())
        loaded: set[str] = getattr(dialog, "_translation_section_loaded", set())
        if "argos_index" not in loading and "argos_index" not in loaded:
            _trigger_argos_index_refresh(dialog)


def collect_argos_package_index(dialog: SettingsPage) -> dict[str, object]:
    """Collect Argos package-index data off the UI thread."""
    custom_dir = _argos_runtime_custom_dir(dialog)
    if not argos_runtime_ready(custom_dir):
        return {
            "available_packages": [],
            "count": 0,
            "installed_pairs": set(),
            "runtime_ready": False,
        }
    result = run_argos_operation(
        "index",
        package_dir=_argos_package_dir(dialog),
        custom_directory=custom_dir,
        timeout=180,
    )
    available_packages = [
        SimpleNamespace(**item)
        for item in result.get("packages", [])
        if isinstance(item, dict)
    ]
    raw_pairs = result.get("pairs")
    if not isinstance(raw_pairs, list):
        info = run_argos_operation(
            "info",
            package_dir=_argos_package_dir(dialog),
            custom_directory=custom_dir,
        )
        raw_pairs = info.get("pairs", [])
    installed_pairs = {
        (str(pair[0]), str(pair[1]))
        for pair in raw_pairs
        if isinstance(pair, list) and len(pair) == 2
    }
    return {
        "available_packages": available_packages,
        "count": len(available_packages),
        "installed_pairs": installed_pairs,
    }


def apply_argos_package_index(dialog: SettingsPage, payload: dict[str, object]) -> None:
    """Apply Argos package-index data on the UI thread."""
    available_packages = payload.get("available_packages", [])
    if not isinstance(available_packages, list):
        available_packages = []
    if isinstance(payload.get("installed_pairs"), set):
        dialog._argos_installed_pairs = payload["installed_pairs"]
    dialog._argos_packages = available_packages
    raw_pkg_count = payload.get("count", len(available_packages))
    pkg_count = (
        int(raw_pkg_count)
        if isinstance(raw_pkg_count, int | float | str)
        else len(available_packages)
    )
    if payload.get("runtime_ready") is False:
        dialog._lbl_argos_index_status.setText(
            "Install the Argos runtime above to load available language packs."
        )
    else:
        dialog._lbl_argos_index_status.setText(
            f"Available online pack pairs: {pkg_count}"
        )
    rebuild_argos_packages_table(dialog)


def refresh_argos_info(dialog: SettingsPage) -> None:
    """Refresh Argos Translate informational labels."""
    try:
        payload = collect_argos_info(dialog)
        apply_argos_info(dialog, payload)
        if getattr(dialog, "_argos_dir_edit", None) is not None:
            dialog._argos_dir_edit.blockSignals(True)
            dialog._argos_dir_edit.setText(str(payload["configured_dir"]))
            dialog._argos_dir_edit.blockSignals(False)
    except Exception as exc:
        dialog._lbl_argos_status.setText("Argos Translate status unavailable")
        dialog._lbl_argos_dir.setText(f"Unavailable: {exc}")
        if getattr(dialog, "_lbl_argos_installed_codes", None) is not None:
            dialog._lbl_argos_installed_codes.setText("Unavailable")


def refresh_argos_installed_set(dialog: SettingsPage) -> None:
    """Cache installed Argos translation pairs for table state."""
    dialog._argos_installed_pairs = set()
    try:
        _langs, dialog._argos_installed_pairs = _collect_installed_pairs(dialog)
    except Exception as exc:
        logger.debug("Could not load Argos installed packages: %s", exc)
        return


def refresh_argos_package_index(dialog: SettingsPage) -> None:
    """Refresh the Argos package index and rebuild the table."""
    try:
        payload = collect_argos_package_index(dialog)
        apply_argos_package_index(dialog, payload)
        dialog._lbl_argos_index_status.setText(
            f"Available online pack pairs: {payload['count']}"
        )
    except Exception as exc:
        logger.warning("Failed to refresh Argos package index: %s", exc)
        dialog._lbl_argos_index_status.setText(
            f"Argos package index unavailable: {exc}"
        )


def open_argos_dir(dialog: SettingsPage) -> None:
    """Open the Argos package directory in the desktop file manager."""
    try:
        package_dir = argos_package_dir_from_setting(str(dialog.s.get("argos_package_dir", "")))
        package_dir.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(package_dir))):
            dialog._lbl_argos_install_runtime.setText(
                f"Could not open Argos package directory: {package_dir}"
            )
    except Exception as exc:
        dialog._lbl_argos_install_runtime.setText(
            f"Could not open Argos package directory: {exc}"
        )


def apply_argos_dir_change(dialog: SettingsPage, raw_value: str) -> None:
    """Persist a new Argos package directory and move existing content if needed."""
    cleaned = raw_value.strip()
    old_raw = normalize_argos_package_dir_setting(
        str(dialog.s.get("argos_package_dir", ""))
    )
    if cleaned == old_raw:
        return

    old_dir = argos_install_dir(dialog)
    new_dir = configure_argos_package_dir(cleaned)
    stored_value = (
        ""
        if not cleaned or paths_equivalent(new_dir, default_argos_package_dir())
        else str(new_dir)
    )

    if paths_equivalent(old_dir, new_dir):
        if getattr(dialog, "_argos_dir_edit", None) is not None:
            dialog._argos_dir_edit.blockSignals(True)
            dialog._argos_dir_edit.setText(stored_value)
            dialog._argos_dir_edit.blockSignals(False)
        if stored_value != old_raw or str(dialog.s.get("argos_package_dir", "")).strip() != stored_value:
            dialog.s.set("argos_package_dir", stored_value)
            _trigger_argos_info_refresh(dialog)
        return

    if directory_has_content(old_dir):
        confirmed = confirm_directory_move(
            dialog,
            title="Move Argos Packages",
            subject="Installed Argos language packages",
            source=old_dir,
            destination=new_dir,
        )
        if not confirmed:
            if getattr(dialog, "_argos_dir_edit", None) is not None:
                dialog._argos_dir_edit.blockSignals(True)
                dialog._argos_dir_edit.setText(old_raw)
                dialog._argos_dir_edit.blockSignals(False)
            return
        try:
            move_directory_contents(old_dir, new_dir)
        except Exception as exc:
            dialog._lbl_argos_install_runtime.setText(
                f"Could not move Argos packages: {exc}"
            )
            if getattr(dialog, "_argos_dir_edit", None) is not None:
                dialog._argos_dir_edit.blockSignals(True)
                dialog._argos_dir_edit.setText(old_raw)
                dialog._argos_dir_edit.blockSignals(False)
            configure_argos_package_dir(str(old_dir))
            return

    dialog.s.set("argos_package_dir", stored_value)
    if getattr(dialog, "_argos_dir_edit", None) is not None:
        dialog._argos_dir_edit.blockSignals(True)
        dialog._argos_dir_edit.setText(stored_value)
        dialog._argos_dir_edit.blockSignals(False)
    configure_argos_package_dir(str(new_dir))
    if dialog.controller.local_libretranslate_enabled():
        dialog.controller.stop_local_libretranslate_server()
        from screen_translate.ui.pages.settings.translation import _start_translation_section_load

        from .libre import collect_libre_local_info

        _start_translation_section_load(
            dialog,
            "libre_info",
            lambda: collect_libre_local_info(dialog),
        )
    _trigger_argos_info_refresh(dialog)
    refresh_translation_runtime(dialog)


def browse_argos_dir(dialog: SettingsPage) -> None:
    """Choose the Argos package directory."""
    current = str(argos_install_dir(dialog))
    chosen = QFileDialog.getExistingDirectory(
        dialog, "Choose Argos package directory", current
    )
    if not chosen:
        return
    apply_argos_dir_change(dialog, chosen)


def set_argos_busy(
    dialog: SettingsPage, busy: bool, status_text: str = ""
) -> None:
    """Update the Argos install UI busy state."""
    ready = argos_runtime_ready(_argos_runtime_custom_dir(dialog))
    runtime_dependent = {
        "_btn_argos_uninstall_runtime",
        "_btn_argos_load_index",
        "_btn_argos_download_selected",
        "_btn_argos_delete_all",
        "_btn_argos_select_all",
    }
    for widget_name in (
        "_btn_argos_refresh",
        "_btn_argos_load_index",
        "_btn_argos_download_selected",
        "_btn_argos_delete_all",
        "_btn_argos_select_all",
        "_btn_argos_open_dir",
        "_btn_argos_browse_dir",
        "_btn_argos_install_runtime",
        "_btn_argos_check_updates",
        "_btn_argos_uninstall_runtime",
        "_btn_argos_open_runtime_dir",
        "_cb_argos_version",
        "_le_argos_search",
        "_tbl_argos_packs",
    ):
        widget = getattr(dialog, widget_name, None)
        if widget is not None:
            widget.setEnabled((not busy) and (ready if widget_name in runtime_dependent else True))
    cancel_btn = getattr(dialog, "_btn_argos_cancel", None)
    if cancel_btn is not None:
        cancel_btn.setEnabled(
            busy and bool(getattr(dialog, "_argos_install_process", None))
        )
    if not busy:
        _update_argos_pack_action_buttons(dialog)
    if status_text:
        dialog._lbl_argos_install_runtime.setText(status_text)


def set_argos_runtime_busy(dialog: SettingsPage, busy: bool, status_text: str = "") -> None:
    """Update Argos runtime operation controls."""
    ready = argos_runtime_ready(_argos_runtime_custom_dir(dialog))
    runtime_dependent = {
        "_btn_argos_uninstall_runtime",
        "_btn_argos_load_index",
        "_btn_argos_download_selected",
        "_btn_argos_delete_all",
        "_btn_argos_select_all",
    }
    for widget_name in (
        "_btn_argos_install_runtime",
        "_btn_argos_check_updates",
        "_btn_argos_uninstall_runtime",
        "_btn_argos_open_runtime_dir",
        "_cb_argos_version",
        "_btn_argos_refresh",
        "_btn_argos_load_index",
        "_btn_argos_download_selected",
        "_btn_argos_delete_all",
        "_btn_argos_select_all",
        "_btn_argos_open_dir",
        "_btn_argos_browse_dir",
        "_le_argos_search",
        "_tbl_argos_packs",
    ):
        widget = getattr(dialog, widget_name, None)
        if widget is not None:
            widget.setEnabled((not busy) and (ready if widget_name in runtime_dependent else True))
    if getattr(dialog, "_btn_argos_runtime_cancel", None) is not None:
        dialog._btn_argos_runtime_cancel.setEnabled(
            busy and bool(getattr(dialog, "_argos_runtime_cancel_enabled", False))
        )
    if getattr(dialog, "_btn_argos_cancel", None) is not None:
        dialog._btn_argos_cancel.setEnabled(
            bool(getattr(dialog, "_argos_install_process", None))
        )
    if not busy:
        _update_argos_pack_action_buttons(dialog)
    if status_text:
        dialog._lbl_argos_runtime_status.setText(status_text)


def _append_argos_console(
    dialog: SettingsPage, message: str, *, auto_expand: bool = True
) -> None:
    """Append a progress/status line to the Argos setup console if built."""
    console = getattr(dialog, "_argos_runtime_console", None)
    if isinstance(console, OCRSetupConsole):
        console.append_line(message, auto_expand=auto_expand)


def _on_argos_runtime_progress(dialog: SettingsPage, message: str) -> None:
    dialog._lbl_argos_runtime_status.setText(message)
    _append_argos_console(dialog, message)


def _finish_argos_runtime(
    dialog: SettingsPage, action: str, error: str, payload: object = None
) -> None:
    dialog._argos_runtime_worker = None
    dialog._argos_runtime_cancel_enabled = False
    if error:
        dialog._argos_runtime_error = error
        set_argos_runtime_busy(dialog, False, f"Argos runtime operation failed: {error}")
        _append_argos_console(
            dialog, f"ERROR: {error}", auto_expand="cancel" not in error.lower()
        )
        _trigger_argos_info_refresh(dialog)
        refresh_translation_runtime(dialog)
        return
    dialog._argos_runtime_error = ""
    if action == "check_updates" and isinstance(payload, dict):
        apply_argos_versions(
            dialog,
            {
                "versions": payload.get("available_versions", []),
                "latest": payload.get("latest_version", ""),
            },
        )
        installed_ver = str(payload.get("installed_version", "")).strip()
        latest_ver = str(payload.get("latest_version", "")).strip()
        target_ver = str(payload.get("target_version", "")).strip()
        if not installed_ver:
            summary = f"Not installed · Latest compatible version: v{latest_ver}"
        elif payload.get("update_available"):
            summary = f"Update available: v{installed_ver} → v{target_ver}"
        else:
            summary = f"Up to date (v{installed_ver})"
        set_argos_runtime_busy(dialog, False, summary)
        _append_argos_console(dialog, f"✓ {summary}")
        return
    if action == "uninstall_packs":
        raw_removed = payload.get("removed", 0) if isinstance(payload, dict) else 0
        removed = int(raw_removed) if isinstance(raw_removed, int | float | str) else 0
        summary = f"Removed {removed} Argos language pack(s)."
        set_argos_runtime_busy(dialog, False, summary)
        _append_argos_console(dialog, f"✓ {summary}")
        dialog._lbl_argos_install_runtime.setText(summary)
        dialog.controller.invalidate_translation_backend_languages("Argos Translate")
        if dialog.controller.local_libretranslate_enabled():
            dialog.controller.stop_local_libretranslate_server()
            from screen_translate.ui.pages.settings.translation import _start_translation_section_load

            from .libre import collect_libre_local_info

            _start_translation_section_load(
                dialog, "libre_info", lambda: collect_libre_local_info(dialog)
            )
        dialog.controller.invalidate_translation_backend_languages("LibreTranslate")
        _trigger_argos_info_refresh(dialog)
        _trigger_argos_index_refresh(dialog)
        refresh_translation_runtime(dialog)
        return

    installed = argos_runtime_ready(_argos_runtime_custom_dir(dialog))
    summary = "Argos runtime installed successfully." if installed else "Argos runtime uninstalled."
    set_argos_runtime_busy(dialog, False, summary)
    _append_argos_console(dialog, f"✓ {summary}")
    _trigger_argos_info_refresh(dialog)
    if installed:
        _trigger_argos_index_refresh(dialog)
    else:
        dialog._argos_packages = []
        apply_argos_package_index(
            dialog,
            {"available_packages": [], "count": 0, "installed_pairs": set(), "runtime_ready": False},
        )
    refresh_translation_runtime(dialog)


def _selected_argos_version(dialog: SettingsPage) -> str:
    combo: ComboBox | None = getattr(dialog, "_cb_argos_version", None)
    if combo is not None:
        return str(combo.currentData() or "latest")
    return str(dialog.s.get("argos_runtime_version", "latest") or "latest")


def _start_argos_runtime_operation(
    dialog: SettingsPage,
    action: str,
    *,
    pairs: list[tuple[str, str]] | None = None,
    remove_all: bool = False,
) -> None:
    dialog._argos_runtime_error = ""
    worker = _ArgosRuntimeWorker(
        action,
        _argos_runtime_custom_dir(dialog),
        str(dialog.s.get("uv_mode", "app_only")),
        str(dialog.s.get("uv_directory", "")),
        version=_selected_argos_version(dialog),
        package_dir=_argos_package_dir(dialog),
        pairs=pairs,
        remove_all=remove_all,
    )
    worker.signals.progress.connect(lambda msg: _on_argos_runtime_progress(dialog, msg))
    worker.signals.finished.connect(
        lambda act, error, payload: _finish_argos_runtime(dialog, act, error, payload)
    )
    dialog._argos_runtime_worker = worker
    dialog._argos_runtime_cancel_enabled = action in {"install", "check_updates"}
    if action in {"install", "uninstall", "uninstall_packs"}:
        backend = dialog.controller._backends.get("Argos Translate")
        close = getattr(backend, "close", None)
        if callable(close):
            close()
    start_messages = {
        "install": "Preparing Argos runtime…",
        "uninstall": "Removing Argos runtime…",
        "check_updates": "Checking PyPI for Argos Translate updates…",
        "uninstall_packs": "Removing selected Argos language pack(s)…",
    }
    start_msg = start_messages.get(action, "Running Argos runtime operation…")
    set_argos_runtime_busy(dialog, True, start_msg)
    _append_argos_console(dialog, start_msg)
    dialog.controller._pool.start(worker)


def check_argos_updates_from_settings(dialog: SettingsPage) -> None:
    """Check PyPI for compatible Argos Translate runtime updates."""
    _start_argos_runtime_operation(dialog, "check_updates")


def cancel_argos_runtime_operation(dialog: SettingsPage) -> None:
    """Request cancellation of Argos runtime installation."""
    worker = getattr(dialog, "_argos_runtime_worker", None)
    if worker is not None and bool(getattr(dialog, "_argos_runtime_cancel_enabled", False)):
        worker.cancel.set()
        msg = "Canceling Argos runtime operation…"
        dialog._lbl_argos_runtime_status.setText(msg)
        _append_argos_console(dialog, msg, auto_expand=False)


def install_argos_runtime_from_settings(dialog: SettingsPage) -> None:
    """Install or repair the app-managed Argos runtime."""
    uv_mode = str(dialog.s.get("uv_mode", "app_only"))
    uv_dir = str(dialog.s.get("uv_directory", ""))
    if find_uv(mode=uv_mode, custom_directory=uv_dir) is None:
        if uv_mode.strip().lower() == "system":
            dialog._lbl_argos_runtime_status.setText(
                "System uv was not found on PATH. Install uv or switch uv mode in Settings → OCR."
            )
            return
        box = QMessageBox(dialog)
        box.setWindowTitle("Install uv for Screen Translate?")
        box.setText(
            "uv creates the isolated Python environment for Argos Translate. "
            "Download it using Astral's official installer and continue setup?\n\n"
            f"App data directory:\n{uv_directory(uv_dir)}"
        )
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
    _start_argos_runtime_operation(dialog, "install")


def uninstall_argos_runtime_from_settings(dialog: SettingsPage) -> None:
    """Uninstall the app-managed Argos Python runtime while retaining language packs."""
    path = argos_runtime_directory(_argos_runtime_custom_dir(dialog))
    box = QMessageBox(dialog)
    box.setWindowTitle("Uninstall Argos runtime?")
    box.setText(f"Remove the isolated Argos environment in:\n{path}\n\nInstalled language packs will be kept.")
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
    if box.exec() == QMessageBox.StandardButton.Yes:
        _start_argos_runtime_operation(dialog, "uninstall")


def open_argos_runtime_dir(dialog: SettingsPage) -> None:
    """Open the managed Argos runtime folder."""
    path = argos_runtime_directory(_argos_runtime_custom_dir(dialog))
    target = path if path.is_dir() else path.parent
    target.mkdir(parents=True, exist_ok=True)
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
        dialog._lbl_argos_runtime_status.setText(f"Could not open directory: {target}")


def set_progress(bar: QProgressBar | None, value: int, maximum: int) -> None:
    """Update a progress bar safely."""
    if bar is None:
        return
    bar.setMaximum(maximum)
    bar.setValue(value)


def handle_argos_process_output(dialog: SettingsPage) -> None:
    """Parse progress markers from the Argos install subprocess."""
    process: QProcess | None = getattr(dialog, "_argos_install_process", None)
    if process is None:
        return
    output = bytes(process.readAllStandardOutput()).decode(errors="replace")
    output += bytes(process.readAllStandardError()).decode(errors="replace")
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("RESULT:"):
            continue
        if stripped.startswith("STEP "):
            try:
                meta, description = stripped.split(":", 1)
                progress = meta.removeprefix("STEP ").strip()
                current_s, total_s = progress.split("/", 1)
                current = int(current_s)
                total = int(total_s)
                set_progress(getattr(dialog, "_argos_progress", None), current, total)
                dialog._lbl_argos_install_runtime.setText(description.strip())
            except Exception:
                dialog._lbl_argos_install_runtime.setText(stripped)
            _append_argos_console(dialog, stripped)
        else:
            dialog._lbl_argos_install_runtime.setText(stripped)
            _append_argos_console(dialog, stripped)


def finish_argos_install(
    dialog: SettingsPage, exit_code: int, exit_status: QProcess.ExitStatus
) -> None:
    """Handle completion of the Argos pack-install subprocess."""
    process: QProcess | None = getattr(dialog, "_argos_install_process", None)
    if process is None:
        return
    was_cancelled = bool(getattr(dialog, "_argos_install_cancelled", False))
    dialog._argos_install_process = None
    dialog._argos_install_cancelled = False

    if was_cancelled:
        set_progress(getattr(dialog, "_argos_progress", None), 0, 1)
        set_argos_busy(dialog, False, "Argos download canceled.")
        _append_argos_console(dialog, "Argos download canceled.", auto_expand=False)
        return

    if exit_status != QProcess.ExitStatus.NormalExit or exit_code != 0:
        stdout = bytes(process.readAllStandardOutput()).decode(errors="replace").strip()
        stderr = bytes(process.readAllStandardError()).decode(errors="replace").strip()
        details = stderr or stdout or f"Command failed with exit code {exit_code}."
        set_argos_busy(dialog, False, f"Argos pack install failed: {details}")
        _append_argos_console(dialog, f"ERROR: {details}")
        return

    set_progress(
        getattr(dialog, "_argos_progress", None),
        getattr(dialog, "_argos_progress_total", 0),
        getattr(dialog, "_argos_progress_total", 0) or 1,
    )
    set_argos_busy(dialog, False, "Argos pack installed successfully.")
    _append_argos_console(dialog, "✓ Argos pack installed successfully.")
    _trigger_argos_info_refresh(dialog)
    _trigger_argos_index_refresh(dialog)
    dialog.controller.invalidate_translation_backend_languages("Argos Translate")
    if dialog.controller.local_libretranslate_enabled():
        dialog.controller.stop_local_libretranslate_server()
        from .libre import refresh_libre_local_info

        refresh_libre_local_info(dialog)
    dialog.controller.invalidate_translation_backend_languages("LibreTranslate")
    refresh_translation_runtime(dialog)


def start_argos_install(
    dialog: SettingsPage, pairs: list[tuple[str, str]]
) -> None:
    """Install one or more Argos language packs via subprocess."""
    if not pairs:
        dialog._lbl_argos_install_runtime.setText("No Argos packs selected to install.")
        return

    if not argos_runtime_ready(_argos_runtime_custom_dir(dialog)):
        dialog._lbl_argos_install_runtime.setText("Install the Argos runtime before installing language packs.")
        return

    process = QProcess(dialog)
    process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
    process.readyReadStandardOutput.connect(lambda: handle_argos_process_output(dialog))
    process.readyReadStandardError.connect(lambda: handle_argos_process_output(dialog))
    process.finished.connect(
        lambda exit_code, exit_status: finish_argos_install(
            dialog, exit_code, exit_status
        )
    )
    dialog._argos_install_process = process
    dialog._argos_install_cancelled = False
    dialog.controller.invalidate_translation_backend_languages("Argos Translate")
    dialog._argos_progress_total = max(1, len(pairs) * 3)
    set_progress(
        getattr(dialog, "_argos_progress", None), 0, dialog._argos_progress_total
    )

    payload = json.dumps(
        {
            "package_dir": str(argos_install_dir(dialog)),
            "pairs": [[src, tgt] for src, tgt in pairs],
        }
    )
    command = [
        str(argos_runtime_python(_argos_runtime_custom_dir(dialog))),
        "-u",
        str(argos_worker_script(_argos_runtime_custom_dir(dialog))),
        json.dumps({"action": "install", **json.loads(payload)}),
    ]
    if len(pairs) == 1:
        src, tgt = pairs[0]
        start_msg = f"Installing Argos pack {src} → {tgt}…"
    else:
        start_msg = f"Installing {len(pairs)} Argos language packs…"
    set_argos_busy(dialog, True, start_msg)
    _append_argos_console(dialog, start_msg)
    process.start(command[0], command[1:])


def cancel_argos_install(dialog: SettingsPage) -> None:
    """Cancel the active Argos package install process."""
    process: QProcess | None = getattr(dialog, "_argos_install_process", None)
    if process is None:
        return
    dialog._argos_install_cancelled = True
    msg = "Canceling Argos download…"
    dialog._lbl_argos_install_runtime.setText(msg)
    _append_argos_console(dialog, msg, auto_expand=False)
    process.terminate()
    if not process.waitForFinished(1500):
        process.kill()


def install_argos_table_pack(
    dialog: SettingsPage, from_code: str, to_code: str
) -> None:
    """Install a specific Argos language pack from the packages table."""
    start_argos_install(dialog, [(from_code, to_code)])


def download_selected_argos_packs(dialog: SettingsPage) -> None:
    """Install the Argos language packs checked in the package table."""
    checked: set[tuple[str, str]] = getattr(dialog, "_argos_checked_pairs", set())
    selected = sorted((src, tgt) for src, tgt in checked if src and tgt)
    if not selected:
        dialog._lbl_argos_install_runtime.setText(
            "Select at least one language pack to download."
        )
        return
    start_argos_install(dialog, selected)


def _delete_argos_pack(dialog: SettingsPage, from_code: str, to_code: str) -> None:
    """Confirm and uninstall one installed Argos language pack."""
    box = MessageBox(
        "Delete Argos language pack?",
        f"Delete the installed Argos language pack for {from_code} → {to_code}?",
        dialog.window(),
    )
    box.yesButton.setText("Delete")
    box.cancelButton.setText("Cancel")
    if box.exec():
        _start_argos_runtime_operation(
            dialog, "uninstall_packs", pairs=[(from_code, to_code)]
        )


def delete_all_argos_packs(dialog: SettingsPage) -> None:
    """Confirm and uninstall all installed Argos language packs."""
    installed_pairs: set[tuple[str, str]] = getattr(
        dialog, "_argos_installed_pairs", set()
    )
    if not installed_pairs:
        dialog._lbl_argos_install_runtime.setText("No installed Argos language packs to delete.")
        return
    box = MessageBox(
        "Delete all Argos language packs?",
        f"Delete all {len(installed_pairs)} installed Argos language pack(s)?",
        dialog.window(),
    )
    box.yesButton.setText("Delete all")
    box.cancelButton.setText("Cancel")
    if box.exec():
        _start_argos_runtime_operation(dialog, "uninstall_packs", remove_all=True)


def _visible_checkable_argos_pairs(dialog: SettingsPage) -> list[tuple[str, str]]:
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return []
    pairs: list[tuple[str, str]] = []
    for row in range(table.rowCount()):
        if table.isRowHidden(row):
            continue
        check_item = table.item(row, 0)
        from_item = table.item(row, 1)
        to_item = table.item(row, 2)
        if check_item is None or from_item is None or to_item is None:
            continue
        if not (check_item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            continue
        pairs.append((from_item.text(), to_item.text()))
    return pairs


def _update_argos_pack_action_buttons(dialog: SettingsPage) -> None:
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    ready = argos_runtime_ready(_argos_runtime_custom_dir(dialog))
    checked: set[tuple[str, str]] = getattr(dialog, "_argos_checked_pairs", set())
    installed_pairs: set[tuple[str, str]] = getattr(
        dialog, "_argos_installed_pairs", set()
    )
    visible_checkable = _visible_checkable_argos_pairs(dialog)
    has_downloadable = False
    if table is not None:
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is not None and (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                has_downloadable = True
                break
    all_selected = bool(visible_checkable) and all(
        pair in checked for pair in visible_checkable
    )
    select_all_btn = getattr(dialog, "_btn_argos_select_all", None)
    if select_all_btn is not None:
        select_all_btn.setText("Clear selection" if all_selected else "Select all")
        select_all_btn.setEnabled(ready and bool(visible_checkable))
    download_btn = getattr(dialog, "_btn_argos_download_selected", None)
    if download_btn is not None:
        download_btn.setText(
            "Download selected packs" if has_downloadable else "No packs to download"
        )
        download_btn.setEnabled(ready and has_downloadable)
    delete_btn = getattr(dialog, "_btn_argos_delete_all", None)
    if delete_btn is not None:
        delete_btn.setEnabled(ready and bool(installed_pairs))


def _toggle_select_all_argos_packs(dialog: SettingsPage) -> None:
    checked: set[tuple[str, str]] = getattr(dialog, "_argos_checked_pairs", set())
    dialog._argos_checked_pairs = checked
    visible = _visible_checkable_argos_pairs(dialog)
    if visible and all(pair in checked for pair in visible):
        checked.difference_update(visible)
    else:
        checked.update(visible)
    refresh_argos_table_install_state(dialog)


def _on_argos_table_item_changed(dialog: SettingsPage, item: QTableWidgetItem) -> None:
    if item.column() != 0:
        return
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return
    from_item = table.item(item.row(), 1)
    to_item = table.item(item.row(), 2)
    if from_item is None or to_item is None:
        return
    pair = (from_item.text(), to_item.text())
    checked: set[tuple[str, str]] = getattr(dialog, "_argos_checked_pairs", set())
    dialog._argos_checked_pairs = checked
    if item.checkState() == Qt.CheckState.Checked:
        checked.add(pair)
    else:
        checked.discard(pair)
    _update_argos_pack_action_buttons(dialog)


def refresh_argos_table_install_state(dialog: SettingsPage) -> None:
    """Refresh checkbox, status, and action cell controls in the Argos packages table."""
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return
    installed_pairs: set[tuple[str, str]] = getattr(
        dialog, "_argos_installed_pairs", set()
    )
    checked_pairs: set[tuple[str, str]] = getattr(
        dialog, "_argos_checked_pairs", set()
    )
    checked_pairs.difference_update(installed_pairs)
    accent = themeColor()
    accent_brush = QBrush(accent)
    delete_icon = load_qta_icon("mdi6.delete-outline") if installed_pairs else None
    was_blocked = table.blockSignals(True)
    try:
        for row in range(table.rowCount()):
            check_item = table.item(row, 0)
            source_item = table.item(row, 1)
            target_item = table.item(row, 2)
            status_item = table.item(row, 3)
            action_item = table.item(row, 4)
            if (
                check_item is None
                or source_item is None
                or target_item is None
                or status_item is None
                or action_item is None
            ):
                continue
            pair = (source_item.text(), target_item.text())
            installed = pair in installed_pairs
            if installed:
                check_item.setFlags(Qt.ItemFlag.NoItemFlags)
                check_item.setCheckState(Qt.CheckState.Unchecked)
            else:
                check_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                check_item.setCheckState(
                    Qt.CheckState.Checked if pair in checked_pairs else Qt.CheckState.Unchecked
                )
            status_item.setText("Installed" if installed else "Available")
            if installed:
                action_item.setText("")
                action_item.setData(Qt.ItemDataRole.UserRole, False)
                delete_button = ToolButton(delete_icon, table)
                delete_button.setFixedSize(28, 28)
                delete_button.setToolTip("Delete this installed language pack")
                delete_button.clicked.connect(
                    lambda _checked=False, src=pair[0], tgt=pair[1]: _delete_argos_pack(
                        dialog, src, tgt
                    )
                )
                table.setCellWidget(row, 4, delete_button)
            else:
                table.removeCellWidget(row, 4)
                action_item.setText("Install")
                action_item.setForeground(accent_brush)
                action_item.setData(Qt.ItemDataRole.UserRole, True)
    finally:
        table.blockSignals(was_blocked)
    _update_argos_pack_action_buttons(dialog)


def filter_argos_packages_table(dialog: SettingsPage, text: str = "") -> None:
    """Filter visible Argos pack rows by language code or status."""
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return
    needle = text.strip().lower()
    was_updates_enabled = table.updatesEnabled()
    table.setUpdatesEnabled(False)
    try:
        for row in range(table.rowCount()):
            values: list[str] = []
            for column in (1, 2, 3):
                item = table.item(row, column)
                if item is not None:
                    values.append(item.text())
            haystack = " ".join(values).lower()
            table.setRowHidden(row, bool(needle) and needle not in haystack)
    finally:
        table.setUpdatesEnabled(was_updates_enabled)
    _update_argos_pack_action_buttons(dialog)


def _on_argos_table_cell_clicked(dialog: SettingsPage, row: int, column: int) -> None:
    """Handle clicks on the lightweight Install cell in column 4."""
    if column != 4:
        return
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return
    src_item = table.item(row, 1)
    tgt_item = table.item(row, 2)
    act_item = table.item(row, 4)
    if src_item is None or tgt_item is None or act_item is None:
        return
    if not bool(act_item.data(Qt.ItemDataRole.UserRole)):
        return
    install_argos_table_pack(dialog, src_item.text(), tgt_item.text())


def rebuild_argos_packages_table(dialog: SettingsPage) -> None:
    """Rebuild the Argos language-packs table cleanly with OCR-style checkboxes and actions."""
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return
    packages = getattr(dialog, "_argos_packages", [])

    sorting = table.isSortingEnabled()
    table.setUpdatesEnabled(False)
    table.setSortingEnabled(False)
    was_blocked = table.blockSignals(True)
    try:
        table.setRowCount(len(packages))
        for row, pkg in enumerate(packages):
            from_code = str(getattr(pkg, "from_code", "")).strip()
            to_code = str(getattr(pkg, "to_code", "")).strip()
            check_item = QTableWidgetItem()
            check_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check_item.setCheckState(Qt.CheckState.Unchecked)
            from_item = QTableWidgetItem(from_code)
            from_item.setData(Qt.ItemDataRole.UserRole, (from_code, to_code))
            from_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            to_item = QTableWidgetItem(to_code)
            to_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            status_item = QTableWidgetItem("")
            status_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            action_item = QTableWidgetItem("Install")
            action_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, 0, check_item)
            table.setItem(row, 1, from_item)
            table.setItem(row, 2, to_item)
            table.setItem(row, 3, status_item)
            table.setItem(row, 4, action_item)

        refresh_argos_table_install_state(dialog)
        search_widget = getattr(dialog, "_le_argos_search", None)
        search_text = search_widget.text() if isinstance(search_widget, LineEdit) else ""
        filter_argos_packages_table(dialog, search_text)
    finally:
        table.blockSignals(was_blocked)
        table.setSortingEnabled(sorting)
        table.setUpdatesEnabled(True)


def _trigger_argos_info_refresh(dialog: SettingsPage) -> None:
    from screen_translate.ui.pages.settings.translation import _start_translation_section_load

    _start_translation_section_load(dialog, "argos_info", lambda: collect_argos_info(dialog))


def _refresh_argos_info_clicked(dialog: SettingsPage) -> None:
    dialog._argos_runtime_error = ""
    _trigger_argos_info_refresh(dialog)


def _trigger_argos_index_refresh(dialog: SettingsPage) -> None:
    from screen_translate.ui.pages.settings.translation import _start_translation_section_load

    dialog._lbl_argos_index_status.setText("Refreshing package index…")
    _start_translation_section_load(dialog, "argos_index", lambda: collect_argos_package_index(dialog))


def build_argos_section(dialog: SettingsPage) -> QWidget:
    """Build the Argos Translate settings section."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(12)

    grp_argos, fl_argos = dialog._group_form("Argos Translate")
    argos_banner = InfoBannerCard(
        "Argos Translate",
        "Direct offline backend running in an isolated Python runtime. Screen Translate talks to installed "
        "Argos language packs without an HTTP server. Use LibreTranslate for a local or remote API workflow.",
        page,
    )
    layout.addWidget(argos_banner)

    dialog._argos_profile_bar = LLMProfileBar(
        "Argos Translate profiles",
        empty_placeholder="No profiles yet (using default Argos Translate entry)",
        parent=page,
    )
    layout.addWidget(dialog._argos_profile_bar)

    lbl_argos = QLabel(
        "Argos Translate is the offline backend. It uses installed language packs and "
        "does not use network proxy settings."
    )
    lbl_argos.setWordWrap(True)
    fl_argos.addRow(lbl_argos)
    def _expanding_label(text: str = "", *, selectable: bool = False) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        if selectable:
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    raw_setting = str(dialog.s.get("argos_package_dir", "")).strip()
    raw_configured_dir = normalize_argos_package_dir_setting(raw_setting)
    if raw_setting and not raw_configured_dir:
        dialog.s.set("argos_package_dir", "")
    dialog._lbl_argos_status = QLabel()
    dialog._lbl_argos_dir = _expanding_label(selectable=True)
    dialog._argos_dir_edit = LineEdit()
    dialog._argos_dir_edit.setText(raw_configured_dir)
    dialog._argos_dir_edit.setPlaceholderText(
        "Follows app-managed uv location (or default app data)"
    )
    dialog._argos_dir_edit.editingFinished.connect(
        lambda: apply_argos_dir_change(dialog, dialog._argos_dir_edit.text())
    )
    dialog._lbl_argos_installed_codes = QLabel()
    dialog._lbl_argos_installed_codes.setWordWrap(True)
    dialog._btn_argos_refresh = PushButton("Refresh Installed Info")
    dialog._btn_argos_refresh.clicked.connect(
        lambda: _refresh_argos_info_clicked(dialog)
    )
    fl_argos.addRow("Status:", dialog._lbl_argos_status)
    fl_argos.addRow("Active package directory:", dialog._lbl_argos_dir)
    dir_row = QHBoxLayout()
    dialog._btn_argos_browse_dir = PushButton("Browse")
    dialog._btn_argos_browse_dir.clicked.connect(lambda: browse_argos_dir(dialog))
    dialog._btn_argos_open_dir = PushButton("Open Package Folder")
    dialog._btn_argos_open_dir.clicked.connect(lambda: open_argos_dir(dialog))
    dir_row.addWidget(dialog._argos_dir_edit, 1)
    dir_row.addWidget(dialog._btn_argos_browse_dir)
    dir_row.addWidget(dialog._btn_argos_open_dir)
    fl_argos.addRow("Configured directory:", dir_row)
    fl_argos.addRow("Disk usage:", dialog._lbl_argos_installed_codes)
    fl_argos.addRow("", dialog._btn_argos_refresh)
    layout.addWidget(grp_argos)

    runtime_group, runtime_form = dialog._group_form("Managed Argos Runtime")
    runtime_form.addRow(
        QLabel("Argos and its dependencies run in a separate app-managed Python environment.")
    )
    dialog._lbl_argos_runtime_status = _expanding_label("Checking…")
    dialog._lbl_argos_runtime_path = _expanding_label(
        str(argos_runtime_directory(_argos_runtime_custom_dir(dialog))),
        selectable=True,
    )
    runtime_form.addRow("Status:", dialog._lbl_argos_runtime_status)
    runtime_form.addRow("Runtime directory:", dialog._lbl_argos_runtime_path)
    dialog._cb_argos_version = ComboBox()
    dialog._cb_argos_version.setObjectName("argos_runtime_version")
    cached_versions, cached_latest, _ = read_cached_versions("Argos Translate")
    _populate_argos_versions(dialog, cached_versions or [ARGOS_VERSION], latest_version=cached_latest)
    saved_version = str(dialog.s.get("argos_runtime_version", "latest") or "latest")
    if dialog._cb_argos_version.findData(saved_version) < 0:
        dialog._cb_argos_version.addItem(saved_version, userData=saved_version)
    dialog._cb_argos_version.setCurrentIndex(max(0, dialog._cb_argos_version.findData(saved_version)))
    dialog._cb_argos_version.currentIndexChanged.connect(lambda _idx: _on_argos_version_changed(dialog))
    runtime_form.addRow("Version:", dialog._cb_argos_version)
    runtime_buttons = QHBoxLayout()
    dialog._btn_argos_install_runtime = PushButton("Install Runtime")
    dialog._btn_argos_install_runtime.clicked.connect(lambda: install_argos_runtime_from_settings(dialog))
    dialog._btn_argos_check_updates = PushButton("Check for updates")
    dialog._btn_argos_check_updates.clicked.connect(lambda: check_argos_updates_from_settings(dialog))
    dialog._btn_argos_uninstall_runtime = PushButton("Uninstall Runtime")
    dialog._btn_argos_uninstall_runtime.setEnabled(False)
    dialog._btn_argos_uninstall_runtime.clicked.connect(lambda: uninstall_argos_runtime_from_settings(dialog))
    dialog._btn_argos_open_runtime_dir = PushButton("Open Folder")
    dialog._btn_argos_open_runtime_dir.clicked.connect(lambda: open_argos_runtime_dir(dialog))
    dialog._btn_argos_runtime_cancel = PushButton("Cancel")
    dialog._btn_argos_runtime_cancel.setEnabled(False)
    dialog._btn_argos_runtime_cancel.clicked.connect(lambda: cancel_argos_runtime_operation(dialog))
    for button in (
        dialog._btn_argos_install_runtime,
        dialog._btn_argos_check_updates,
        dialog._btn_argos_uninstall_runtime,
        dialog._btn_argos_open_runtime_dir,
        dialog._btn_argos_runtime_cancel,
    ):
        runtime_buttons.addWidget(button)
    runtime_form.addRow(runtime_buttons)
    dialog._argos_runtime_console = OCRSetupConsole("Argos setup output", runtime_group)
    runtime_form.addRow(dialog._argos_runtime_console)
    layout.addWidget(runtime_group)

    dialog._argos_checked_pairs = set()
    grp_argos_manage, fl_argos_manage = dialog._group_form(
        "Manage Argos Language Packs"
    )
    lbl_manage = BodyLabel(
        "Use the Argos package index to download or delete offline translation packs for the "
        "direct Argos backend. Select packs or click Install / Delete in the table below."
    )
    lbl_manage.setWordWrap(True)
    fl_argos_manage.addRow(lbl_manage)
    dialog._lbl_argos_index_status = _expanding_label(
        "Install the Argos runtime above to load available language packs."
    )
    fl_argos_manage.addRow("Index status:", dialog._lbl_argos_index_status)

    dialog._le_argos_search = LineEdit()
    dialog._le_argos_search.setPlaceholderText(
        "Search by source code, target code, or status…"
    )
    _argos_search_debouncer = Debouncer(
        dialog._le_argos_search,
        150,
        lambda: filter_argos_packages_table(dialog, dialog._le_argos_search.text()),
    )
    dialog._le_argos_search.textChanged.connect(_argos_search_debouncer.trigger)
    search_row = QHBoxLayout()
    search_row.setContentsMargins(0, 0, 0, 0)
    search_row.addWidget(dialog._le_argos_search, 1)
    dialog._btn_argos_select_all = PushButton("Select all")
    dialog._btn_argos_select_all.setEnabled(False)
    dialog._btn_argos_select_all.clicked.connect(
        lambda: _toggle_select_all_argos_packs(dialog)
    )
    search_row.addWidget(dialog._btn_argos_select_all)
    fl_argos_manage.addRow("Search:", search_row)

    button_row = QHBoxLayout()
    dialog._btn_argos_load_index = PushButton("Refresh Package Index")
    dialog._btn_argos_load_index.clicked.connect(
        lambda: _trigger_argos_index_refresh(dialog)
    )
    dialog._btn_argos_download_selected = PushButton("Download selected packs")
    dialog._btn_argos_download_selected.setEnabled(False)
    dialog._btn_argos_download_selected.clicked.connect(
        lambda: download_selected_argos_packs(dialog)
    )
    dialog._btn_argos_delete_all = PushButton("Delete installed packs")
    dialog._btn_argos_delete_all.setEnabled(False)
    dialog._btn_argos_delete_all.clicked.connect(
        lambda: delete_all_argos_packs(dialog)
    )
    dialog._btn_argos_cancel = PushButton("Stop Download")
    dialog._btn_argos_cancel.setEnabled(False)
    dialog._btn_argos_cancel.clicked.connect(lambda: cancel_argos_install(dialog))
    button_row.addWidget(dialog._btn_argos_load_index)
    button_row.addWidget(dialog._btn_argos_download_selected)
    button_row.addWidget(dialog._btn_argos_delete_all)
    button_row.addWidget(dialog._btn_argos_cancel)
    button_row.addStretch(1)
    fl_argos_manage.addRow(button_row)

    dialog._argos_progress = QProgressBar()
    dialog._argos_progress.setTextVisible(True)
    dialog._argos_progress.setValue(0)
    fl_argos_manage.addRow("Progress:", dialog._argos_progress)
    dialog._lbl_argos_install_runtime = _expanding_label()
    fl_argos_manage.addRow("Runtime:", dialog._lbl_argos_install_runtime)

    dialog._tbl_argos_packs = TableWidget()
    dialog._tbl_argos_packs.setBorderVisible(True)
    dialog._tbl_argos_packs.setBorderRadius(8)
    dialog._tbl_argos_packs.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    dialog._tbl_argos_packs.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
    dialog._tbl_argos_packs.setRowCount(0)
    dialog._tbl_argos_packs.setColumnCount(5)
    dialog._tbl_argos_packs.setHorizontalHeaderLabels(
        ["Download", "From", "To", "Status", "Action"]
    )
    dialog._tbl_argos_packs.verticalHeader().setVisible(False)
    header = dialog._tbl_argos_packs.horizontalHeader()
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
    dialog._tbl_argos_packs.setMinimumHeight(440)
    dialog._tbl_argos_packs.cellClicked.connect(
        lambda row, col: _on_argos_table_cell_clicked(dialog, row, col)
    )
    dialog._tbl_argos_packs.itemChanged.connect(
        lambda item: _on_argos_table_item_changed(dialog, item)
    )
    layout.addWidget(grp_argos_manage)
    layout.addWidget(dialog._tbl_argos_packs, 1)

    argos_state: dict[str, Any] = {"idx": -1, "loading": False}

    def _argos_profiles() -> list[dict[str, Any]]:
        return normalize_argos_profiles(dialog.s.get("argos_profiles", []))

    def _save_active_argos_profile(*_args: object) -> None:
        if argos_state["loading"]:
            return
        rows = _argos_profiles()
        idx = int(argos_state["idx"])
        if not (0 <= idx < len(rows)):
            return
        pkg_dir = dialog._argos_dir_edit.text().strip()
        rt_dir = str(dialog.s.get("argos_runtime_directory", "")).strip()
        updated = {**rows[idx], "package_dir": pkg_dir, "runtime_directory": rt_dir}
        if updated != rows[idx]:
            rows[idx] = updated
            dialog.s.set("argos_profiles", rows)
            refresh_translation_runtime(dialog)

    def _sync_argos_profile_ui(*, initial: bool = False) -> None:
        rows = _argos_profiles()
        if initial and rows:
            active_name = str(dialog.s.get("engine", "")).strip()
            argos_state["idx"] = next(
                (i for i, p in enumerate(rows) if str(p.get("name", "")).strip() == active_name),
                0,
            )
        elif not rows:
            argos_state["idx"] = -1
        else:
            argos_state["idx"] = max(0, min(int(argos_state["idx"]), len(rows) - 1))

        idx = int(argos_state["idx"])
        dialog._argos_profile_bar.set_profiles([str(p["name"]) for p in rows], idx)
        if not (0 <= idx < len(rows)):
            return

        src = rows[idx]
        argos_state["loading"] = True
        try:
            dialog._argos_dir_edit.setText(str(src.get("package_dir", "")))
        finally:
            argos_state["loading"] = False

    def _on_argos_select(index: int) -> None:
        argos_state["idx"] = index
        _sync_argos_profile_ui()

    def _on_argos_add() -> None:
        rows = _argos_profiles()
        new_name = unique_profile_name("Argos Profile", rows, reserved=RESERVED_TRANSLATION_NAMES)
        pkg_dir = dialog._argos_dir_edit.text().strip() if not rows else ""
        rt_dir = str(dialog.s.get("argos_runtime_directory", "")).strip()
        rows.append(
            {
                "id": uuid.uuid4().hex[:12],
                "name": new_name,
                "package_dir": pkg_dir,
                "runtime_directory": rt_dir,
            }
        )
        dialog.s.set("argos_profiles", rows)
        argos_state["idx"] = len(rows) - 1
        _sync_argos_profile_ui()
        refresh_translation_runtime(dialog)
        dialog._argos_profile_bar.focus_name_editor()

    def _on_argos_duplicate() -> None:
        rows = _argos_profiles()
        idx = int(argos_state["idx"])
        if 0 <= idx < len(rows):
            src = dict(rows[idx])
            base_name = f"{src.get('name', 'Argos')} Copy"
        else:
            src = {
                "package_dir": dialog._argos_dir_edit.text().strip(),
                "runtime_directory": str(dialog.s.get("argos_runtime_directory", "")).strip(),
            }
            base_name = "Argos Copy"
        unique_name = unique_profile_name(base_name, rows, reserved=RESERVED_TRANSLATION_NAMES)
        rows.append({**src, "id": uuid.uuid4().hex[:12], "name": unique_name})
        dialog.s.set("argos_profiles", rows)
        argos_state["idx"] = len(rows) - 1
        _sync_argos_profile_ui()
        refresh_translation_runtime(dialog)
        dialog._argos_profile_bar.focus_name_editor()

    def _on_argos_rename(raw_name: str) -> None:
        rows = _argos_profiles()
        idx = int(argos_state["idx"])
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
            if dialog._argos_profile_bar.ed_name.text() != old_name:
                _sync_argos_profile_ui()
            return
        rows[idx] = {**rows[idx], "name": unique_name}
        dialog.s.set("argos_profiles", rows)
        if str(dialog.s.get("engine", "")).strip() == old_name:
            dialog.s.set("engine", unique_name)
        _sync_argos_profile_ui()
        refresh_translation_runtime(dialog)

    def _on_argos_delete() -> None:
        rows = _argos_profiles()
        idx = int(argos_state["idx"])
        if not (0 <= idx < len(rows)):
            return
        removed_name = str(rows[idx].get("name", ""))
        rows.pop(idx)
        dialog.s.set("argos_profiles", rows)
        if str(dialog.s.get("engine", "")).strip() == removed_name:
            fallback = str(rows[0]["name"]) if rows else "Argos Translate"
            dialog.s.set("engine", fallback)
        argos_state["idx"] = min(idx, len(rows) - 1) if rows else -1
        _sync_argos_profile_ui()
        refresh_translation_runtime(dialog)

    dialog._argos_dir_edit.editingFinished.connect(_save_active_argos_profile)
    dialog._argos_profile_bar.profile_selected.connect(_on_argos_select)
    dialog._argos_profile_bar.add_requested.connect(_on_argos_add)
    dialog._argos_profile_bar.duplicate_requested.connect(_on_argos_duplicate)
    dialog._argos_profile_bar.name_changed.connect(_on_argos_rename)
    dialog._argos_profile_bar.delete_requested.connect(_on_argos_delete)
    _sync_argos_profile_ui(initial=True)
    return page
