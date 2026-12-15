"""Dedicated Backup & Import (selective Export / Import Settings) page."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PyQt6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
)

from screen_translate.config.settings import DEFAULTS
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon

from .common import confirm_action

logger = logging.getLogger(__name__)

EXPORT_SCHEMA_VERSION = 1

CREDENTIAL_KEYS: frozenset[str] = frozenset(
    {
        "vision_api_key",
        "unlimited_ocr_api_key",
        "openrouter_api_key",
        "openai_compatible_api_key",
        "libre_api_key",
        "deepl_api_key",
        "deepl_auth_key",
    }
)

EXPORT_CATEGORIES: tuple[tuple[str, str, str], ...] = (
    (
        "general",
        "General & Appearance",
        "Theme, window sizes, clipboard behavior, text processing, and logging preferences.",
    ),
    (
        "capture",
        "Capture & Capture Window",
        "Capture mode, backend, hover/idle/border opacity, colors, visibility flags, and offsets.",
    ),
    (
        "ocr",
        "OCR Engines & Overrides",
        "Active OCR engine, Tesseract/PaddleOCR/EasyOCR/Vision config, and OCR key overrides.",
    ),
    (
        "translation",
        "Translation Providers & Languages",
        "Active translation provider, source/target languages, and provider configurations.",
    ),
    (
        "hotkeys",
        "Hotkeys & Custom Actions",
        "Keyboard shortcut bindings, IPC names, task workflows, and reusable custom actions.",
    ),
    (
        "quick_menu",
        "Quick Menu",
        "Post-snip Quick Menu buttons, labels, icons, colors, and per-button workflow overrides.",
    ),
)


def classify_setting_key(key: str) -> str:
    """Map a QSettings key to one of the export/import category IDs."""
    lowered = key.lower()
    if key in {"snip_menu_items", "snip_show_action_menu", "snip_default_action"}:
        return "quick_menu"
    if key in {"hotkey_bindings", "custom_actions"} or lowered.startswith("hk_"):
        return "hotkeys"
    if (
        lowered.startswith("ocr_")
        or lowered.startswith("tesseract")
        or lowered.startswith("paddleocr_")
        or lowered.startswith("easyocr_")
        or lowered.startswith("vision_")
        or lowered.startswith("unlimited_ocr_")
        or lowered.startswith("uv_")
    ):
        return "ocr"
    if (
        lowered.startswith("capture_")
        or lowered.startswith("mask_window")
        or lowered.startswith("hide_")
        or lowered.startswith("show_query_window")
        or lowered.startswith("show_result_window")
        or lowered.startswith("offset")
        or key
        in {"keep_image", "save_cropped_image", "suppress_missing_capture_file_errors"}
    ):
        return "capture"
    if (
        key in {"engine", "sourceLang", "targetLang"}
        or lowered.startswith("libre")
        or lowered.startswith("openrouter_")
        or lowered.startswith("openai_compatible_")
        or lowered.startswith("deepl_")
        or lowered.startswith("argos_")
        or lowered.startswith("translators_")
        or lowered.startswith("anki_")
        or lowered.startswith("proxy")
    ):
        return "translation"
    return "general"


def build_settings_export_payload(
    settings: Any,
    categories: set[str],
    *,
    include_credentials: bool = False,
) -> dict[str, Any]:
    """Collect selected settings categories into a versioned JSON-serializable payload."""
    exported: dict[str, Any] = {}
    all_keys = set(DEFAULTS.keys())
    if hasattr(settings, "_qs"):
        try:
            all_keys.update(str(k) for k in settings._qs.allKeys())
        except Exception:
            pass

    for key in sorted(all_keys):
        if key == "windows_elevated_startup":
            continue  # The scheduled task is registered on this Windows account.
        cat = classify_setting_key(key)
        if cat not in categories:
            continue
        if not include_credentials and (
            key in CREDENTIAL_KEYS or "api_key" in key.lower()
        ):
            continue
        exported[key] = settings.get(key, DEFAULTS.get(key))

    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "app": "Screen Translate",
        "exported_at": datetime.now(UTC).isoformat(),
        "include_credentials": bool(include_credentials),
        "categories": sorted(categories),
        "settings": exported,
    }


def inspect_import_payload(payload: dict[str, Any]) -> dict[str, int]:
    """Return a map of ``category_id -> key_count`` found in an imported payload."""
    raw_settings = payload.get("settings")
    if not isinstance(raw_settings, dict):
        return {}
    counts: dict[str, int] = {}
    for key in raw_settings:
        if not isinstance(key, str) or key == "windows_elevated_startup":
            continue
        cat = classify_setting_key(key)
        counts[cat] = counts.get(cat, 0) + 1
    return counts


def apply_settings_import_payload(
    settings: Any,
    payload: dict[str, Any],
    categories: set[str],
    *,
    include_credentials: bool = True,
) -> int:
    """Apply selected categories from *payload* into *settings* and return count of written keys."""
    raw_settings = payload.get("settings")
    if not isinstance(raw_settings, dict):
        return 0
    written = 0
    for key, value in raw_settings.items():
        if not isinstance(key, str) or key == "windows_elevated_startup":
            continue
        cat = classify_setting_key(key)
        if cat not in categories:
            continue
        if not include_credentials and (
            key in CREDENTIAL_KEYS or "api_key" in key.lower()
        ):
            continue
        settings.set(key, value)
        written += 1
    return written


class BackupImportWidget(QWidget):
    """Dedicated settings page for selective Export and Import of app settings."""

    def __init__(self, dialog: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.dialog = dialog
        self.controller = dialog.controller
        self.s = dialog.s
        self._loaded_import_payload: dict[str, Any] | None = None
        self._loaded_import_path: Path | None = None
        self._export_checks: dict[str, CheckBox] = {}
        self._import_checks: dict[str, CheckBox] = {}

        self._build_ui()

    def _build_ui(self) -> None:
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(14)

        # ── Export Card ──
        exp_card = CardWidget(self)
        exp_vl = QVBoxLayout(exp_card)
        exp_vl.setContentsMargins(16, 14, 16, 14)
        exp_vl.setSpacing(10)

        exp_top = QHBoxLayout()
        exp_top.addWidget(StrongBodyLabel("Export Settings", exp_card), 1)
        btn_exp_all = PushButton("Select All", exp_card)
        btn_exp_all.clicked.connect(
            lambda: self._set_all_checks(self._export_checks, True)
        )
        btn_exp_none = PushButton("Select None", exp_card)
        btn_exp_none.clicked.connect(
            lambda: self._set_all_checks(self._export_checks, False)
        )
        exp_top.addWidget(btn_exp_all)
        exp_top.addWidget(btn_exp_none)
        exp_vl.addLayout(exp_top)

        exp_vl.addWidget(
            CaptionLabel(
                "Choose which sections to export to a portable JSON backup file.",
                exp_card,
            )
        )

        exp_grid = QGridLayout()
        exp_grid.setSpacing(8)
        for idx, (cat_id, label, desc) in enumerate(EXPORT_CATEGORIES):
            chk = CheckBox(label, exp_card)
            chk.setChecked(True)
            chk.setToolTip(desc)
            self._export_checks[cat_id] = chk
            exp_grid.addWidget(chk, idx // 2, idx % 2)
        exp_vl.addLayout(exp_grid)

        self.chk_export_creds = CheckBox(
            "Include API keys & credentials (off by default for safety)", exp_card
        )
        self.chk_export_creds.setChecked(False)
        exp_vl.addWidget(self.chk_export_creds)

        exp_btn_row = QHBoxLayout()
        self.btn_export = PrimaryPushButton("Export Selected to JSON…", exp_card)
        self.btn_export.setObjectName("btn_export_settings")
        self.btn_export.setIcon(load_primary_qta_icon("mdi6.export"))
        self.btn_export.clicked.connect(self._export_to_file)
        exp_btn_row.addWidget(self.btn_export)
        exp_btn_row.addStretch(1)
        exp_vl.addLayout(exp_btn_row)
        vl.addWidget(exp_card)

        # ── Import Card ──
        imp_card = CardWidget(self)
        imp_vl = QVBoxLayout(imp_card)
        imp_vl.setContentsMargins(16, 14, 16, 14)
        imp_vl.setSpacing(10)

        imp_top = QHBoxLayout()
        imp_top.addWidget(StrongBodyLabel("Import Settings", imp_card), 1)
        self.btn_load_file = PushButton("Load Backup File…", imp_card)
        self.btn_load_file.setObjectName("btn_load_import_file")
        self.btn_load_file.setIcon(load_qta_icon("mdi6.file-import-outline"))
        self.btn_load_file.clicked.connect(self._load_import_file)
        imp_top.addWidget(self.btn_load_file)
        imp_vl.addLayout(imp_top)

        self._import_file_lbl = BodyLabel(
            "No backup file loaded yet. Load a JSON file to choose which sections to restore.",
            imp_card,
        )
        self._import_file_lbl.setWordWrap(True)
        imp_vl.addWidget(self._import_file_lbl)

        imp_grid = QGridLayout()
        imp_grid.setSpacing(8)
        for idx, (cat_id, label, desc) in enumerate(EXPORT_CATEGORIES):
            chk = CheckBox(label, imp_card)
            chk.setChecked(False)
            chk.setEnabled(False)
            chk.setToolTip(desc)
            self._import_checks[cat_id] = chk
            imp_grid.addWidget(chk, idx // 2, idx % 2)
        imp_vl.addLayout(imp_grid)

        self.chk_import_creds = CheckBox(
            "Also import API keys & credentials (if present in file)", imp_card
        )
        self.chk_import_creds.setChecked(False)
        self.chk_import_creds.setEnabled(False)
        imp_vl.addWidget(self.chk_import_creds)

        imp_btn_row = QHBoxLayout()
        self.btn_import = PrimaryPushButton("Import Selected Categories", imp_card)
        self.btn_import.setObjectName("btn_apply_import_settings")
        self.btn_import.setIcon(load_primary_qta_icon("mdi6.import"))
        self.btn_import.setEnabled(False)
        self.btn_import.clicked.connect(self._apply_import)
        imp_btn_row.addWidget(self.btn_import)
        imp_btn_row.addStretch(1)
        imp_vl.addLayout(imp_btn_row)
        vl.addWidget(imp_card)
        vl.addStretch(1)

    @staticmethod
    def _set_all_checks(checks: dict[str, CheckBox], state: bool) -> None:
        for chk in checks.values():
            if chk.isEnabled():
                chk.setChecked(state)

    def _export_to_file(self) -> None:
        selected = {cat for cat, chk in self._export_checks.items() if chk.isChecked()}
        if not selected:
            InfoBar.warning(
                "Nothing selected",
                "Select at least one category to export.",
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
            )
            return
        default_name = (
            f"screen-translate-settings-{datetime.now().strftime('%Y%m%d')}.json"
        )
        path_str, _ = QFileDialog.getSaveFileName(
            self.window(),
            "Export Screen Translate Settings",
            default_name,
            "JSON Files (*.json)",
        )
        if not path_str:
            return
        payload = build_settings_export_payload(
            self.s,
            selected,
            include_credentials=self.chk_export_creds.isChecked(),
        )
        try:
            Path(path_str).write_text(
                json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            InfoBar.success(
                "Settings exported",
                f"Exported {len(payload['settings'])} setting(s) across {len(selected)} category(ies).",
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
            )
        except Exception as exc:
            logger.exception("Failed to export settings: %s", exc)
            InfoBar.error(
                "Export failed",
                str(exc),
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
            )

    def load_import_payload_from_dict(
        self, payload: dict[str, Any], source_label: str = "backup.json"
    ) -> bool:
        """Load and inspect a parsed backup payload dict into the Import UI."""
        counts = inspect_import_payload(payload)
        if not counts:
            self._loaded_import_payload = None
            self.btn_import.setEnabled(False)
            self._import_file_lbl.setText(
                f"{source_label}: No valid settings found in this file."
            )
            return False

        self._loaded_import_payload = payload
        total = sum(counts.values())
        exported_at = str(payload.get("exported_at", "") or "unknown date")
        self._import_file_lbl.setText(
            f"Loaded {source_label} ({total} setting(s), exported {exported_at}). "
            "Choose which categories to restore below:"
        )
        for cat_id, label, _desc in EXPORT_CATEGORIES:
            chk = self._import_checks[cat_id]
            cnt = counts.get(cat_id, 0)
            chk.setText(f"{label} ({cnt})" if cnt else f"{label} (not in file)")
            chk.setEnabled(cnt > 0)
            chk.setChecked(cnt > 0)

        raw_settings = payload.get("settings", {})
        has_creds = isinstance(raw_settings, dict) and any(
            k in CREDENTIAL_KEYS or "api_key" in str(k).lower() for k in raw_settings
        )
        self.chk_import_creds.setEnabled(has_creds)
        self.chk_import_creds.setChecked(False)
        self.btn_import.setEnabled(True)
        return True

    def _load_import_file(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self.window(),
            "Import Screen Translate Settings",
            "",
            "JSON Files (*.json)",
        )
        if not path_str:
            return
        path = Path(path_str)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Backup file root must be a JSON object.")
        except Exception as exc:
            InfoBar.error(
                "Invalid backup file",
                f"Could not read JSON settings file: {exc}",
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
            )
            return
        self._loaded_import_path = path
        self.load_import_payload_from_dict(payload, source_label=path.name)

    def _apply_import(self) -> None:
        if self._loaded_import_payload is None:
            return
        selected = {
            cat
            for cat, chk in self._import_checks.items()
            if chk.isEnabled() and chk.isChecked()
        }
        if not selected:
            InfoBar.warning(
                "Nothing selected",
                "Select at least one category to import.",
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
            )
            return
        if not confirm_action(
            self,
            "Import Selected Settings?",
            f"Overwrite your current settings for {len(selected)} selected category(ies)?\n\n"
            "Some UI changes may also benefit from restarting Screen Translate.",
            yes_text="Import",
        ):
            return

        written = apply_settings_import_payload(
            self.s,
            self._loaded_import_payload,
            selected,
            include_credentials=self.chk_import_creds.isChecked(),
        )
        self._refresh_live_components(selected)
        InfoBar.success(
            "Settings imported",
            f"Restored {written} setting(s) across {len(selected)} category(ies).",
            parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
        )

    def _refresh_live_components(self, categories: set[str]) -> None:
        if "hotkeys" in categories:
            mgr = getattr(self.controller, "hotkey_manager", None)
            if mgr is not None and hasattr(mgr, "reload"):
                mgr.reload()
        if "capture" in categories and self.controller.capture_window is not None:
            self.controller.capture_window.refresh_appearance()
        if "ocr" in categories:
            self.controller.ocr.refresh_all()


def build_backup_page(dialog: Any) -> QWidget:
    """Build the Backup & Import (Export / Import Settings) page."""
    return BackupImportWidget(dialog)
