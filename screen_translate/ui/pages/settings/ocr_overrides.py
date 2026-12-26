"""OCR key override settings page."""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Any

import pycountry
from PyQt6.QtCore import (
    QAbstractItemModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import (
    QHeaderView,
    QLabel,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CheckBox,
    ComboBox,
    LineEdit,
    TableWidget,
    isDarkTheme,
    setCustomStyleSheet,
)

from screen_translate.core.ocr.catalog import (
    NEURAL_ENGINES,
    OCR_ENGINES,
    UNLIMITED_OCR_ENGINE,
    custom_profile_language_map,
    ocr_model_display_label,
    parse_ocr_model_selection,
    resolve_neural_language,
    resolve_ocr_variant_id,
)
from screen_translate.core.ocr.language_compat import resolve_tesseract_language_code
from screen_translate.core.ocr.model_catalog import get_engine_models
from screen_translate.core.translation.base import TranslationBackend

from .common import Debouncer, ScrollableSegmentedWidget

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage

type OverrideRow = tuple[str, str, str, str, str]

_LANGUAGE_NAME_OVERRIDES: dict[str, str] = {
    "auto": "Auto Detect",
    "zh-CN": "Chinese (Simplified)",
    "zh-TW": "Chinese (Traditional)",
    "iw": "Hebrew",
    "jw": "Javanese",
    "mni-Mtei": "Manipuri (Meitei)",
    "pa-Arab": "Punjabi (Arabic)",
    "pt-PT": "Portuguese (Portugal)",
    "fr-CA": "French (Canada)",
    "fa-AF": "Dari",
    "ms-Arab": "Malay (Arabic)",
    "iu-Latn": "Inuktitut (Latin)",
    "sat-Latn": "Santali (Latin)",
    "crh-Latn": "Crimean Tatar (Latin)",
    "ber-Latn": "Berber (Latin)",
}


@lru_cache(maxsize=512)
def _cached_language_name(code: str) -> str:
    override = _LANGUAGE_NAME_OVERRIDES.get(code)
    if override:
        return override

    normalized = code.replace("_", "-")
    try:
        if "-" in normalized:
            language_part, script_or_region = normalized.split("-", 1)
            language = pycountry.languages.get(alpha_2=language_part.lower()) or pycountry.languages.get(
                alpha_3=language_part.lower()
            )
            if language is not None:
                region = pycountry.countries.get(alpha_2=script_or_region.upper())
                if region is not None:
                    return f"{language.name} ({region.name})"
        language = pycountry.languages.get(alpha_2=normalized.lower()) or pycountry.languages.get(
            alpha_3=normalized.lower()
        )
        if language is not None:
            return str(language.name)
    except (KeyError, AttributeError):
        pass

    return code


def language_name(code: str, backend: TranslationBackend | None = None) -> str:
    """Return a human-friendly language name for a backend language code."""
    backend_label = getattr(backend, "language_display_name", None)
    if callable(backend_label):
        try:
            label = str(backend_label(code)).strip()
            if label:
                return label
        except Exception:
            pass

    return _cached_language_name(code)


def language_code_display(code: str, backend: TranslationBackend | None = None) -> str:
    """Return a human-friendly short code for a backend language entry."""
    backend_code = getattr(backend, "language_display_code", None)
    if callable(backend_code):
        try:
            display = str(backend_code(code)).strip()
            if display:
                return display
        except Exception:
            pass
    return code


def refresh_ocr_override_backend_combo(dialog: SettingsPage) -> None:
    """Rebuild the translation-backend selector from the live controller state."""
    if not hasattr(dialog, "_cb_override_backend"):
        return
    combo = dialog._cb_override_backend
    current = combo.currentText().strip()
    names = [name for name in dialog.controller.available_backend_names() if name != "None"]
    combo.blockSignals(True)
    combo.clear()
    combo.addItems(names)
    idx = combo.findText(current)
    if idx < 0:
        idx = combo.findText(dialog.controller.active_backend_name())
    combo.setCurrentIndex(max(0, idx))
    combo.blockSignals(False)


class _OverrideSignals(QObject):
    finished = pyqtSignal(int, object, str)


class _OverrideJob(QRunnable):
    def __init__(
        self, request_id: int, backend: TranslationBackend | None, engine: str,
        codes: list[str], overrides: dict[str, str], default: str,
    ) -> None:
        super().__init__()
        self.request_id, self.backend, self.engine = request_id, backend, engine
        self.codes, self.overrides, self.default = codes, overrides, default
        self.signals = _OverrideSignals()

    def run(self) -> None:
        rows: list[OverrideRow] = []
        error = ""
        try:
            languages = self.backend.available_languages() if self.backend is not None else []
            normalizer = getattr(self.backend, "resolve_language_code", lambda code: code)
            for code in languages:
                normalized = str(normalizer(code))
                overrides = dict(self.overrides)
                if code in overrides:
                    overrides[normalized] = overrides[code]
                if self.engine in NEURAL_ENGINES:
                    resolved = resolve_neural_language(
                        self.engine, normalized, self.default, overrides, supported=self.codes
                    )
                else:
                    resolved = resolve_tesseract_language_code(normalized, self.codes, overrides)
                rows.append(
                    (
                        code,
                        language_code_display(code, self.backend),
                        language_name(code, self.backend),
                        resolved or "[Incompatible]",
                        self.overrides.get(code, ""),
                    )
                )
        except Exception as exc:
            error = str(exc)
        self.signals.finished.emit(self.request_id, rows, error)


class _OverrideLoader(QObject):
    """Load provider languages off-thread and discard outdated tab/filter requests."""

    def __init__(self, dialog: SettingsPage) -> None:
        super().__init__(dialog)
        self.dialog = dialog
        self.request_id = 0
        self.jobs: dict[int, _OverrideJob] = {}
        self.dirty = False
        self._last_key: tuple[object, ...] | None = None
        self._coalesce_timer = QTimer(self)
        self._coalesce_timer.setSingleShot(True)
        self._coalesce_timer.timeout.connect(self._run_coalesced_refresh)

    def schedule_refresh(self) -> None:
        """Coalesce rapid OCR/backend change signals and skip hidden-tab work."""
        dialog = self.dialog
        if dialog.isVisible() and not dialog._tbl_ocr_overrides.isVisible():
            self.dirty = True
            return
        self._coalesce_timer.start(40)

    def refresh_if_dirty(self) -> None:
        if self.dirty:
            self.dirty = False
            self.refresh(self.dialog._cb_override_backend.currentText())

    def _run_coalesced_refresh(self) -> None:
        self.refresh(self.dialog._cb_override_backend.currentText())

    def refresh(self, backend_name: str, *, force: bool = False) -> None:
        dialog = self.dialog
        if dialog.isVisible() and not dialog._tbl_ocr_overrides.isVisible():
            self.dirty = True
            return
        self.dirty = False
        engine = dialog._override_ocr_engine
        profile = str(getattr(dialog, "_override_ocr_profile", "") or "").strip() if engine in NEURAL_ENGINES else ""
        if dialog.controller.ocr.is_vision_engine(engine) or engine == UNLIMITED_OCR_ENGINE:
            self.request_id += 1
            self._last_key = (engine,)
            dialog._tbl_ocr_overrides.setRowCount(0)
            dialog._tbl_ocr_overrides.setEnabled(False)
            dialog._override_status.setText(
                "LLM vision translates images directly using the source and target languages. "
                "It does not use OCR language keys or overrides."
            )
            return
        codes = dialog.controller.installed_ocr_languages(engine, profile=profile or None)
        default = (
            dialog.controller.ocr.config(engine, profile=profile or None).language
            if engine in NEURAL_ENGINES
            else ""
        )
        overrides = dialog.controller.backend_ocr_overrides(backend_name, engine, profile=profile or None)
        custom_labels = (
            {key: entry.name for key, entry in custom_profile_language_map(engine, profile).items()}
            if engine in NEURAL_ENGINES and profile
            else {}
        )
        backend = dialog.controller._backends.get(backend_name)
        snapshot_key = (
            engine,
            profile,
            backend_name,
            id(backend),
            tuple(codes),
            tuple(sorted(overrides.items())),
            tuple(sorted(custom_labels.items())),
            default,
        )
        if not force and snapshot_key == self._last_key and dialog._tbl_ocr_overrides.rowCount() > 0:
            return
        self._last_key = snapshot_key
        self.request_id += 1
        job = _OverrideJob(
            self.request_id,
            backend,
            engine,
            codes,
            overrides,
            default,
        )
        job.signals.finished.connect(self.apply)
        self.jobs[self.request_id] = job
        dialog._override_status.setText("Loading language mappings…")
        dialog._tbl_ocr_overrides.setEnabled(False)
        dialog._override_delegate.codes = codes
        dialog._override_delegate.code_labels = custom_labels
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(job)

    @pyqtSlot(int, object, str)
    def apply(self, request_id: int, rows: list[OverrideRow], error: str) -> None:
        self.jobs.pop(request_id, None)
        if request_id != self.request_id:
            return
        dialog = self.dialog
        table = dialog._tbl_ocr_overrides
        sorting = table.isSortingEnabled()
        table.setUpdatesEnabled(False)
        table.setSortingEnabled(False)
        try:
            table.setRowCount(len(rows))
            for row, (code, display_code, name, resolved, override) in enumerate(rows):
                for column, value in enumerate((display_code, name, resolved, override or "(none)")):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, code if column == 0 else override)
                    if column != 3:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    table.setItem(row, column, item)
            table.setEnabled(True)
            dialog._override_status.setText(
                error or f"{len(rows)} language mappings. Double-click an override cell to edit."
            )
            apply_ocr_override_filter(dialog)
        finally:
            table.setSortingEnabled(sorting)
            table.setUpdatesEnabled(True)


class _OverrideDelegate(QStyledItemDelegate):
    """Create an editor only for the active cell, instead of hundreds of combo widgets."""

    def __init__(self, dialog: SettingsPage) -> None:
        super().__init__(dialog)
        self.dialog = dialog
        self.codes: list[str] = []
        self.code_labels: dict[str, str] = {}
        self._editing_index: QPersistentModelIndex | None = None

    def paint(
        self,
        painter: QPainter | None,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        if (
            self._editing_index is not None
            and self._editing_index.isValid()
            and index == self._editing_index
        ):
            return
        super().paint(painter, option, index)

    def createEditor(
        self, parent: QWidget | None, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex,
    ) -> ComboBox:
        editor = ComboBox(parent)
        self._editing_index = QPersistentModelIndex(index)
        bg = "#2b2b2b" if isDarkTheme() else "#ffffff"
        qss = f"ComboBox {{ background-color: {bg}; }}"
        editor.setAutoFillBackground(True)
        setCustomStyleSheet(editor, qss, qss)
        code = self.dialog._tbl_ocr_overrides.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)
        engine = self.dialog._override_ocr_engine
        profile = (
            str(getattr(self.dialog, "_override_ocr_profile", "") or "").strip()
            if engine in NEURAL_ENGINES
            else ""
        )
        editor.setProperty("overrideContext", (
            engine, profile, self.dialog._cb_override_backend.currentText(), str(code),
        ))
        editor.setUpdatesEnabled(False)
        editor.blockSignals(True)
        editor.setMaxVisibleItems(15)
        editor.addItem("(none)", userData="")
        for item_code in self.codes:
            custom_name = self.code_labels.get(item_code, "")
            label = f"{item_code} — {custom_name}" if custom_name else item_code
            editor.addItem(label, userData=item_code)
        editor.blockSignals(False)
        editor.setUpdatesEnabled(True)
        editor.currentIndexChanged.connect(lambda _index: self.commitData.emit(editor))
        self.dialog._tbl_ocr_overrides.viewport().update()
        return editor

    def destroyEditor(
        self,
        editor: QWidget | None,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        self._editing_index = None
        super().destroyEditor(editor, index)
        self.dialog._tbl_ocr_overrides.viewport().update()

    def setEditorData(self, editor: Any, index: QModelIndex | QPersistentModelIndex) -> None:
        editor.blockSignals(True)
        editor.setCurrentIndex(max(0, editor.findData(index.data(Qt.ItemDataRole.UserRole))))
        editor.blockSignals(False)

    def setModelData(
        self, editor: Any, model: QAbstractItemModel | None, index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        # A tab switch can commit an old editor. Always save to the scope it was opened for.
        engine, profile, provider, code = editor.property("overrideContext")
        value = str(editor.currentData() or "")
        if profile:
            self.dialog.controller.set_backend_ocr_override(
                provider, code, value, ocr_engine=engine, profile=profile,
            )
        else:
            self.dialog.controller.set_backend_ocr_override(
                provider, code, value, ocr_engine=engine,
            )


def refresh_ocr_override_profile_combo(
    dialog: SettingsPage,
    engine: str,
    preferred_profile: str | None = None,
) -> str:
    """Populate the model-profile selector for *engine* and return the active profile ID."""
    if not hasattr(dialog, "_cb_override_profile"):
        return ""
    combo = dialog._cb_override_profile
    lbl = getattr(dialog, "_lbl_override_profile", None)
    is_neural = engine in NEURAL_ENGINES
    combo.setVisible(is_neural)
    if lbl is not None:
        lbl.setVisible(is_neural)
    if not is_neural:
        combo.blockSignals(True)
        combo.clear()
        combo.blockSignals(False)
        dialog._override_ocr_profile = ""
        return ""

    models = list(get_engine_models(engine))
    default_variant = dialog.controller.ocr.config(engine).variant
    target = (
        resolve_ocr_variant_id(engine, preferred_profile)
        if preferred_profile and preferred_profile.strip()
        else (
            str(getattr(dialog, "_override_ocr_profile", "") or "").strip()
            if getattr(dialog, "_override_ocr_engine", "") == engine
            else ""
        )
    ) or default_variant

    combo.blockSignals(True)
    try:
        combo.clear()
        seen: set[str] = set()
        for spec in models:
            if spec.id in seen:
                continue
            seen.add(spec.id)
            combo.addItem(spec.label, userData=spec.id)
        if target and target not in seen:
            combo.addItem(ocr_model_display_label(engine, target), userData=target)
        idx = combo.findData(target)
        if idx < 0:
            idx = max(0, combo.findData(default_variant))
        combo.setCurrentIndex(max(0, idx))
        resolved = str(combo.currentData() or default_variant)
    finally:
        combo.blockSignals(False)
    dialog._override_ocr_profile = resolved
    return resolved


def select_override_profile(dialog: SettingsPage, profile_id: str) -> None:
    """Switch the active model profile on the OCR Key Overrides page."""
    engine = getattr(dialog, "_override_ocr_engine", "")
    if engine not in NEURAL_ENGINES:
        return
    cleaned = resolve_ocr_variant_id(engine, profile_id) if profile_id else ""
    if hasattr(dialog, "_cb_override_profile"):
        idx = dialog._cb_override_profile.findData(cleaned)
        if idx >= 0 and dialog._cb_override_profile.currentIndex() != idx:
            dialog._cb_override_profile.blockSignals(True)
            dialog._cb_override_profile.setCurrentIndex(idx)
            dialog._cb_override_profile.blockSignals(False)
    dialog._override_ocr_profile = cleaned or dialog.controller.ocr.config(engine).variant
    profile_label = ocr_model_display_label(engine, dialog._override_ocr_profile)
    header_text = f"{engine} ({profile_label}) Key Override" if profile_label else f"{engine} Key Override"
    if hasattr(dialog, "_tbl_ocr_overrides"):
        dialog._tbl_ocr_overrides.setHorizontalHeaderLabels(["Code", "Name", "Resolved", header_text])
        refresh_ocr_override_table(dialog, dialog._cb_override_backend.currentText())


def refresh_ocr_override_table(dialog: SettingsPage, backend_name: str) -> None:
    if hasattr(dialog, "_override_loader"):
        dialog._override_loader.refresh(backend_name)


def select_override_engine(dialog: SettingsPage, engine: str, *, profile: str | None = None) -> None:
    base, model_part, _bucket = parse_ocr_model_selection(engine)
    if base in OCR_ENGINES:
        engine = base
    preferred_profile = profile or model_part
    if not hasattr(dialog, "_tbl_ocr_overrides"):
        if hasattr(dialog, "_ensure_page_built"):
            dialog._ensure_page_built(3)
        if not hasattr(dialog, "_tbl_ocr_overrides"):
            dialog._override_ocr_engine = engine
            dialog._override_ocr_profile = preferred_profile or ""
            return
    previous_engine = getattr(dialog, "_override_ocr_engine", "")
    dialog._override_ocr_engine = engine
    dialog._override_ocr_sections.setCurrentItem(engine)
    active_profile = refresh_ocr_override_profile_combo(
        dialog,
        engine,
        preferred_profile=preferred_profile if (preferred_profile or previous_engine != engine) else None,
    )
    if engine in NEURAL_ENGINES and active_profile:
        profile_label = ocr_model_display_label(engine, active_profile)
        header_text = f"{engine} ({profile_label}) Key Override"
    else:
        header_text = f"{engine} Key Override"
    dialog._tbl_ocr_overrides.setHorizontalHeaderLabels(["Code", "Name", "Resolved", header_text])
    for control in (dialog._cb_override_backend, dialog._le_ocr_override_search, dialog._chk_show_incompatible):
        control.setEnabled(
            not dialog.controller.ocr.is_vision_engine(engine) and engine != UNLIMITED_OCR_ENGINE
        )
    refresh_ocr_override_table(dialog, dialog._cb_override_backend.currentText())


def apply_ocr_override_filter(dialog: SettingsPage, text: str = "") -> None:
    if not hasattr(dialog, "_tbl_ocr_overrides"):
        return
    table = dialog._tbl_ocr_overrides
    needle = dialog._le_ocr_override_search.text().strip().lower()
    show_incompatible = dialog._chk_show_incompatible.isChecked()
    was_updates_enabled = table.updatesEnabled()
    table.setUpdatesEnabled(False)
    try:
        for row in range(table.rowCount()):
            values = [
                table.item(row, column).text()
                for column in range(4)
                if table.item(row, column) is not None
            ]
            incompatible = "[Incompatible]" in values
            hidden = (not show_incompatible and incompatible) or (
                bool(needle) and needle not in " ".join(values).lower()
            )
            table.setRowHidden(row, hidden)
    finally:
        table.setUpdatesEnabled(was_updates_enabled)


def set_ocr_override(
    dialog: SettingsPage, backend_name: str, language_code: str, ocr_code: str, row_index: int | None = None
) -> None:
    engine = dialog._override_ocr_engine
    profile = str(getattr(dialog, "_override_ocr_profile", "") or "").strip() if engine in NEURAL_ENGINES else ""
    if profile:
        dialog.controller.set_backend_ocr_override(
            backend_name, language_code, ocr_code, ocr_engine=engine, profile=profile
        )
    else:
        dialog.controller.set_backend_ocr_override(
            backend_name, language_code, ocr_code, ocr_engine=engine
        )


def build_ocr_overrides_page(dialog: SettingsPage) -> QWidget:
    w = QWidget()
    layout = QVBoxLayout(w)
    initial_engine = dialog.controller.active_ocr_backend_name()
    dialog._override_ocr_engine = initial_engine
    dialog._override_ocr_profile = ""
    dialog._override_ocr_sections = ScrollableSegmentedWidget(w)
    for engine in OCR_ENGINES:
        dialog._override_ocr_sections.addItem(
            routeKey=engine,
            text=engine,
            onClick=lambda _checked=False, name=engine: select_override_engine(dialog, name),
        )
    layout.addWidget(dialog._override_ocr_sections)
    group, form = dialog._group_form("OCR language overrides")
    description = BodyLabel(
        "Each OCR engine, model profile, and translation provider has its own language mappings. "
        "Setting an override here takes priority over automatic language matching. "
        "For PaddleOCR and EasyOCR, choose the model profile below to configure its supported or manual "
        "language keys (you can assign keys before downloading the model)."
    )
    description.setWordWrap(True)
    form.addRow(description)
    dialog._lbl_override_profile = QLabel("OCR model profile:", group)
    dialog._cb_override_profile = ComboBox(group)
    dialog._cb_override_profile.setObjectName("ocr_override_profile_combo")
    dialog._cb_override_profile.currentIndexChanged.connect(
        lambda _idx: select_override_profile(dialog, str(dialog._cb_override_profile.currentData() or ""))
    )
    form.addRow(dialog._lbl_override_profile, dialog._cb_override_profile)
    dialog._cb_override_backend = ComboBox()
    refresh_ocr_override_backend_combo(dialog)
    dialog._cb_override_backend.currentTextChanged.connect(lambda name: refresh_ocr_override_table(dialog, name))
    form.addRow("Translation provider:", dialog._cb_override_backend)
    dialog._le_ocr_override_search = LineEdit()
    dialog._le_ocr_override_search.setPlaceholderText("Search language code, name, resolved key, or override…")
    _override_search_debouncer = Debouncer(
        dialog._le_ocr_override_search,
        150,
        lambda: apply_ocr_override_filter(dialog, dialog._le_ocr_override_search.text()),
    )
    dialog._le_ocr_override_search.textChanged.connect(_override_search_debouncer.trigger)
    form.addRow("Search:", dialog._le_ocr_override_search)
    dialog._chk_show_incompatible = CheckBox("Show incompatible languages")
    dialog._chk_show_incompatible.setChecked(True)
    dialog._chk_show_incompatible.toggled.connect(lambda _checked: apply_ocr_override_filter(dialog))
    form.addRow(dialog._chk_show_incompatible)
    dialog._override_status = BodyLabel()
    form.addRow(dialog._override_status)
    layout.addWidget(group)
    table = dialog._tbl_ocr_overrides = TableWidget()
    table.setBorderVisible(True)
    table.setBorderRadius(8)
    table.setMinimumHeight(400)
    table.setColumnCount(4)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(38)
    table.setSortingEnabled(True)
    header = table.horizontalHeader()
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    table.setColumnWidth(2, 130)
    table.setColumnWidth(3, 200)
    dialog._override_delegate = _OverrideDelegate(dialog)
    table.setItemDelegateForColumn(3, dialog._override_delegate)
    layout.addWidget(table, 1)
    dialog._override_loader = _OverrideLoader(dialog)

    def refresh_providers() -> None:
        refresh_ocr_override_backend_combo(dialog)
        dialog._override_loader.schedule_refresh()

    def on_models_catalog_loaded(engine: str, _payload: object) -> None:
        if engine == getattr(dialog, "_override_ocr_engine", ""):
            refresh_ocr_override_profile_combo(dialog, engine)
            dialog._override_loader.schedule_refresh()

    def on_ocr_changed() -> None:
        if getattr(dialog, "_override_ocr_engine", "") in NEURAL_ENGINES:
            refresh_ocr_override_profile_combo(dialog, dialog._override_ocr_engine)
        dialog._override_loader.schedule_refresh()

    dialog.controller.translation_backends_reloaded.connect(refresh_providers)
    dialog.controller.ocr.changed.connect(on_ocr_changed)
    if hasattr(dialog.controller.ocr, "models_catalog_loaded"):
        dialog.controller.ocr.models_catalog_loaded.connect(on_models_catalog_loaded)
    select_override_engine(dialog, initial_engine)
    return w
