"""OCR settings page."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    HyperlinkLabel,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    ToolButton,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.ocr.catalog import (
    OCR_ENGINES,
    parse_ocr_model_entry,
    read_cached_versions,
)
from screen_translate.core.ocr.tesseract_setup import (
    available_tessdata_languages,
    default_tessdata_directory,
    has_app_tessdata_cache,
    installed_app_tessdata_languages,
    move_tessdata_files,
    tesseract_language_label,
)
from screen_translate.core.ocr.uv_runtime import find_app_uv, find_system_uv, find_uv, uv_directory
from screen_translate.ui.pages.settings.translation_sections.shared import (
    confirm_directory_move,
    paths_equivalent,
)
from screen_translate.ui.widgets import (
    InfoBannerCard,
    OCRRecommendationDialog,
    OCRSetupConsole,
    OCRSetupFlowBanner,
    OCRSystemRequirementsCard,
    SettingsCardGroup,
    WidgetSettingCard,
    load_qta_icon,
    make_row_widget,
    make_switch_setting_card,
)
from screen_translate.ui.widgets.ocr_download_progress import OCRDownloadProgressCard
from screen_translate.ui.widgets.ocr_setup import tesseract_setup_text

from .common import (
    CurrentPageStackedWidget,
    Debouncer,
    ScrollableSegmentedWidget,
    bind_combo_with_callback,
    bind_line_with_callback,
    bind_spin,
    confirm_action,
    confirm_reset_defaults,
)
from .neural_ocr import NeuralOCRSettings
from .ocr_overrides import refresh_ocr_override_table
from .unlimited_ocr import UnlimitedOCRSettings
from .vision import VisionSettings


def on_ocr_backend_changed(dialog: Any, name: str) -> None:
    """Persist OCR backend selection and refresh OCR-dependent UI."""
    if not name or not dialog.controller.ocr.is_ready(name):
        return
    base_name, _ = parse_ocr_model_entry(name)
    dialog.controller.set_active_ocr_backend(name)
    if hasattr(dialog, "_ocr_sections") and base_name in OCR_ENGINES:
        dialog._ocr_sections.setCurrentItem(base_name)
        dialog._ocr_stack.setCurrentIndex(OCR_ENGINES.index(base_name))
    if hasattr(dialog, "_override_ocr_sections") and base_name in OCR_ENGINES:
        from .ocr_overrides import select_override_engine

        select_override_engine(dialog, base_name)
    if dialog.controller.main_window:
        dialog.controller.main_window.refresh_ocr_compatibility_state()
    if hasattr(dialog, "_cb_override_backend"):
        refresh_ocr_override_table(dialog, dialog._cb_override_backend.currentText())


def browse_tesseract(dialog: Any) -> None:
    """Open a file dialog to locate the tesseract executable."""
    path, _ = QFileDialog.getOpenFileName(dialog, "Locate Tesseract Executable")
    if path:
        dialog._tes_path.setText(path)
        dialog.controller.reset_ocr_backend()


class TesseractSettings(QWidget):
    """Shared onboarding and settings page for Tesseract setup and configuration."""

    def __init__(self, dialog: Any) -> None:
        super().__init__()
        self.dialog = dialog
        self.service = dialog.controller.ocr
        self.engine = "Tesseract"
        self.controls: list[QWidget] = []
        self._checked_languages: set[str] = set()
        self._downloaded_languages: set[str] = set()
        self._installed_languages: set[str] = set()
        self._language_table_render_key: tuple[object, ...] | None = None

        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(12)

        vl.addWidget(
            InfoBannerCard(
                "Tesseract",
                "<b>Best for:</b> Fast, lightweight local CPU recognition of <b>clean printed text, UI labels, "
                "and documents</b> across <b>100+ languages</b> using its LSTM line-recognition engine "
                "(works best on high-contrast captures).<br>"
                "Install Tesseract directly from this app and download language packs, or expand alternative manual setup.",
                self,
                icon_name="mdi6.text-recognition",
            )
        )
        self.flow_banner = OCRSetupFlowBanner(self)
        vl.addWidget(self.flow_banner)
        self.requirements_card = OCRSystemRequirementsCard(
            "Lightweight · CPU only · 130+ languages via .traineddata packs",
            [
                ("OS", "Windows / macOS / Linux", "Windows / macOS / Linux (64-bit)"),
                ("CPU", "Any 64-bit CPU", "Modern multi-core CPU"),
                ("RAM", "512 MB free", "1 GB+ free"),
                ("GPU / VRAM", "Not required (CPU only)", "Not required (CPU only)"),
                ("Storage", "~100 MB (engine + 1 language pack)", "~200 MB+ (multiple .traineddata packs)"),
            ],
            self,
            sources=[
                ("Tesseract Docs", "https://tesseract-ocr.github.io/tessdoc/Installation.html"),
                ("GitHub", "https://github.com/tesseract-ocr/tesseract"),
            ],
        )
        vl.addWidget(self.requirements_card)

        runtime_group = QGroupBox("Step 1: Runtime", self)
        runtime_form = QFormLayout(runtime_group)
        self.runtime_status = QLabel("Checking Tesseract…", runtime_group)
        self.runtime_status.setWordWrap(True)
        runtime_form.addRow("Status:", self.runtime_status)

        self.install_dir = LineEdit(runtime_group)
        self.install_dir.setObjectName("tesseract_install_dir")
        self.install_dir.setText(str(dialog.s.get("tesseract_install_dir", "")))
        self.install_dir.setPlaceholderText(
            "System default install folder"
            if sys.platform == "win32"
            else "Managed by system package manager"
        )
        self.install_dir.editingFinished.connect(
            lambda: self.apply_install_directory_change(self.install_dir.text())
        )
        self.browse_install_dir = PushButton("Browse…", runtime_group)
        self.browse_install_dir.clicked.connect(self.browse_install_folder)
        self.open_runtime = PushButton("Open folder", runtime_group)
        self.open_runtime.clicked.connect(self.open_runtime_folder)
        install_dir_row = QWidget(runtime_group)
        install_dir_layout = QHBoxLayout(install_dir_row)
        install_dir_layout.setContentsMargins(0, 0, 0, 0)
        install_dir_layout.addWidget(self.install_dir, 1)
        install_dir_layout.addWidget(self.browse_install_dir)
        install_dir_layout.addWidget(self.open_runtime)
        runtime_form.addRow("Runtime / install folder:", install_dir_row)
        if sys.platform == "win32":
            self.controls.extend([self.install_dir, self.browse_install_dir])
        else:
            self.install_dir.setEnabled(False)
            self.browse_install_dir.setEnabled(False)
            note = "Custom install folder relocation applies on Windows; use Alternative manual setup to browse an existing binary."
            self.install_dir.setToolTip(note)
            self.browse_install_dir.setToolTip(note)
        self.controls.append(self.open_runtime)
        self.runtime_path_label = QLabel(runtime_group)
        self.runtime_path_label.setWordWrap(True)
        runtime_form.addRow("Location:", self.runtime_path_label)

        self.version = ComboBox(runtime_group)
        self.version.setObjectName("tesseract_version")
        cached_versions, cached_latest, _ = read_cached_versions("Tesseract")
        self._populate_versions(cached_versions, latest_version=cached_latest)
        saved_version = str(dialog.s.get("tesseract_version", "latest") or "latest")
        if sys.platform != "win32":
            saved_version = "latest"
            if str(dialog.s.get("tesseract_version", "latest")) != "latest":
                dialog.s.set("tesseract_version", "latest")
        elif self.version.findData(saved_version) < 0:
            self.version.addItem(saved_version, userData=saved_version)
        self.version.setCurrentIndex(max(0, self.version.findData(saved_version)))
        self.version.currentIndexChanged.connect(self._on_version_changed)
        if sys.platform != "win32":
            self.version.setEnabled(False)
            self.version.setToolTip("System package managers install the latest repository version.")
        else:
            self.controls.append(self.version)
        runtime_form.addRow("Version:", self.version)

        runtime_buttons = QWidget(runtime_group)
        runtime_btn_layout = QHBoxLayout(runtime_buttons)
        runtime_btn_layout.setContentsMargins(0, 0, 0, 0)
        self.install = PrimaryPushButton("Install Tesseract", runtime_buttons)
        self.check_updates = PushButton("Check for updates", runtime_buttons)
        self.uninstall = PushButton("Uninstall Tesseract", runtime_buttons)
        self.manual_toggle = PushButton("Show alternative manual setup", runtime_buttons)
        self.manual_toggle.setCheckable(True)
        self.manual_toggle.setChecked(False)
        self.manual_toggle.setObjectName("tesseract_manual_setup_toggle")
        self.install.clicked.connect(self.install_tesseract)
        self.check_updates.clicked.connect(lambda: self.service.check_updates("Tesseract"))
        self.uninstall.clicked.connect(self.uninstall_tesseract)
        self.manual_toggle.toggled.connect(self.toggle_manual_setup)
        runtime_btn_layout.addWidget(self.install)
        runtime_btn_layout.addWidget(self.check_updates)
        runtime_btn_layout.addWidget(self.uninstall)
        runtime_btn_layout.addWidget(self.manual_toggle)
        runtime_btn_layout.addStretch(1)
        runtime_form.addRow(runtime_buttons)
        self.controls.append(self.check_updates)

        self.manual_panel = QWidget(runtime_group)
        self.manual_panel.setObjectName("tesseract_manual_setup_panel")
        manual_layout = QVBoxLayout(self.manual_panel)
        manual_layout.setContentsMargins(0, 4, 0, 4)
        manual_layout.setSpacing(8)
        manual_layout.addWidget(InfoBannerCard("Alternative manual setup", tesseract_setup_text(), self.manual_panel))
        manual_actions = QHBoxLayout()
        manual_actions.setContentsMargins(0, 0, 0, 0)
        manual_link = HyperlinkLabel("Tesseract installation guide", self.manual_panel)
        manual_link.setUrl("https://tesseract-ocr.github.io/tessdoc/Installation.html")
        self.locate_button = PushButton("Browse for tesseract executable…", self.manual_panel)
        self.locate_button.clicked.connect(lambda: browse_tesseract(self.dialog))
        self.controls.append(self.locate_button)
        manual_actions.addWidget(manual_link)
        manual_actions.addStretch(1)
        manual_actions.addWidget(self.locate_button)
        manual_layout.addLayout(manual_actions)
        self.manual_panel.setVisible(False)
        runtime_form.addRow(self.manual_panel)
        vl.addWidget(runtime_group)

        packs_group = QGroupBox("Step 2: Language Packs", self)
        form = QFormLayout(packs_group)
        self.models_step_hint = QLabel("", packs_group)
        self.models_step_hint.setWordWrap(True)
        self.models_step_hint.setStyleSheet("color: #f59e0b; font-weight: 600;")
        self.models_step_hint.hide()
        form.addRow(self.models_step_hint)
        self.packs_status = QLabel("Checking installed languages…", packs_group)
        self.packs_status.setWordWrap(True)
        form.addRow("Installed:", self.packs_status)

        self.language_search = LineEdit(packs_group)
        self.language_search.setObjectName("tesseract_language_search")
        self.language_search.setPlaceholderText("Search languages by name or code…")
        self._lang_search_debouncer = Debouncer(self.language_search, 150, self._refresh_language_table)
        self.language_search.textChanged.connect(self._lang_search_debouncer.trigger)
        search_row = QWidget(packs_group)
        search_layout = QHBoxLayout(search_row)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.addWidget(self.language_search, 1)
        self.select_all_languages = PushButton("Select all", search_row)
        self.select_all_languages.clicked.connect(self._toggle_select_all_languages)
        self.refresh_languages_button = ToolButton(load_qta_icon("mdi6.refresh"), search_row)
        self.refresh_languages_button.setObjectName("tesseract_refresh_languages")
        self.refresh_languages_button.setToolTip("Refresh available Tesseract language packs from GitHub")
        self.refresh_languages_button.clicked.connect(self.refresh_languages)
        search_layout.addWidget(self.select_all_languages)
        search_layout.addWidget(self.refresh_languages_button)
        form.addRow("Search:", search_row)
        self.language_table = QTableWidget(packs_group)
        self.language_table.setObjectName("tesseract_language_table")
        self.language_table.setColumnCount(4)
        self.language_table.setHorizontalHeaderLabels(["Download", "Language", "Status", ""])
        self.language_table.verticalHeader().setVisible(False)
        self.language_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.language_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.language_table.setMaximumHeight(220)
        self.language_table.setMinimumHeight(90)
        self.language_table.setColumnWidth(0, 76)
        self.language_table.setColumnWidth(2, 125)
        self.language_table.setColumnWidth(3, 78)
        self.language_table.horizontalHeader().setSectionResizeMode(1, self.language_table.horizontalHeader().ResizeMode.Stretch)
        self.language_table.itemChanged.connect(self._on_language_item_changed)
        form.addRow(self.language_table)

        self.tessdata_dir = LineEdit(packs_group)
        self.tessdata_dir.setObjectName("tesseract_tessdata_dir")
        self.tessdata_dir.setText(str(dialog.s.get("tesseract_tessdata_dir", "")))
        self.tessdata_dir.setPlaceholderText("Default application data directory")
        self.tessdata_dir.editingFinished.connect(
            lambda: self.apply_tessdata_directory_change(self.tessdata_dir.text())
        )
        self.browse_tessdata_dir = PushButton("Browse…", packs_group)
        self.browse_tessdata_dir.clicked.connect(self.browse_tessdata_folder)
        self.open_folder = PushButton("Open folder", packs_group)
        self.open_folder.clicked.connect(self.open_tessdata_folder)
        tessdata_dir_row = QWidget(packs_group)
        tessdata_dir_layout = QHBoxLayout(tessdata_dir_row)
        tessdata_dir_layout.setContentsMargins(0, 0, 0, 0)
        tessdata_dir_layout.addWidget(self.tessdata_dir, 1)
        tessdata_dir_layout.addWidget(self.browse_tessdata_dir)
        tessdata_dir_layout.addWidget(self.open_folder)
        form.addRow("Language packs folder:", tessdata_dir_row)
        self.controls.extend([self.tessdata_dir, self.browse_tessdata_dir, self.open_folder])
        self.tessdata_path_label = QLabel(packs_group)
        self.tessdata_path_label.setWordWrap(True)
        form.addRow("Location:", self.tessdata_path_label)

        actions = QWidget(packs_group)
        actions_layout = QHBoxLayout(actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        self.download = PushButton("Download language pack", actions)
        self.delete = PushButton("Delete downloaded packs", actions)
        self.download.clicked.connect(self.download_language_packs)
        self.delete.clicked.connect(self.delete_downloaded_packs)
        actions_layout.addWidget(self.download)
        actions_layout.addWidget(self.delete)
        actions_layout.addStretch(1)
        form.addRow(actions)
        vl.addWidget(packs_group)

        activity_group = QGroupBox("Setup status", self)
        activity_layout = QVBoxLayout(activity_group)
        self.progress_bar = IndeterminateProgressBar(activity_group)
        activity_layout.addWidget(self.progress_bar)
        self.download_card = OCRDownloadProgressCard("Tesseract", self.service, activity_group)
        activity_layout.addWidget(self.download_card)
        self.status = QLabel("Checking Tesseract executable and language packs…", activity_group)
        self.status.setWordWrap(True)
        self.status.setObjectName("tesseract_status")
        activity_layout.addWidget(self.status)
        self.message = QLabel(activity_group)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        activity_layout.addWidget(self.message)
        self.console = OCRSetupConsole("Tesseract setup output", activity_group)
        activity_layout.addWidget(self.console)
        activity_buttons = QHBoxLayout()
        activity_buttons.setContentsMargins(0, 0, 0, 0)
        self.refresh_button = PushButton("Refresh OCR status", activity_group)
        self.cancel = PushButton("Cancel", activity_group)
        self.refresh_button.clicked.connect(lambda: self.service.refresh("Tesseract"))
        self.cancel.clicked.connect(self.service.cancel)
        activity_buttons.addWidget(self.refresh_button)
        activity_buttons.addWidget(self.cancel)
        activity_buttons.addStretch(1)
        activity_layout.addLayout(activity_buttons)
        vl.addWidget(activity_group)

        grp_engine = SettingsCardGroup("Tesseract", self)
        dialog._tes_path = bind_line_with_callback(
            "tesseract_loc",
            dialog.s,
            dialog.controller.reset_ocr_backend,
            "Leave empty to use system PATH",
        )
        btn_browse = PushButton("Browse…")
        btn_browse.clicked.connect(lambda: browse_tesseract(dialog))
        self.controls.extend([dialog._tes_path, btn_browse])
        grp_engine.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.file-find-outline"),
                "Tesseract path",
                "Point to a specific Tesseract executable, or leave empty to use PATH.",
                make_row_widget(dialog._tes_path, btn_browse, stretch_first=False),
                grp_engine,
            )
        )

        self.extra_config = bind_line_with_callback(
            "tesseract_config",
            dialog.s,
            dialog.controller.reset_ocr_backend,
            "--psm 6",
        )
        self.controls.append(self.extra_config)
        grp_engine.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.tune"),
                "Extra config",
                "Pass additional Tesseract command-line options.",
                self.extra_config,
                grp_engine,
            )
        )

        def _bind_tesseract_switch(key: str) -> Callable[[bool], None]:
            def _on_changed(value: bool) -> None:
                dialog.s.set(key, value)
                dialog.controller.reset_ocr_backend()

            return _on_changed

        self.psm5_card = make_switch_setting_card(
            icon=load_qta_icon("mdi6.format-text-rotation-angle-up"),
            title="Auto PSM 5 for vertical scripts",
            content="Automatically use a layout mode better suited for vertical text.",
            checked=bool(dialog.s.get("tesseract_psm5_vertical", False)),
            on_changed=_bind_tesseract_switch("tesseract_psm5_vertical"),
            parent=grp_engine,
        )
        self.grayscale_card = make_switch_setting_card(
            icon=load_qta_icon("mdi6.image-filter-hdr"),
            title="Grayscale + autocontrast preprocessing",
            content="Preprocess the image before OCR to improve readability.",
            checked=bool(dialog.s.get("enhance_with_grayscale", False)),
            on_changed=_bind_tesseract_switch("enhance_with_grayscale"),
            parent=grp_engine,
        )
        self.cv2_contour_card = make_switch_setting_card(
            icon=load_qta_icon("mdi6.vector-polyline"),
            title="Use OpenCV contour text detection",
            content="Use OpenCV contour detection to isolate text regions before OCR.",
            checked=bool(dialog.s.get("enhance_with_cv2_contour", False)),
            on_changed=_bind_tesseract_switch("enhance_with_cv2_contour"),
            parent=grp_engine,
        )
        self.save_cv2_card = make_switch_setting_card(
            icon=load_qta_icon("mdi6.bug-outline"),
            title="Save OpenCV contoured debug image",
            content="Save the intermediate OpenCV contour result for debugging.",
            checked=bool(dialog.s.get("save_cv2_contour_image", False)),
            on_changed=_bind_tesseract_switch("save_cv2_contour_image"),
            parent=grp_engine,
        )
        grp_engine.addSettingCards(
            [
                self.psm5_card,
                self.grayscale_card,
                self.cv2_contour_card,
                self.save_cv2_card,
            ]
        )

        self.background_combo = bind_combo_with_callback(
            "enhance_background",
            ["Auto-Detect", "Light", "Dark"],
            dialog.s,
            dialog.controller.reset_ocr_backend,
        )
        self.controls.append(self.background_combo)
        grp_engine.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.invert-colors"),
                "Background type",
                "Tell OCR whether the image background should be treated as light, dark, or auto-detected.",
                self.background_combo,
                grp_engine,
            )
        )
        self.reset_recognition = PushButton("Reset to defaults", grp_engine)
        self.reset_recognition.setObjectName("tesseract_reset_recognition")
        self.reset_recognition.clicked.connect(self.reset_recognition_defaults)
        self.controls.append(self.reset_recognition)
        grp_engine.addSettingCard(
            WidgetSettingCard(
                load_qta_icon("mdi6.restore"),
                "Reset recognition settings",
                "Restore Tesseract preprocessing, layout, and background options to defaults.",
                self.reset_recognition,
                grp_engine,
            )
        )
        vl.addWidget(grp_engine)
        vl.addStretch()

        self.service.changed.connect(self.refresh)
        self.service.busy_changed.connect(self.refresh)
        self.service.progress.connect(self.on_progress)
        self.service.operation_finished.connect(self.on_finished)
        self.service.update_checked.connect(self.on_update_checked)
        self.service.versions_loaded.connect(self.on_versions_loaded)
        self.service.languages_catalog_loaded.connect(self.on_languages_catalog_loaded)
        self.refresh()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._schedule_background_catalogs)

    def _schedule_background_catalogs(self) -> None:
        if not self.isVisible():
            return
        self.service.ensure_versions_loaded("Tesseract")
        self.service.ensure_languages_loaded("Tesseract")

    def refresh_languages(self) -> None:
        """Manually refresh available Tesseract language packs from GitHub."""
        self.refresh_languages_button.setEnabled(False)
        self.service.ensure_languages_loaded("Tesseract", force=True)

    def on_languages_catalog_loaded(self, engine: str, payload: object) -> None:
        """Refresh the Tesseract language table when upstream language catalog updates arrive."""
        if engine != "Tesseract" or not isinstance(payload, dict):
            return
        refreshing = bool(payload.get("refreshing", False))
        self.refresh_languages_button.setEnabled(not refreshing)
        self._language_table_render_key = None
        self._refresh_language_table()

    def on_versions_loaded(self, engine: str, payload: object) -> None:
        if engine != "Tesseract" or not isinstance(payload, dict):
            return
        versions = [str(v) for v in payload.get("versions", []) if isinstance(v, str)]
        latest = str(payload.get("latest", "")).strip()
        if versions:
            self._populate_versions(versions, latest_version=latest)

    def _populate_versions(self, versions: list[str], latest_version: str = "") -> None:
        current = str(self.version.currentData() or self.dialog.s.get("tesseract_version", "latest") or "latest")
        if sys.platform != "win32":
            current = "latest"
        self.version.blockSignals(True)
        try:
            self.version.clear()
            self.version.addItem("Latest", userData="latest")
            if sys.platform == "win32":
                seen: set[str] = {"latest"}
                for ver in versions:
                    cleaned = ver.strip()
                    if not cleaned or cleaned in seen:
                        continue
                    seen.add(cleaned)
                    label = f"{cleaned} (latest)" if latest_version and cleaned == latest_version else cleaned
                    self.version.addItem(label, userData=cleaned)
                if current not in seen:
                    self.version.addItem(current, userData=current)
            self.version.setCurrentIndex(max(0, self.version.findData(current)))
        finally:
            self.version.blockSignals(False)

    def _on_version_changed(self, _index: int) -> None:
        selected = str(self.version.currentData() or "latest")
        self.dialog.s.set("tesseract_version", selected)
        self.refresh()

    def reset_recognition_defaults(self) -> None:
        if not confirm_reset_defaults(
            self,
            "Reset Tesseract Recognition Settings?",
            "Restore Tesseract preprocessing, layout, and background options to their default values?",
            box_cls=MessageBox,
        ):
            return
        defaults = {
            "tesseract_config": DEFAULTS["tesseract_config"],
            "tesseract_psm5_vertical": DEFAULTS["tesseract_psm5_vertical"],
            "enhance_with_grayscale": DEFAULTS["enhance_with_grayscale"],
            "enhance_with_cv2_contour": DEFAULTS["enhance_with_cv2_contour"],
            "save_cv2_contour_image": DEFAULTS["save_cv2_contour_image"],
            "enhance_background": DEFAULTS["enhance_background"],
        }
        widgets: list[QWidget] = [
            self.extra_config,
            self.psm5_card,
            self.grayscale_card,
            self.cv2_contour_card,
            self.save_cv2_card,
            self.background_combo,
        ]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.extra_config.setText(str(defaults["tesseract_config"]))
            self.psm5_card.setChecked(bool(defaults["tesseract_psm5_vertical"]))
            self.grayscale_card.setChecked(bool(defaults["enhance_with_grayscale"]))
            self.cv2_contour_card.setChecked(bool(defaults["enhance_with_cv2_contour"]))
            self.save_cv2_card.setChecked(bool(defaults["save_cv2_contour_image"]))
            self.background_combo.setCurrentText(str(defaults["enhance_background"]))
            for key, value in defaults.items():
                self.dialog.s.set(key, value)
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self.dialog.controller.reset_ocr_backend()
        self.message.setText("Tesseract recognition settings reset to defaults.")

    def download_language_packs(self) -> None:
        selected = sorted(self._checked_languages)
        if not selected:
            self.message.setText("Select at least one language pack that has not been downloaded.")
            return
        languages = "\n".join(
            f"• {tesseract_language_label(code)} ({code})" for code in selected
        )
        box = MessageBox(
            f"Download {len(selected)} Tesseract language pack(s)?",
            f"The following language packs will be downloaded:\n\n{languages}",
            self.window(),
        )
        box.yesButton.setText("Download")
        box.cancelButton.setText("Cancel")
        if not box.exec():
            return
        self.service.download_languages("Tesseract", selected)

    def _toggle_select_all_languages(self) -> None:
        visible_codes = [
            str(self.language_table.item(row, 1).data(Qt.ItemDataRole.UserRole))
            for row in range(self.language_table.rowCount())
            if self.language_table.item(row, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable
        ]
        if visible_codes and all(code in self._checked_languages for code in visible_codes):
            self._checked_languages.difference_update(visible_codes)
        else:
            self._checked_languages.update(visible_codes)
        self._refresh_language_table()

    def _on_language_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        code_item = self.language_table.item(item.row(), 1)
        if code_item is None:
            return
        code = str(code_item.data(Qt.ItemDataRole.UserRole))
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_languages.add(code)
        else:
            self._checked_languages.discard(code)

    def _refresh_language_table(
        self,
        downloaded: set[str] | None = None,
        installed: set[str] | None = None,
    ) -> None:
        if downloaded is not None:
            self._downloaded_languages = set(downloaded)
        if installed is not None:
            self._installed_languages = set(installed)
        downloaded = self._downloaded_languages
        installed = self._installed_languages
        self._checked_languages.difference_update(downloaded)
        query = self.language_search.text().strip().casefold()
        all_codes = sorted(available_tessdata_languages(), key=tesseract_language_label)
        render_key = (
            query,
            tuple(all_codes),
            frozenset(downloaded),
            frozenset(installed),
            frozenset(self._checked_languages),
            self.service.busy,
        )
        if getattr(self, "_language_table_render_key", None) == render_key:
            return
        self._language_table_render_key = render_key
        codes = [
            code
            for code in all_codes
            if (
                not query
                or query in code.casefold()
                or query in tesseract_language_label(code).casefold()
            )
        ]
        delete_icon = load_qta_icon("mdi6.delete-outline") if downloaded else None
        should_suspend_updates = self.language_table.updatesEnabled()
        if should_suspend_updates:
            self.language_table.setUpdatesEnabled(False)
        self.language_table.blockSignals(True)
        try:
            self.language_table.setRowCount(len(codes))
            for row, code in enumerate(codes):
                checkbox = QTableWidgetItem()
                checkbox.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                is_downloaded = code.casefold() in downloaded
                checkbox.setCheckState(
                    Qt.CheckState.Unchecked
                    if is_downloaded
                    else (Qt.CheckState.Checked if code in self._checked_languages else Qt.CheckState.Unchecked)
                )
                if is_downloaded:
                    checkbox.setFlags(Qt.ItemFlag.NoItemFlags)
                language = QTableWidgetItem(f"{tesseract_language_label(code)} ({code})")
                language.setData(Qt.ItemDataRole.UserRole, code)
                language.setFlags(Qt.ItemFlag.ItemIsEnabled)
                status = QTableWidgetItem(
                    "Downloaded"
                    if is_downloaded
                    else ("Installed" if code.casefold() in installed else "Not downloaded")
                )
                status.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.language_table.setItem(row, 0, checkbox)
                self.language_table.setItem(row, 1, language)
                self.language_table.setItem(row, 2, status)
                if is_downloaded:
                    delete_button = ToolButton(delete_icon, self.language_table)
                    delete_button.setFixedSize(28, 28)
                    delete_button.setToolTip("Delete this downloaded language pack")
                    delete_button.setEnabled(not self.service.busy)
                    delete_button.clicked.connect(lambda _checked=False, lang=code: self._delete_language(lang))
                    self.language_table.setCellWidget(row, 3, delete_button)
                else:
                    self.language_table.removeCellWidget(row, 3)
        finally:
            self.language_table.blockSignals(False)
            if should_suspend_updates:
                self.language_table.setUpdatesEnabled(True)
        self.language_table.viewport().update()
        self.language_table.setEnabled(not self.service.busy and bool(codes))
        downloadable = any(code.casefold() not in downloaded for code in codes)
        self.download.setText("Download selected language packs" if downloadable else "No languages to download")
        self.download.setEnabled(not self.service.busy and downloadable)
        visible_codes = [
            str(self.language_table.item(row, 1).data(Qt.ItemDataRole.UserRole))
            for row in range(self.language_table.rowCount())
            if self.language_table.item(row, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable
        ]
        all_selected = bool(visible_codes) and all(
            code in self._checked_languages for code in visible_codes
        )
        self.select_all_languages.setText("Clear selection" if all_selected else "Select all")
        self.select_all_languages.setEnabled(not self.service.busy and bool(visible_codes))

    def _delete_language(self, code: str) -> None:
        box = MessageBox(
            "Delete language pack?",
            f"Delete the app-managed Tesseract language pack '{tesseract_language_label(code)}' ({code})?",
            self.window(),
        )
        box.yesButton.setText("Delete")
        box.cancelButton.setText("Cancel")
        if box.exec():
            self.service.delete_language("Tesseract", code)

    def toggle_manual_setup(self, checked: bool) -> None:
        self.manual_panel.setVisible(checked)
        self.manual_toggle.setText(
            "Hide alternative manual setup" if checked else "Show alternative manual setup"
        )

    def install_tesseract(self) -> None:
        if self.install_dir.text().strip() != str(self.dialog.s.get("tesseract_install_dir", "")).strip():
            self.apply_install_directory_change(self.install_dir.text())
        state = self.service.status.get("Tesseract", {})
        if state.get("runtime_ready"):
            exe = str(state.get("executable_path") or "PATH")
            box = MessageBox(
                "Reinstall Tesseract?",
                f"Tesseract is already available at:\n{exe}\n\nRun the installer anyway?",
                self.window(),
            )
            box.yesButton.setText("Run installer")
            box.cancelButton.setText("Cancel")
            if not box.exec():
                return
        self.service.install("Tesseract")

    def uninstall_tesseract(self) -> None:
        state = self.service.status.get("Tesseract", {})
        exe = str(state.get("executable_path") or "PATH")
        box = MessageBox(
            "Uninstall Tesseract?",
            f"Uninstall Tesseract at:\n{exe}\n\n"
            "App-downloaded language packs in the tessdata folder are kept unless you also delete them.",
            self.window(),
        )
        box.yesButton.setText("Uninstall")
        box.cancelButton.setText("Cancel")
        if box.exec():
            self.service.uninstall("Tesseract")

    def browse_install_folder(self) -> None:
        current = str(self.dialog.s.get("tesseract_install_dir", "")).strip()
        if not current:
            exe = str(self.service.status.get("Tesseract", {}).get("executable_path", "")).strip()
            if exe:
                current = str(Path(exe).parent)
        directory = QFileDialog.getExistingDirectory(self, "Choose Tesseract runtime / install folder", current)
        if directory:
            self.apply_install_directory_change(directory)

    def apply_install_directory_change(self, raw_value: str) -> None:
        cleaned = raw_value.strip()
        self.install_dir.blockSignals(True)
        self.install_dir.setText(cleaned)
        self.install_dir.blockSignals(False)
        if str(self.dialog.s.get("tesseract_install_dir", "")) != cleaned:
            self.dialog.s.set("tesseract_install_dir", cleaned)
            self.dialog.controller.reset_ocr_backend()

    def open_runtime_folder(self) -> None:
        exe = str(self.service.status.get("Tesseract", {}).get("executable_path", "")).strip()
        configured = str(self.dialog.s.get("tesseract_install_dir", "")).strip()
        if exe and Path(exe).exists():
            target = Path(exe).parent
        elif configured:
            target = Path(configured).expanduser()
            target.mkdir(parents=True, exist_ok=True)
        else:
            self.message.setText("Tesseract runtime folder is not available until Tesseract is installed or located.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def browse_tessdata_folder(self) -> None:
        current = str(default_tessdata_directory(str(self.dialog.s.get("tesseract_tessdata_dir", ""))))
        directory = QFileDialog.getExistingDirectory(self, "Choose Tesseract language packs (tessdata) folder", current)
        if directory:
            self.apply_tessdata_directory_change(directory)

    def apply_tessdata_directory_change(self, raw_value: str) -> None:
        cleaned = raw_value.strip()
        old_raw = str(self.dialog.s.get("tesseract_tessdata_dir", ""))
        old_dir = default_tessdata_directory(old_raw)
        new_dir = default_tessdata_directory(cleaned)

        if paths_equivalent(old_dir, new_dir):
            self.tessdata_dir.blockSignals(True)
            self.tessdata_dir.setText(cleaned)
            self.tessdata_dir.blockSignals(False)
            if old_raw != cleaned:
                self.dialog.s.set("tesseract_tessdata_dir", cleaned)
                self.dialog.controller.reset_ocr_backend()
            return

        if has_app_tessdata_cache(old_dir) or installed_app_tessdata_languages(old_dir):
            confirmed = confirm_directory_move(
                self,
                title="Move Tesseract Language Packs",
                subject="App-downloaded Tesseract language packs",
                source=old_dir,
                destination=new_dir,
            )
            if not confirmed:
                self.tessdata_dir.blockSignals(True)
                self.tessdata_dir.setText(old_raw)
                self.tessdata_dir.blockSignals(False)
                return
            try:
                move_tessdata_files(old_dir, new_dir)
            except Exception as exc:
                self.message.setText(f"Could not move Tesseract language packs: {exc}")
                self.tessdata_dir.blockSignals(True)
                self.tessdata_dir.setText(old_raw)
                self.tessdata_dir.blockSignals(False)
                return

        self.tessdata_dir.blockSignals(True)
        self.tessdata_dir.setText(cleaned)
        self.tessdata_dir.blockSignals(False)
        self.dialog.s.set("tesseract_tessdata_dir", cleaned)
        self.dialog.controller.reset_ocr_backend()

    def open_tessdata_folder(self) -> None:
        path = default_tessdata_directory(str(self.dialog.s.get("tesseract_tessdata_dir", "")))
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def delete_downloaded_packs(self) -> None:
        path = default_tessdata_directory(str(self.dialog.s.get("tesseract_tessdata_dir", "")))
        box = MessageBox(
            "Delete downloaded language packs",
            f"Delete app-downloaded Tesseract language packs in:\n{path}\n\n"
            "System-installed Tesseract language packs will not be touched.",
            self.window(),
        )
        if box.exec():
            self.service.delete_models("Tesseract")

    def refresh(self, *_args: object) -> None:
        busy = self.service.busy
        state = self.service.status.get("Tesseract")
        ready = bool(state and state.get("runtime_ready", False))
        languages = list(state.get("languages", [])) if state else []
        app_languages = list(state.get("app_languages", [])) if state else []
        self._refresh_language_table(
            {str(code).casefold() for code in app_languages},
            {str(code).casefold() for code in languages},
        )
        exe_path = str(state.get("executable_path", "")) if state else ""
        installed_ver = str(state.get("installed_version", "")).strip() if state else ""
        update_info = self.service.update_info.get("Tesseract", {})
        latest_ver = str(update_info.get("latest_version", "")).strip()
        selected_ver = str(self.version.currentData() or "latest")

        if state is None:
            self.runtime_status.setText("Checking…")
            self.packs_status.setText("Checking…")
            self.status.setText("Checking Tesseract executable and language packs…")
        elif not ready:
            error = str(state.get("error") or "Tesseract is not installed.")
            self.runtime_status.setText(
                f"Not installed (latest: {latest_ver})" if latest_ver else "Not installed"
            )
            self.packs_status.setText(", ".join(app_languages) or "None")
            self.status.setText(
                f"Runtime: not installed. {error} Downloaded app packs: {', '.join(app_languages) or 'none'}."
            )
        else:
            ver_part = f"{installed_ver} · " if installed_ver else ""
            if update_info.get("update_available") and latest_ver:
                self.runtime_status.setText(
                    f"Installed ({ver_part}{exe_path or 'PATH'}) — update available ({latest_ver})"
                )
            else:
                self.runtime_status.setText(f"Installed ({ver_part}{exe_path or 'PATH'})")
            self.packs_status.setText(", ".join(languages) or "None")
            self.status.setText(
                f"Runtime: installed ({exe_path or 'PATH'}). "
                f"Installed languages: {', '.join(languages) or 'none'}."
            )

        install_dir_val = str(self.dialog.s.get("tesseract_install_dir", ""))
        tessdata_dir_val = str(self.dialog.s.get("tesseract_tessdata_dir", ""))
        if exe_path:
            self.runtime_path_label.setText(str(Path(exe_path).parent))
        elif install_dir_val.strip():
            self.runtime_path_label.setText(str(Path(install_dir_val.strip()).expanduser()))
        else:
            self.runtime_path_label.setText("System default (not installed)")
        self.tessdata_path_label.setText(str(default_tessdata_directory(tessdata_dir_val)))

        if not ready:
            self.install.setText("Install Tesseract")
        elif selected_ver != "latest" and installed_ver and selected_ver.lstrip("vV") != installed_ver.lstrip("vV"):
            self.install.setText(f"Install {selected_ver}")
        elif update_info.get("update_available"):
            self.install.setText("Update Tesseract")
        else:
            self.install.setText("Reinstall Tesseract")
        self.install.setEnabled(not busy)
        self.uninstall.setEnabled(not busy and ready)
        self.download.setEnabled(not busy)
        if ready and not languages:
            self.models_step_hint.setText(
                "⚠ Next step: Download at least one language pack below to activate Tesseract."
            )
            self.models_step_hint.show()
        else:
            self.models_step_hint.hide()

        if state is None:
            self.flow_banner.set_steps([
                ("Step 1 · Runtime", "Checking…", "pending"),
                ("Step 2 · Language Packs", "Checking…", "pending"),
                ("Ready", "Checking…", "pending"),
            ])
        else:
            ver_part = f" · v{installed_ver}" if installed_ver else ""
            step1 = (
                "Step 1 · Runtime",
                f"Installed{ver_part}" if ready else "Not installed",
                "done" if ready else "active",
            )
            if languages:
                preview = ", ".join(languages[:4]) + (f" +{len(languages) - 4}" if len(languages) > 4 else "")
                step2 = ("Step 2 · Language Packs", f"{len(languages)} installed ({preview})", "done")
            else:
                step2 = (
                    "Step 2 · Language Packs",
                    "Download at least 1 pack" if ready else "Waiting for Step 1",
                    "warning" if ready else "pending",
                )
            is_ready_all = ready and bool(languages)
            step3 = (
                "Ready",
                "Ready to capture" if is_ready_all else "Complete Step 1 & 2",
                "done" if is_ready_all else "pending",
            )
            self.flow_banner.set_steps([step1, step2, step3])
        self.delete.setEnabled(not busy and bool(state and state.get("tessdata_exists", False)))
        self.refresh_button.setEnabled(not busy)
        self.cancel.setEnabled(busy)
        self.progress_bar.setVisible(busy and not self.download_card.is_active())
        other_notice = self.service.busy_notice_for("Tesseract")
        if other_notice:
            self.message.setText(other_notice)
        elif not busy and self.message.text().startswith("Currently setting up "):
            self.message.setText("")
        current_loc = str(self.dialog.s.get("tesseract_loc", ""))
        if hasattr(self.dialog, "_tes_path") and self.dialog._tes_path.text() != current_loc:
            self.dialog._tes_path.blockSignals(True)
            self.dialog._tes_path.setText(current_loc)
            self.dialog._tes_path.blockSignals(False)
        for control in self.controls:
            control.setEnabled(not busy)
        self.language_search.setEnabled(not busy)
        self.language_table.setEnabled(not busy and self.language_table.rowCount() > 0)

    def on_progress(self, engine: str, message: str) -> None:
        if engine == "Tesseract":
            self.message.setText(message)
            self.console.append_line(message)

    def on_update_checked(self, engine: str, payload: object) -> None:
        if engine != "Tesseract" or not isinstance(payload, dict):
            return
        versions = [str(v) for v in payload.get("available_versions", []) if isinstance(v, str)]
        latest = str(payload.get("latest_version", "")).strip()
        if versions:
            self._populate_versions(versions, latest_version=latest)
        installed = str(payload.get("installed_version", "")).strip()
        if not installed:
            self.message.setText(f"Latest available Tesseract version: {latest or 'unknown'}.")
        elif payload.get("update_available"):
            self.message.setText(
                f"Update available: installed {installed} → target {payload.get('target_version', latest)}."
            )
        else:
            self.message.setText(f"Tesseract is up to date ({installed}).")
        self.refresh()

    def on_finished(self, engine: str, action: str, error: str) -> None:
        if engine != "Tesseract":
            return
        if action == "check_update":
            if error:
                self.message.setStyleSheet("color: #ef4444; font-weight: 600;")
                self.message.setText(error)
                self.console.append_line(f"ERROR: {error}")
            return
        from qfluentwidgets import InfoBar, InfoBarPosition

        action_label = action.replace("_", " ").capitalize()
        summary = error or f"{action_label} completed."
        if error:
            self.message.setStyleSheet("color: #ef4444; font-weight: 600;")
            self.message.setText(summary)
            self.console.append_line(f"ERROR: {error}")
            if "cancelled" not in error.lower():
                self.console.set_expanded(True)
                parent_win = self.window() if self.isVisible() else None
                if parent_win is not None and parent_win.isVisible():
                    InfoBar.error(
                        title=f"Tesseract {action_label.lower()} failed",
                        content=error,
                        orient=Qt.Orientation.Horizontal,
                        isClosable=True,
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=9000,
                        parent=parent_win,
                    )
        else:
            self.message.setStyleSheet("")
            self.message.setText(summary)
            self.console.append_line(f"✓ {summary}")


def build_tesseract_page(dialog: Any) -> QWidget:
    """Build the Tesseract OCR setup and settings page."""
    return TesseractSettings(dialog)


def build_ocr_page(dialog: Any) -> QWidget:
    """Engine selection, independent engine settings, and shared capture corrections."""
    w = QWidget()
    vl = QVBoxLayout(w)
    grp_engine = SettingsCardGroup("OCR", w)
    dialog._cb_ocr_backend = ComboBox()
    def update_choices(*_args: object) -> None:
        combo = dialog._cb_ocr_backend
        ready = dialog.controller.ocr.ready_engines()
        combo.blockSignals(True)
        combo.clear()
        combo.setPlaceholderText("Choose a ready OCR" if ready else "Set up an OCR below")
        combo.addItems(ready)
        combo.setCurrentIndex(combo.findText(dialog.controller.active_ocr_backend_name()))
        combo.blockSignals(False)
        combo.setEnabled(bool(ready) and not dialog.controller.ocr.busy)

    update_choices()
    dialog.controller.ocr.changed.connect(update_choices)
    dialog.controller.ocr.busy_changed.connect(update_choices)
    dialog._cb_ocr_backend.currentTextChanged.connect(lambda name: on_ocr_backend_changed(dialog, name))

    def _open_ocr_guide() -> None:
        def _jump_to(engine_name: str) -> None:
            if hasattr(dialog, "_ocr_sections") and engine_name in OCR_ENGINES:
                dialog._ocr_sections.setCurrentItem(engine_name)
                dialog._ocr_stack.setCurrentIndex(OCR_ENGINES.index(engine_name))

        guide = OCRRecommendationDialog(dialog.window(), on_select_engine=_jump_to)
        guide.exec()

    btn_recommend = PushButton("Which OCR should I use?", grp_engine)
    btn_recommend.setIcon(load_qta_icon("mdi6.star-outline"))
    btn_recommend.setToolTip("Compare all OCR engines and see app recommendations")
    btn_recommend.clicked.connect(_open_ocr_guide)

    grp_engine.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.text-recognition"),
            "OCR backend",
            "Only ready engines can be selected. Use the tabs below to set up another engine.",
            make_row_widget(dialog._cb_ocr_backend, btn_recommend),
            grp_engine,
        )
    )

    timeout = bind_spin("ocr_timeout", dialog.s, 10, 900)

    def refresh_timeout() -> None:
        for engine in ("PaddleOCR", "EasyOCR"):
            dialog.controller.ocr.refresh(engine)

    _timeout_refresh_debouncer = Debouncer(timeout, 260, refresh_timeout)
    timeout.valueChanged.connect(_timeout_refresh_debouncer.trigger)
    timeout.editingFinished.connect(_timeout_refresh_debouncer.flush)
    grp_engine.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.timer-outline"),
            "Neural OCR timeout (seconds)",
            "Maximum time for a model to load and recognize a capture.",
            timeout,
            grp_engine,
        )
    )
    vl.addWidget(grp_engine)

    # ── Shared App-Managed uv Runtime Card Group ──
    grp_uv = SettingsCardGroup("Python Runtime Manager (uv)", w)

    uv_mode_combo = ComboBox()
    uv_mode_combo.setObjectName("ocr_uv_mode")
    uv_mode_combo.addItem("App-managed only (default)", userData="app_only")
    uv_mode_combo.addItem("Prefer app-managed, then system PATH", userData="auto")
    uv_mode_combo.addItem("System PATH only", userData="system")
    saved_uv_mode = str(dialog.s.get("uv_mode", "app_only"))
    uv_mode_combo.setCurrentIndex(max(0, uv_mode_combo.findData(saved_uv_mode)))

    uv_dir_edit = LineEdit()
    uv_dir_edit.setObjectName("ocr_uv_directory")
    uv_dir_edit.setMinimumWidth(80)
    uv_dir_edit.setText(str(dialog.s.get("uv_directory", "")))
    uv_dir_edit.setPlaceholderText(str(uv_directory("")))
    btn_uv_browse = PushButton("Browse")
    btn_uv_open = PushButton("Open")

    uv_dir_row = QWidget(grp_uv)
    uv_dir_row.setMinimumWidth(0)
    uv_dir_layout = QHBoxLayout(uv_dir_row)
    uv_dir_layout.setContentsMargins(0, 0, 0, 0)
    uv_dir_layout.setSpacing(6)
    uv_dir_layout.addWidget(uv_dir_edit, 1)
    uv_dir_layout.addWidget(btn_uv_browse)
    uv_dir_layout.addWidget(btn_uv_open)

    uv_actions_row = QWidget(grp_uv)
    uv_actions_layout = QHBoxLayout(uv_actions_row)
    uv_actions_layout.setContentsMargins(0, 0, 0, 0)
    uv_actions_layout.setSpacing(6)
    btn_uv_install = PushButton("Install uv")
    btn_uv_install.setObjectName("btn_install_app_uv")
    btn_uv_uninstall = PushButton("Uninstall")
    btn_uv_uninstall.setObjectName("btn_uninstall_app_uv")
    btn_uv_cancel = PushButton("Cancel")
    btn_uv_cancel.setVisible(False)
    uv_actions_layout.addWidget(btn_uv_install)
    uv_actions_layout.addWidget(btn_uv_uninstall)
    uv_actions_layout.addWidget(btn_uv_cancel)

    uv_status_card = WidgetSettingCard(
        load_qta_icon("mdi6.package-variant-closed"),
        "App-managed uv",
        "",
        uv_actions_row,
        grp_uv,
    )

    uv_progress_bar = IndeterminateProgressBar(w)
    uv_progress_bar.setVisible(False)
    uv_progress_label = QLabel("", w)
    uv_progress_label.setWordWrap(True)
    uv_progress_label.setVisible(False)
    uv_console = OCRSetupConsole("uv output", w)

    uv_busy_state = {"active": False}

    def _refresh_uv_ui(*_args: object) -> None:
        dialog.controller.ocr.sync_uv_settings()
        busy = dialog.controller.ocr.busy
        app_uv = find_app_uv()
        sys_uv = find_system_uv()
        active_uv = find_uv()
        mode = str(dialog.s.get("uv_mode", "app_only"))
        if mode == "system":
            detail = f"Using system uv: {sys_uv}" if sys_uv else "System uv not found on PATH."
        elif app_uv:
            detail = f"App-managed uv installed at: {app_uv}"
        elif active_uv and mode != "app_only":
            detail = f"Using system uv: {sys_uv} (no app-only copy installed)"
        else:
            detail = f"App-managed uv not installed yet. Target folder: {uv_directory()}"
        uv_status_card.setContent(detail)
        btn_uv_install.setText("Reinstall uv" if app_uv else "Install uv")
        btn_uv_install.setEnabled(not busy)
        btn_uv_uninstall.setEnabled(not busy and bool(app_uv))
        btn_uv_cancel.setVisible(busy and uv_busy_state["active"])
        uv_progress_bar.setVisible(busy and uv_busy_state["active"])
        uv_mode_combo.setEnabled(not busy)
        uv_dir_edit.setEnabled(not busy)
        btn_uv_browse.setEnabled(not busy)

    def _on_uv_progress(engine: str, message: str) -> None:
        if engine != "uv":
            return
        uv_progress_label.setText(message)
        uv_progress_label.setVisible(True)
        uv_status_card.setContent(message)
        uv_console.append_line(message)

    def _on_uv_finished(engine: str, action: str, error: str) -> None:
        if engine != "uv":
            return
        uv_busy_state["active"] = False
        uv_progress_bar.setVisible(False)
        btn_uv_cancel.setVisible(False)
        if error:
            uv_progress_label.setText(f"uv {action} failed: {error}")
            uv_progress_label.setVisible(True)
            uv_console.append_line(f"ERROR: {error}")
            InfoBar.error(
                "uv setup failed",
                error,
                parent=w.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000,
            )
        else:
            done_msg = "App-managed uv installed." if action == "install_uv" else "App-managed uv removed."
            uv_progress_label.setText(done_msg)
            uv_progress_label.setVisible(True)
            uv_console.append_line(f"✓ {done_msg}")
            InfoBar.success(
                "uv updated",
                done_msg,
                parent=w.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
            )
        _refresh_uv_ui()

    def _start_install_app_uv() -> None:
        uv_busy_state["active"] = True
        uv_progress_label.setText("Starting app-managed uv download…")
        uv_progress_label.setVisible(True)
        uv_progress_bar.setVisible(True)
        btn_uv_cancel.setVisible(True)
        if not dialog.controller.ocr.install_app_uv():
            uv_busy_state["active"] = False
            uv_progress_bar.setVisible(False)
            btn_uv_cancel.setVisible(False)
            uv_progress_label.setText("Another OCR operation is currently running. Wait or cancel it first.")

    def _on_uv_mode_changed(_idx: int) -> None:
        dialog.s.set("uv_mode", str(uv_mode_combo.currentData() or "app_only"))
        dialog.controller.ocr.sync_uv_settings()
        dialog.controller.ocr.changed.emit()

    def _on_uv_dir_changed() -> None:
        dialog.s.set("uv_directory", uv_dir_edit.text().strip())
        dialog.controller.ocr.sync_uv_settings()
        dialog.controller.ocr.changed.emit()

    def _browse_uv_dir() -> None:
        chosen = QFileDialog.getExistingDirectory(w, "Choose App-Managed uv Directory", str(uv_directory()))
        if chosen:
            uv_dir_edit.setText(chosen)
            _on_uv_dir_changed()

    def _open_uv_dir() -> None:
        target = uv_directory()
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _uninstall_app_uv() -> None:
        if not confirm_action(
            w,
            "Uninstall App-Managed uv?",
            f"Remove the app-only uv binary in:\n{uv_directory()}\n\nSystem-installed uv (if any) will not be touched.",
            yes_text="Uninstall",
        ):
            return
        uv_busy_state["active"] = True
        dialog.controller.ocr.uninstall_app_uv()

    uv_mode_combo.currentIndexChanged.connect(_on_uv_mode_changed)
    uv_dir_edit.editingFinished.connect(_on_uv_dir_changed)
    btn_uv_browse.clicked.connect(_browse_uv_dir)
    btn_uv_open.clicked.connect(_open_uv_dir)
    btn_uv_install.clicked.connect(_start_install_app_uv)
    btn_uv_uninstall.clicked.connect(_uninstall_app_uv)
    btn_uv_cancel.clicked.connect(dialog.controller.ocr.cancel)
    dialog.controller.ocr.changed.connect(_refresh_uv_ui)
    dialog.controller.ocr.busy_changed.connect(_refresh_uv_ui)
    dialog.controller.ocr.progress.connect(_on_uv_progress)
    dialog.controller.ocr.operation_finished.connect(_on_uv_finished)

    grp_uv.addSettingCards(
        [
            WidgetSettingCard(
                load_qta_icon("mdi6.cog-transfer-outline"),
                "uv source mode",
                "Choose the uv manager for OCR, Argos Translate and Reader speech.",
                uv_mode_combo,
                grp_uv,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.folder-cog-outline"),
                "App-managed uv location",
                "Custom directory where Screen Translate stores its private uv binary (never modifies system PATH).",
                uv_dir_row,
                grp_uv,
                stretch=1,
            ),
            uv_status_card,
        ]
    )
    _refresh_uv_ui()
    vl.addWidget(grp_uv)
    vl.addWidget(uv_progress_bar)
    vl.addWidget(uv_progress_label)
    vl.addWidget(uv_console)
    dialog._ocr_sections = ScrollableSegmentedWidget(w)
    dialog._ocr_stack = CurrentPageStackedWidget()
    if hasattr(dialog, "_sync_scroll_geometry"):
        dialog._ocr_stack.currentChanged.connect(lambda _i: dialog._sync_scroll_geometry())
    ocr_tab_builders = [
        lambda: build_tesseract_page(dialog),
        lambda: NeuralOCRSettings(dialog, "PaddleOCR"),
        lambda: NeuralOCRSettings(dialog, "EasyOCR"),
        lambda: UnlimitedOCRSettings(dialog),
        lambda: VisionSettings(dialog),
    ]
    dialog._ocr_lazy_builders = dict(enumerate(ocr_tab_builders))

    def _select_ocr_tab(index: int) -> None:
        builder = dialog._ocr_lazy_builders.pop(index, None)
        if builder is not None:
            placeholder = dialog._ocr_stack.widget(index)
            built = builder()
            dialog._ocr_stack.removeWidget(placeholder)
            if placeholder is not None:
                placeholder.deleteLater()
            dialog._ocr_stack.insertWidget(index, built)
        dialog._ocr_stack.setCurrentIndex(index)

    dialog._select_ocr_tab = _select_ocr_tab
    for index, engine in enumerate(OCR_ENGINES):
        dialog._ocr_stack.addWidget(QWidget(dialog._ocr_stack))
        dialog._ocr_sections.addItem(
            routeKey=engine,
            text=engine,
            onClick=lambda _checked=False, i=index: _select_ocr_tab(i),
        )
    active = dialog.controller.active_ocr_backend_name()
    active_index = OCR_ENGINES.index(active) if active in OCR_ENGINES else 0
    dialog._ocr_sections.setCurrentItem(active if active in OCR_ENGINES else OCR_ENGINES[0])
    _select_ocr_tab(active_index)
    vl.addWidget(dialog._ocr_sections)
    vl.addWidget(dialog._ocr_stack)
    grp_offset = SettingsCardGroup("Capture Offset Correction", w)
    grp_offset.addSettingCards(
        [
            WidgetSettingCard(
                load_qta_icon("mdi6.axis-x-arrow"),
                "Offset X",
                "Horizontal offset correction applied to capture coordinates.",
                bind_spin("offSetX", dialog.s, -500, 500),
                grp_offset,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.axis-y-arrow"),
                "Offset Y",
                "Vertical offset correction applied to capture coordinates.",
                bind_spin("offSetY", dialog.s, -500, 500),
                grp_offset,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.arrow-expand-horizontal"),
                "Offset W",
                "Width correction applied to the captured region.",
                bind_spin("offSetW", dialog.s, -500, 500),
                grp_offset,
            ),
            WidgetSettingCard(
                load_qta_icon("mdi6.arrow-expand-vertical"),
                "Offset H",
                "Height correction applied to the captured region.",
                bind_spin("offSetH", dialog.s, -500, 500),
                grp_offset,
            ),
        ]
    )
    vl.addWidget(grp_offset)
    vl.addStretch()
    return w
