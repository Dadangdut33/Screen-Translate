"""Translation settings page."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QRunnable, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from screen_translate.core.translation.argos_backend import argos_runtime_ready

from .common import CurrentPageStackedWidget, ScrollableSegmentedWidget
from .translation_sections.argos import (
    apply_argos_info,
    apply_argos_package_index,
    apply_argos_versions,
    build_argos_section,
    collect_argos_info,
    collect_argos_package_index,
    collect_argos_versions,
)
from .translation_sections.deepl import build_deepl_section
from .translation_sections.libre import (
    apply_libre_local_info,
    build_libre_section,
    collect_libre_local_info,
)
from .translation_sections.openai_compatible import build_openai_compatible_section
from .translation_sections.openrouter import (
    apply_openrouter_default_languages,
    build_openrouter_section,
    collect_openrouter_default_languages,
)
from .translation_sections.shared import update_libre_mode_visibility
from .translation_sections.translators import build_translators_section

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage


class _TranslationSectionSignals(QObject):
    """Signals emitted by background translation-settings loaders."""

    finished = pyqtSignal(str, object)
    error = pyqtSignal(str, str)


class _TranslationSectionWorker(QRunnable):
    """Run a translation-settings data collection task off the UI thread."""

    def __init__(self, key: str, fn: Callable[[], object]) -> None:
        super().__init__()
        self.key = key
        self.fn = fn
        self.signals = _TranslationSectionSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            self.signals.finished.emit(self.key, self.fn())
        except Exception as exc:
            self.signals.error.emit(self.key, str(exc))


def _start_translation_section_load(
    dialog: SettingsPage, key: str, fn: Callable[[], object]
) -> None:
    """Start a background loader for a heavy translation settings subsection."""
    in_progress: set[str] = getattr(dialog, "_translation_section_loading", set())
    if key in in_progress:
        return
    in_progress.add(key)
    dialog._translation_section_loading = in_progress
    worker = _TranslationSectionWorker(key, fn)
    worker.signals.finished.connect(lambda section, payload: _on_section_loaded(dialog, section, payload))
    worker.signals.error.connect(lambda section, error: _on_section_error(dialog, section, error))
    dialog.controller._pool.start(worker)


def _on_section_loaded(dialog: SettingsPage, key: str, payload: object) -> None:
    """Apply a completed background subsection refresh."""
    getattr(dialog, "_translation_section_loading", set()).discard(key)
    loaded: set[str] = getattr(dialog, "_translation_section_loaded", set())
    loaded.add(key)
    dialog._translation_section_loaded = loaded
    if key == "argos_info" and isinstance(payload, dict):
        apply_argos_info(dialog, payload)
    elif key == "argos_index" and isinstance(payload, dict):
        apply_argos_package_index(dialog, payload)
    elif key == "argos_versions" and isinstance(payload, dict):
        apply_argos_versions(dialog, payload)
    elif key == "libre_info" and isinstance(payload, dict):
        apply_libre_local_info(dialog, payload)
    elif key == "openrouter_langs" and isinstance(payload, dict):
        apply_openrouter_default_languages(dialog, payload)


def _on_section_error(dialog: SettingsPage, key: str, error: str) -> None:
    """Handle a failed background subsection refresh."""
    getattr(dialog, "_translation_section_loading", set()).discard(key)
    if key == "argos_info":
        dialog._lbl_argos_status.setText("Argos Translate status unavailable")
        dialog._lbl_argos_dir.setText(f"Unavailable: {error}")
        if getattr(dialog, "_lbl_argos_installed_codes", None) is not None:
            dialog._lbl_argos_installed_codes.setText("Unavailable")
    elif key == "argos_index":
        dialog._lbl_argos_index_status.setText(f"Argos package index unavailable: {error}")
    elif key == "argos_versions":
        pass
    elif key == "libre_info":
        dialog._lbl_libre_local_status.setText("LibreTranslate status unavailable")
        dialog._lbl_libre_local_running.setText(error)
    elif key == "openrouter_langs":
        hint = getattr(dialog, "_lbl_openrouter_custom_hint", None)
        if hint is not None:
            hint.setText(f"Could not load default language list: {error}")


def _ensure_translation_section_loaded(
    dialog: SettingsPage, route_key: str
) -> None:
    """Kick off background loads for expensive translation subsections."""
    loaded: set[str] = getattr(dialog, "_translation_section_loaded", set())
    if route_key == "argos":
        if "argos_info" not in loaded:
            _start_translation_section_load(dialog, "argos_info", lambda: collect_argos_info(dialog))
        if "argos_versions" not in loaded:
            _start_translation_section_load(dialog, "argos_versions", collect_argos_versions)
        if "argos_index" not in loaded:
            if argos_runtime_ready(str(dialog.s.get("argos_runtime_directory", ""))):
                dialog._lbl_argos_index_status.setText("Loading package index…")
                _start_translation_section_load(
                    dialog,
                    "argos_index",
                    lambda: collect_argos_package_index(dialog),
                )
            else:
                dialog._lbl_argos_index_status.setText(
                    "Install the Argos runtime above to load available language packs."
                )
    elif route_key == "libre" and "libre_info" not in loaded:
        _start_translation_section_load(dialog, "libre_info", lambda: collect_libre_local_info(dialog))
    elif route_key == "openrouter" and "openrouter_langs" not in loaded:
        _start_translation_section_load(
            dialog,
            "openrouter_langs",
            collect_openrouter_default_languages,
        )


def _on_translation_section_changed(
    dialog: SettingsPage, route_key: str, index: int
) -> None:
    """Switch the stacked page and trigger any needed lazy background loads."""
    dialog._translation_stack.setCurrentIndex(index)
    if hasattr(dialog, "_sync_scroll_geometry"):
        dialog._sync_scroll_geometry()
    _ensure_translation_section_loaded(dialog, route_key)


def build_translation_page(dialog: SettingsPage) -> QWidget:
    """Build the Translation settings page."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setAlignment(Qt.AlignmentFlag.AlignTop)
    dialog._translation_sections = ScrollableSegmentedWidget(w)
    dialog._translation_stack = CurrentPageStackedWidget()
    dialog._translation_section_loaded = set()
    dialog._translation_section_loading = set()

    pages = [
        ("translators", "translators", build_translators_section(dialog)),
        ("argos", "Argos", build_argos_section(dialog)),
        ("libre", "LibreTranslate", build_libre_section(dialog)),
        ("openrouter", "OpenRouter", build_openrouter_section(dialog)),
        ("openai_compatible", "OpenAI-compatible", build_openai_compatible_section(dialog)),
        ("deepl", "DeepL", build_deepl_section(dialog)),
    ]

    for idx, (route_key, label, page) in enumerate(pages):
        page_layout = page.layout()
        if page_layout is not None:
            page_layout.setContentsMargins(0, 0, 0, 0)
            page_layout.setSpacing(12)
        dialog._translation_stack.addWidget(page)
        dialog._translation_sections.addItem(
            routeKey=route_key,
            text=label,
            onClick=lambda _checked=False, rk=route_key, i=idx: _on_translation_section_changed(dialog, rk, i),
        )

    dialog._translation_sections.setCurrentItem("translators")
    dialog._translation_stack.setCurrentIndex(0)
    vl.addWidget(dialog._translation_sections)
    vl.addWidget(dialog._translation_stack)
    vl.addStretch(1)

    update_libre_mode_visibility(dialog)

    return w
