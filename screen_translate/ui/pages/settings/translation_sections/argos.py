"""Argos Translate settings section and helpers."""

from __future__ import annotations

import json
import logging
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QProcess, QRunnable, Qt, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QBrush, QColor, QDesktopServices
from PyQt6.QtWidgets import (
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
    LineEdit,
    PushButton,
    TableWidget,
    themeColor,
)

from screen_translate.core.ocr.uv_runtime import find_uv, uv_directory
from screen_translate.core.translation.argos_backend import (
    argos_package_dir_from_setting,
    argos_package_dir_size,
    argos_runtime_directory,
    argos_runtime_python,
    argos_runtime_ready,
    argos_worker_script,
    configure_argos_package_dir,
    default_argos_package_dir,
    install_argos_runtime,
    normalize_argos_package_dir_setting,
    run_argos_operation,
    uninstall_argos_runtime,
)
from screen_translate.ui.widgets import InfoBannerCard, OCRSetupConsole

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
    finished = pyqtSignal(str)


class _ArgosRuntimeWorker(QRunnable):
    def __init__(self, action: str, runtime_dir: str, uv_mode: str, uv_dir: str) -> None:
        super().__init__()
        self.action = action
        self.runtime_dir = runtime_dir
        self.uv_mode = uv_mode
        self.uv_dir = uv_dir
        self.cancel = threading.Event()
        self.signals = _ArgosRuntimeSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        error = ""
        try:
            if self.action == "install":
                install_argos_runtime(
                    self.cancel,
                    self.signals.progress.emit,
                    self.runtime_dir,
                    uv_mode=self.uv_mode,
                    uv_directory=self.uv_dir,
                )
            elif self.action == "uninstall":
                uninstall_argos_runtime(self.runtime_dir)
            else:
                raise ValueError(f"Unsupported Argos runtime operation: {self.action}")
        except Exception as exc:
            error = str(exc)
        self.signals.finished.emit(error)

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


def collect_argos_info(dialog: SettingsPage) -> dict[str, object]:
    """Collect Argos Translate informational data off the UI thread."""
    raw_configured_dir = normalize_argos_package_dir_setting(
        str(dialog.s.get("argos_package_dir", ""))
    )
    package_dir = argos_package_dir_from_setting(raw_configured_dir)
    custom_dir = _argos_runtime_custom_dir(dialog)
    runtime_ready = argos_runtime_ready(custom_dir)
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
    if ready:
        dialog._argos_runtime_error = ""
    runtime_error = str(getattr(dialog, "_argos_runtime_error", "") or "").strip()
    if runtime_error:
        dialog._lbl_argos_runtime_status.setText(f"Error: {runtime_error}")
    else:
        dialog._lbl_argos_runtime_status.setText("Installed" if ready else "Not installed")
    dialog._lbl_argos_runtime_path.setText(str(payload.get("runtime_dir", "")))
    dialog._btn_argos_install_runtime.setText("Reinstall Runtime" if ready else "Install Runtime")
    dialog._btn_argos_uninstall_runtime.setEnabled(ready)
    dialog._btn_argos_load_index.setEnabled(ready)
    dialog._btn_argos_install_all.setEnabled(ready)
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
    info = run_argos_operation(
        "info",
        package_dir=_argos_package_dir(dialog),
        custom_directory=custom_dir,
    )
    installed_pairs = {
        (str(pair[0]), str(pair[1]))
        for pair in info.get("pairs", [])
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
        "_btn_argos_install_all",
    }
    for widget_name in (
        "_btn_argos_refresh",
        "_btn_argos_load_index",
        "_btn_argos_install_all",
        "_btn_argos_open_dir",
        "_btn_argos_browse_dir",
        "_btn_argos_install_runtime",
        "_btn_argos_uninstall_runtime",
        "_btn_argos_browse_runtime_dir",
        "_btn_argos_open_runtime_dir",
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
    if status_text:
        dialog._lbl_argos_install_runtime.setText(status_text)


def set_argos_runtime_busy(dialog: SettingsPage, busy: bool, status_text: str = "") -> None:
    """Update Argos runtime operation controls."""
    ready = argos_runtime_ready(_argos_runtime_custom_dir(dialog))
    runtime_dependent = {
        "_btn_argos_uninstall_runtime",
        "_btn_argos_load_index",
        "_btn_argos_install_all",
    }
    for widget_name in (
        "_btn_argos_install_runtime",
        "_btn_argos_uninstall_runtime",
        "_btn_argos_browse_runtime_dir",
        "_btn_argos_open_runtime_dir",
        "_btn_argos_refresh",
        "_btn_argos_load_index",
        "_btn_argos_install_all",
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


def _finish_argos_runtime(dialog: SettingsPage, error: str) -> None:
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


def _start_argos_runtime_operation(dialog: SettingsPage, action: str) -> None:
    dialog._argos_runtime_error = ""
    worker = _ArgosRuntimeWorker(
        action,
        _argos_runtime_custom_dir(dialog),
        str(dialog.s.get("uv_mode", "auto")),
        str(dialog.s.get("uv_directory", "")),
    )
    worker.signals.progress.connect(lambda msg: _on_argos_runtime_progress(dialog, msg))
    worker.signals.finished.connect(lambda error: _finish_argos_runtime(dialog, error))
    dialog._argos_runtime_worker = worker
    dialog._argos_runtime_cancel_enabled = action == "install"
    backend = dialog.controller._backends.get("Argos Translate")
    close = getattr(backend, "close", None)
    if callable(close):
        close()
    start_msg = "Preparing Argos runtime…" if action == "install" else "Removing Argos runtime…"
    set_argos_runtime_busy(dialog, True, start_msg)
    _append_argos_console(dialog, start_msg)
    dialog.controller._pool.start(worker)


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
    uv_mode = str(dialog.s.get("uv_mode", "auto"))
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


def browse_argos_runtime_dir(dialog: SettingsPage) -> None:
    """Choose the parent directory for the managed Argos runtime."""
    current = str(argos_runtime_directory(_argos_runtime_custom_dir(dialog)).parent)
    chosen = QFileDialog.getExistingDirectory(dialog, "Choose Argos Runtime Directory", current)
    if chosen:
        old_runtime = argos_runtime_directory(_argos_runtime_custom_dir(dialog))
        new_runtime = argos_runtime_directory(chosen)
        if paths_equivalent(old_runtime, new_runtime):
            dialog.s.set("argos_runtime_directory", chosen)
            dialog._lbl_argos_runtime_path.setText(str(new_runtime))
            refresh_translation_runtime(dialog)
            return
        if directory_has_content(old_runtime):
            if not confirm_directory_move(
                dialog,
                title="Move Argos Runtime",
                subject="The managed Argos Python runtime",
                source=old_runtime,
                destination=new_runtime,
            ):
                return
            try:
                backend = dialog.controller._backends.get("Argos Translate")
                close = getattr(backend, "close", None)
                if callable(close):
                    close()
                move_directory_contents(old_runtime, new_runtime)
            except Exception as exc:
                dialog._lbl_argos_runtime_status.setText(f"Could not move Argos runtime: {exc}")
                return
        dialog.s.set("argos_runtime_directory", chosen)
        dialog._lbl_argos_runtime_path.setText(str(new_runtime))
        _trigger_argos_info_refresh(dialog)
        refresh_translation_runtime(dialog)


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


def install_all_argos_packs(dialog: SettingsPage) -> None:
    """Install every Argos language pack shown in the package table."""
    packages = getattr(dialog, "_argos_packages", [])
    installed_pairs: set[tuple[str, str]] = getattr(
        dialog, "_argos_installed_pairs", set()
    )
    pairs = [
        (
            str(getattr(pkg, "from_code", "")).strip(),
            str(getattr(pkg, "to_code", "")).strip(),
        )
        for pkg in packages
        if (
            str(getattr(pkg, "from_code", "")).strip(),
            str(getattr(pkg, "to_code", "")).strip(),
        )
        not in installed_pairs
    ]
    pairs = [(src, tgt) for src, tgt in pairs if src and tgt]
    start_argos_install(dialog, pairs)


def refresh_argos_table_install_state(dialog: SettingsPage) -> None:
    """Refresh installed-state labels and action cell styling in the Argos packages table."""
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return
    installed_pairs: set[tuple[str, str]] = getattr(
        dialog, "_argos_installed_pairs", set()
    )
    accent = themeColor()
    disabled_brush = QBrush(QColor(128, 128, 128))
    accent_brush = QBrush(accent)
    for row in range(table.rowCount()):
        source_item = table.item(row, 0)
        target_item = table.item(row, 1)
        status_item = table.item(row, 2)
        action_item = table.item(row, 3)
        if source_item is None or target_item is None or status_item is None or action_item is None:
            continue
        pair = (source_item.text(), target_item.text())
        installed = pair in installed_pairs
        status_item.setText("Installed" if installed else "Available")
        action_item.setText("Installed" if installed else "Install")
        action_item.setForeground(disabled_brush if installed else accent_brush)
        action_item.setData(Qt.ItemDataRole.UserRole, not installed)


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
            for column in range(3):
                item = table.item(row, column)
                if item is not None:
                    values.append(item.text())
            haystack = " ".join(values).lower()
            table.setRowHidden(row, bool(needle) and needle not in haystack)
    finally:
        table.setUpdatesEnabled(was_updates_enabled)


def _on_argos_table_cell_clicked(dialog: SettingsPage, row: int, column: int) -> None:
    """Handle clicks on the lightweight Install cell in column 3."""
    if column != 3:
        return
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return
    src_item = table.item(row, 0)
    tgt_item = table.item(row, 1)
    act_item = table.item(row, 3)
    if src_item is None or tgt_item is None or act_item is None:
        return
    if not bool(act_item.data(Qt.ItemDataRole.UserRole)):
        return
    install_argos_table_pack(dialog, src_item.text(), tgt_item.text())


def rebuild_argos_packages_table(dialog: SettingsPage) -> None:
    """Rebuild the Argos language-packs table cleanly with lightweight items."""
    table: TableWidget | None = getattr(dialog, "_tbl_argos_packs", None)
    if table is None:
        return
    packages = getattr(dialog, "_argos_packages", [])

    sorting = table.isSortingEnabled()
    table.setUpdatesEnabled(False)
    table.setSortingEnabled(False)
    try:
        table.setRowCount(len(packages))
        for row, pkg in enumerate(packages):
            from_code = str(getattr(pkg, "from_code", "")).strip()
            to_code = str(getattr(pkg, "to_code", "")).strip()
            table.setItem(row, 0, QTableWidgetItem(from_code))
            table.setItem(row, 1, QTableWidgetItem(to_code))
            table.setItem(row, 2, QTableWidgetItem(""))
            action_item = QTableWidgetItem("Install")
            action_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, 3, action_item)

        refresh_argos_table_install_state(dialog)
        search_widget = getattr(dialog, "_le_argos_search", None)
        search_text = search_widget.text() if isinstance(search_widget, LineEdit) else ""
        filter_argos_packages_table(dialog, search_text)
    finally:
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
    runtime_buttons = QHBoxLayout()
    dialog._btn_argos_install_runtime = PushButton("Install Runtime")
    dialog._btn_argos_install_runtime.clicked.connect(lambda: install_argos_runtime_from_settings(dialog))
    dialog._btn_argos_uninstall_runtime = PushButton("Uninstall Runtime")
    dialog._btn_argos_uninstall_runtime.setEnabled(False)
    dialog._btn_argos_uninstall_runtime.clicked.connect(lambda: uninstall_argos_runtime_from_settings(dialog))
    dialog._btn_argos_browse_runtime_dir = PushButton("Browse")
    dialog._btn_argos_browse_runtime_dir.clicked.connect(lambda: browse_argos_runtime_dir(dialog))
    dialog._btn_argos_open_runtime_dir = PushButton("Open Folder")
    dialog._btn_argos_open_runtime_dir.clicked.connect(lambda: open_argos_runtime_dir(dialog))
    dialog._btn_argos_runtime_cancel = PushButton("Cancel")
    dialog._btn_argos_runtime_cancel.setEnabled(False)
    dialog._btn_argos_runtime_cancel.clicked.connect(lambda: cancel_argos_runtime_operation(dialog))
    for button in (
        dialog._btn_argos_install_runtime,
        dialog._btn_argos_uninstall_runtime,
        dialog._btn_argos_browse_runtime_dir,
        dialog._btn_argos_open_runtime_dir,
        dialog._btn_argos_runtime_cancel,
    ):
        runtime_buttons.addWidget(button)
    runtime_form.addRow(runtime_buttons)
    dialog._argos_runtime_console = OCRSetupConsole("Argos setup output", runtime_group)
    runtime_form.addRow(dialog._argos_runtime_console)
    layout.addWidget(runtime_group)

    grp_argos_manage, fl_argos_manage = dialog._group_form(
        "Manage Argos Language Packs"
    )
    lbl_manage = BodyLabel(
        "Use the Argos package index to install offline translation packs for the "
        "direct Argos backend. Search the table below and install packs from the action column."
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
    dialog._le_argos_search.textChanged.connect(
        lambda text: filter_argos_packages_table(dialog, text)
    )
    fl_argos_manage.addRow("Search:", dialog._le_argos_search)

    button_row = QHBoxLayout()
    dialog._btn_argos_load_index = PushButton("Refresh Package Index")
    dialog._btn_argos_load_index.clicked.connect(
        lambda: _trigger_argos_index_refresh(dialog)
    )
    dialog._btn_argos_install_all = PushButton("Install All Packs")
    dialog._btn_argos_install_all.clicked.connect(
        lambda: install_all_argos_packs(dialog)
    )
    dialog._btn_argos_cancel = PushButton("Stop Download")
    dialog._btn_argos_cancel.setEnabled(False)
    dialog._btn_argos_cancel.clicked.connect(lambda: cancel_argos_install(dialog))
    button_row.addWidget(dialog._btn_argos_load_index)
    button_row.addWidget(dialog._btn_argos_install_all)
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
    dialog._tbl_argos_packs.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
    dialog._tbl_argos_packs.setRowCount(0)
    dialog._tbl_argos_packs.setColumnCount(4)
    dialog._tbl_argos_packs.setHorizontalHeaderLabels(
        ["From", "To", "Status", "Action"]
    )
    dialog._tbl_argos_packs.verticalHeader().setVisible(False)
    header = dialog._tbl_argos_packs.horizontalHeader()
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
    dialog._tbl_argos_packs.setMinimumHeight(440)
    dialog._tbl_argos_packs.cellClicked.connect(
        lambda row, col: _on_argos_table_cell_clicked(dialog, row, col)
    )
    layout.addWidget(grp_argos_manage)
    layout.addWidget(dialog._tbl_argos_packs, 1)
    return page
