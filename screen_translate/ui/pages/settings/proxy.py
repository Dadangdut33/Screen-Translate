"""Dedicated Proxy settings page with collections and per-method routing."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFocusEvent
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    LineEdit,
    PlainTextEdit,
    PushButton,
)

from screen_translate.core.translation.proxy import (
    OCR_PROXY_TARGETS,
    PROXY_ASSIGN_INHERIT,
    PROXY_ASSIGN_NONE,
    PROXY_TARGET_OCR_DEFAULT,
    PROXY_TARGET_OCR_UNLIMITED,
    PROXY_TARGET_OCR_VISION,
    PROXY_TARGET_TRANSLATION_DEEPL,
    PROXY_TARGET_TRANSLATION_DEFAULT,
    PROXY_TARGET_TRANSLATION_LIBRE,
    PROXY_TARGET_TRANSLATION_OPENAI_COMPATIBLE,
    PROXY_TARGET_TRANSLATION_OPENROUTER,
    PROXY_TARGET_TRANSLATION_TRANSLATORS,
    TRANSLATION_PROXY_TARGETS,
    get_proxy_assignments,
    get_proxy_collections,
    target_uses_collection,
)
from screen_translate.ui.widgets import (
    SettingsCardGroup,
    load_qta_icon,
    make_switch_setting_card,
)

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage


class _ChangeTrackedLineEdit(LineEdit):
    """LineEdit that invokes *on_commit* on focus/Enter only when text changed."""

    def __init__(self, on_commit: Callable[[str], None]) -> None:
        super().__init__()
        self._committed_text = ""
        self._on_commit = on_commit
        self.editingFinished.connect(self._maybe_commit)

    def set_committed_text(self, text: str) -> None:
        self._committed_text = text
        self.setText(text)

    def _maybe_commit(self) -> None:
        current = self.text()
        if current == self._committed_text:
            return
        self._committed_text = current
        self._on_commit(current)


class _ChangeTrackedPlainTextEdit(PlainTextEdit):
    """Multi-line editor that invokes *on_commit* on focus-out only if changed."""

    def __init__(self, placeholder: str, on_commit: Callable[[str], None]) -> None:
        super().__init__()
        self._committed_text = ""
        self._on_commit = on_commit
        self.setPlaceholderText(placeholder)
        self.setFixedHeight(72)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_committed_text(self, text: str) -> None:
        self._committed_text = text
        self.setPlainText(text)

    def focusOutEvent(self, event: QFocusEvent | None) -> None:
        super().focusOutEvent(event)
        current = self.toPlainText()
        if current == self._committed_text:
            return
        self._committed_text = current
        self._on_commit(current)


def _reload_translation_if_ready(dialog: SettingsPage) -> None:
    reload_fn = getattr(dialog.controller, "reload_translation_backends", None)
    if callable(reload_fn):
        reload_fn()


def _notify_ocr_if_ready(dialog: SettingsPage) -> None:
    ocr = getattr(dialog.controller, "ocr", None)
    changed = getattr(ocr, "changed", None)
    if changed is not None and hasattr(changed, "emit"):
        changed.emit()


def _sync_legacy_proxy_keys(
    dialog: SettingsPage, collections: list[dict[str, str]]
) -> None:
    """Keep legacy single-proxy settings aligned with the default/first collection."""
    default_col = next(
        (col for col in collections if col["id"] == "default"),
        collections[0] if collections else None,
    )
    if default_col is None:
        return
    dialog.s.set("translation_proxy_http", default_col.get("http", ""))
    dialog.s.set("translation_proxy_https", default_col.get("https", ""))
    dialog.s.set("translation_proxy_no_proxy", default_col.get("no_proxy", ""))


def build_proxy_page(dialog: SettingsPage) -> QWidget:
    """Build the dedicated Proxy settings page."""
    w = QWidget()
    layout = QVBoxLayout(w)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(12)
    layout.setAlignment(Qt.AlignmentFlag.AlignTop)

    state: dict[str, object] = {"syncing": False}
    assignment_combos: dict[str, ComboBox] = {}
    dialog._proxy_assignment_combos = assignment_combos

    # 1. General toggle card
    grp_general = SettingsCardGroup("Proxy", w)

    def _on_proxy_enabled_toggled(checked: bool) -> None:
        new_val = bool(checked)
        if bool(dialog.s.get("translation_proxy_enabled", False)) == new_val:
            return
        dialog.s.set("translation_proxy_enabled", new_val)
        _reload_translation_if_ready(dialog)
        _notify_ocr_if_ready(dialog)

    card_enabled = make_switch_setting_card(
        icon=load_qta_icon("mdi6.server-network"),
        title="Enable proxy routing",
        content=(
            "Route Translation and OCR network requests through the configured "
            "proxy collections below."
        ),
        checked=bool(dialog.s.get("translation_proxy_enabled", False)),
        on_changed=_on_proxy_enabled_toggled,
        parent=grp_general,
    )
    dialog._chk_translation_proxy = card_enabled.switchButton
    grp_general.addSettingCard(card_enabled)
    layout.addWidget(grp_general)

    # 2. Proxy Collections editor
    grp_collections, fl_collections = dialog._group_form("Proxy Collections")

    intro = CaptionLabel(
        "Create one or more named proxy collections. Enter one proxy URL per line "
        "(when multiple lines are entered for HTTP/HTTPS, one is picked per request). "
        "NO_PROXY lists domains or IPs that should connect directly.",
        grp_collections,
    )
    intro.setWordWrap(True)
    fl_collections.addRow(intro)

    collection_bar = QWidget(grp_collections)
    collection_bar_layout = QHBoxLayout(collection_bar)
    collection_bar_layout.setContentsMargins(0, 0, 0, 0)
    collection_bar_layout.setSpacing(8)

    cb_collection = ComboBox(collection_bar)
    cb_collection.setMinimumWidth(200)
    btn_add = PushButton("Add Collection", collection_bar)
    btn_add.setIcon(load_qta_icon("mdi6.plus"))
    btn_delete = PushButton("Delete", collection_bar)
    btn_delete.setIcon(load_qta_icon("mdi6.delete-outline"))

    collection_bar_layout.addWidget(cb_collection, 1)
    collection_bar_layout.addWidget(btn_add)
    collection_bar_layout.addWidget(btn_delete)
    fl_collections.addRow("Active collection:", collection_bar)

    dialog._cb_proxy_collection = cb_collection
    dialog._btn_add_proxy_collection = btn_add
    dialog._btn_delete_proxy_collection = btn_delete

    def _current_collection_id() -> str:
        return str(cb_collection.currentData() or "").strip()

    def _refresh_assignment_combos() -> None:
        collections = get_proxy_collections(dialog.s)
        assignments = get_proxy_assignments(dialog.s)
        state["syncing"] = True
        try:
            for target, combo in assignment_combos.items():
                is_default_target = target in {
                    PROXY_TARGET_TRANSLATION_DEFAULT,
                    PROXY_TARGET_OCR_DEFAULT,
                }
                combo.clear()
                if not is_default_target:
                    default_label = (
                        "Use OCR Default"
                        if target.startswith("ocr_")
                        else "Use Translation Default"
                    )
                    combo.addItem(default_label, userData=PROXY_ASSIGN_INHERIT)
                combo.addItem("Direct (No Proxy)", userData=PROXY_ASSIGN_NONE)
                for col in collections:
                    combo.addItem(col["name"], userData=col["id"])

                wanted = assignments.get(
                    target,
                    PROXY_ASSIGN_NONE if is_default_target else PROXY_ASSIGN_INHERIT,
                )
                idx = combo.findData(wanted)
                if idx < 0:
                    fallback = (
                        PROXY_ASSIGN_NONE if is_default_target else PROXY_ASSIGN_INHERIT
                    )
                    idx = combo.findData(fallback)
                combo.setCurrentIndex(max(0, idx))
        finally:
            state["syncing"] = False

    def _load_selected_collection_fields() -> None:
        collections = get_proxy_collections(dialog.s)
        selected_id = _current_collection_id()
        current = next(
            (col for col in collections if col["id"] == selected_id),
            collections[0],
        )
        state["syncing"] = True
        try:
            dialog._le_proxy_collection_name.set_committed_text(current["name"])
            dialog._proxy_http.set_committed_text(current["http"])
            dialog._proxy_https.set_committed_text(current["https"])
            dialog._proxy_no_proxy.set_committed_text(current["no_proxy"])
            btn_delete.setEnabled(len(collections) > 1)
        finally:
            state["syncing"] = False

    def _refresh_collection_selector(select_id: str | None = None) -> None:
        collections = get_proxy_collections(dialog.s)
        wanted_id = select_id or _current_collection_id() or collections[0]["id"]
        state["syncing"] = True
        try:
            cb_collection.clear()
            for col in collections:
                cb_collection.addItem(col["name"], userData=col["id"])
            idx = cb_collection.findData(wanted_id)
            cb_collection.setCurrentIndex(max(0, idx))
        finally:
            state["syncing"] = False
        _load_selected_collection_fields()

    def _commit_collection_field(field: str, value: str) -> None:
        if bool(state["syncing"]):
            return
        collections = [dict(col) for col in get_proxy_collections(dialog.s)]
        target_id = _current_collection_id()
        target_idx = next(
            (i for i, col in enumerate(collections) if col["id"] == target_id),
            0,
        )
        cleaned = value.strip() or "Collection" if field == "name" else value
        if collections[target_idx].get(field, "") == cleaned:
            return

        collections[target_idx][field] = cleaned
        edited_id = collections[target_idx]["id"]
        dialog.s.set("proxy_collections", collections)
        _sync_legacy_proxy_keys(dialog, collections)

        if field == "name":
            if dialog._le_proxy_collection_name.text() != cleaned:
                dialog._le_proxy_collection_name.set_committed_text(cleaned)
            _refresh_collection_selector(select_id=edited_id)
            _refresh_assignment_combos()
            return

        if not bool(dialog.s.get("translation_proxy_enabled", False)):
            return

        if any(target_uses_collection(dialog.s, t, edited_id) for t in TRANSLATION_PROXY_TARGETS):
            _reload_translation_if_ready(dialog)
        if any(target_uses_collection(dialog.s, t, edited_id) for t in OCR_PROXY_TARGETS):
            _notify_ocr_if_ready(dialog)

    dialog._le_proxy_collection_name = _ChangeTrackedLineEdit(
        lambda val: _commit_collection_field("name", val)
    )
    dialog._le_proxy_collection_name.setPlaceholderText("e.g. Local Clash, Work Proxy, Japan VPN")
    fl_collections.addRow("Collection name:", dialog._le_proxy_collection_name)

    dialog._proxy_http = _ChangeTrackedPlainTextEdit(
        "http://127.0.0.1:8080\nhttp://10.0.0.2:8080",
        lambda val: _commit_collection_field("http", val),
    )
    fl_collections.addRow(QLabel("HTTP proxy:"), dialog._proxy_http)

    dialog._proxy_https = _ChangeTrackedPlainTextEdit(
        "http://127.0.0.1:8080\nhttp://10.0.0.2:8080",
        lambda val: _commit_collection_field("https", val),
    )
    fl_collections.addRow(QLabel("HTTPS proxy:"), dialog._proxy_https)

    dialog._proxy_no_proxy = _ChangeTrackedPlainTextEdit(
        "localhost\n127.0.0.1",
        lambda val: _commit_collection_field("no_proxy", val),
    )
    fl_collections.addRow(QLabel("NO_PROXY:"), dialog._proxy_no_proxy)

    def _on_collection_selected(_index: int) -> None:
        if bool(state["syncing"]):
            return
        _load_selected_collection_fields()

    def _on_add_collection() -> None:
        collections = [dict(col) for col in get_proxy_collections(dialog.s)]
        existing_ids = {col["id"] for col in collections}
        existing_names = {col["name"] for col in collections}
        n = len(collections) + 1
        while f"collection_{n}" in existing_ids:
            n += 1
        new_id = f"collection_{n}"
        name_num = n
        while f"Collection {name_num}" in existing_names:
            name_num += 1
        collections.append(
            {
                "id": new_id,
                "name": f"Collection {name_num}",
                "http": "",
                "https": "",
                "no_proxy": "",
            }
        )
        dialog.s.set("proxy_collections", collections)
        _refresh_collection_selector(select_id=new_id)
        _refresh_assignment_combos()
        dialog._le_proxy_collection_name.setFocus()
        dialog._le_proxy_collection_name.selectAll()

    def _on_delete_collection() -> None:
        collections = [dict(col) for col in get_proxy_collections(dialog.s)]
        if len(collections) <= 1:
            return
        delete_id = _current_collection_id()
        translation_affected = any(
            target_uses_collection(dialog.s, t, delete_id)
            for t in TRANSLATION_PROXY_TARGETS
        )
        ocr_affected = any(
            target_uses_collection(dialog.s, t, delete_id)
            for t in OCR_PROXY_TARGETS
        )

        remaining = [col for col in collections if col["id"] != delete_id]
        if not remaining or len(remaining) == len(collections):
            return

        assignments = get_proxy_assignments(dialog.s)
        for target, assigned in list(assignments.items()):
            if assigned == delete_id:
                assignments[target] = (
                    PROXY_ASSIGN_NONE
                    if target in {PROXY_TARGET_TRANSLATION_DEFAULT, PROXY_TARGET_OCR_DEFAULT}
                    else PROXY_ASSIGN_INHERIT
                )

        dialog.s.set("proxy_collections", remaining)
        dialog.s.set("proxy_assignments", assignments)
        _sync_legacy_proxy_keys(dialog, remaining)
        _refresh_collection_selector(select_id=remaining[0]["id"])
        _refresh_assignment_combos()

        if bool(dialog.s.get("translation_proxy_enabled", False)):
            if translation_affected:
                _reload_translation_if_ready(dialog)
            if ocr_affected:
                _notify_ocr_if_ready(dialog)

    cb_collection.currentIndexChanged.connect(_on_collection_selected)
    btn_add.clicked.connect(_on_add_collection)
    btn_delete.clicked.connect(_on_delete_collection)

    layout.addWidget(grp_collections)

    # 3. Routing by Translation method
    grp_translation_routing, fl_tr_routing = dialog._group_form("Translation Method Routing")

    def _on_assignment_changed(target: str) -> None:
        if bool(state["syncing"]):
            return
        combo = assignment_combos[target]
        selected = str(combo.currentData() or "").strip()
        assignments = get_proxy_assignments(dialog.s)
        if assignments.get(target) == selected:
            return
        assignments[target] = selected
        dialog.s.set("proxy_assignments", assignments)
        if not bool(dialog.s.get("translation_proxy_enabled", False)):
            return
        if target.startswith("ocr_"):
            _notify_ocr_if_ready(dialog)
        else:
            _reload_translation_if_ready(dialog)

    translation_rows = (
        (PROXY_TARGET_TRANSLATION_DEFAULT, "Default for Translation:"),
        (PROXY_TARGET_TRANSLATION_TRANSLATORS, "Translators (Google, Bing, etc.):"),
        (PROXY_TARGET_TRANSLATION_DEEPL, "DeepL (Official API):"),
        (PROXY_TARGET_TRANSLATION_LIBRE, "LibreTranslate:"),
        (PROXY_TARGET_TRANSLATION_OPENROUTER, "OpenRouter:"),
        (PROXY_TARGET_TRANSLATION_OPENAI_COMPATIBLE, "OpenAI-compatible:"),
    )
    for target, label in translation_rows:
        combo = ComboBox(grp_translation_routing)
        combo.setMinimumWidth(240)
        assignment_combos[target] = combo
        combo.currentIndexChanged.connect(
            lambda _idx, t=target: _on_assignment_changed(t)
        )
        fl_tr_routing.addRow(label, combo)

    layout.addWidget(grp_translation_routing)

    # 4. Routing by OCR method
    grp_ocr_routing, fl_ocr_routing = dialog._group_form("OCR Method Routing")

    ocr_rows = (
        (PROXY_TARGET_OCR_DEFAULT, "Default for OCR:"),
        (PROXY_TARGET_OCR_VISION, "Vision LLM OCR:"),
        (PROXY_TARGET_OCR_UNLIMITED, "Unlimited OCR (Server / API):"),
    )
    for target, label in ocr_rows:
        combo = ComboBox(grp_ocr_routing)
        combo.setMinimumWidth(240)
        assignment_combos[target] = combo
        combo.currentIndexChanged.connect(
            lambda _idx, t=target: _on_assignment_changed(t)
        )
        fl_ocr_routing.addRow(label, combo)

    layout.addWidget(grp_ocr_routing)
    layout.addStretch(1)

    _refresh_collection_selector()
    _refresh_assignment_combos()

    return w
