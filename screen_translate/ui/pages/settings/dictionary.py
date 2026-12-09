"""Dictionary settings page."""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import ComboBox

from screen_translate.core.dictionary import clear_dictionary_cache
from screen_translate.ui.widgets import (
    SettingsCardGroup,
    WidgetSettingCard,
    load_qta_icon,
    make_switch_setting_card,
)


def build_dictionary_page(dialog: Any) -> QWidget:
    """Build the dedicated Dictionary settings section."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(12)

    grp_dict = SettingsCardGroup("Dictionary", w)
    grp_dict.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.cursor-default-click-outline"),
            title="Dictionary hover mode",
            content=(
                "Underline words on hover and click-and-hold to look up definitions "
                "(or highlight any custom text and click-and-hold). When off, hold Ctrl + click-and-hold."
            ),
            checked=bool(dialog.s.get("dictionary_hover_mode", True)),
            on_changed=lambda value: (
                dialog.controller.set_dictionary_hover_mode(value)
                if hasattr(dialog.controller, "set_dictionary_hover_mode")
                else dialog.s.set("dictionary_hover_mode", value)
            ),
            parent=grp_dict,
        )
    )

    def _on_definition_lang_changed(enabled: bool) -> None:
        dialog.s.set(
            "dictionary_definition_lang", "native" if enabled else "english"
        )
        clear_dictionary_cache()

    grp_dict.addSettingCard(
        make_switch_setting_card(
            icon=load_qta_icon("mdi6.book-open-variant"),
            title="Use native Wiktionary ({lang}.wiktionary.org)",
            content=(
                "Prefer each language's own Wiktionary edition (e.g. id.wiktionary.org) "
                "before falling back to English."
            ),
            checked=str(dialog.s.get("dictionary_definition_lang", "native"))
            .strip()
            .lower()
            == "native",
            on_changed=_on_definition_lang_changed,
            parent=grp_dict,
        )
    )

    dict_target_combo = ComboBox(grp_dict)
    dict_target_choices = (
        ("Follow app target language", ""),
        ("English", "en"),
        ("Indonesian", "id"),
        ("Japanese", "ja"),
        ("Chinese (Simplified)", "zh-CN"),
        ("Chinese (Traditional)", "zh-TW"),
        ("Korean", "ko"),
        ("Spanish", "es"),
        ("French", "fr"),
        ("German", "de"),
        ("Russian", "ru"),
        ("Portuguese", "pt"),
        ("Italian", "it"),
        ("Dutch", "nl"),
        ("Arabic", "ar"),
        ("Thai", "th"),
        ("Vietnamese", "vi"),
        ("Turkish", "tr"),
        ("Polish", "pl"),
    )
    for label, code in dict_target_choices:
        dict_target_combo.addItem(label, userData=code)
    saved_dict_target = str(
        dialog.s.get("dictionary_translate_target", "") or ""
    ).strip()
    dt_idx = dict_target_combo.findData(saved_dict_target)
    dict_target_combo.setCurrentIndex(dt_idx if dt_idx >= 0 else 0)
    dict_target_combo.currentIndexChanged.connect(
        lambda _idx: dialog.s.set(
            "dictionary_translate_target",
            str(dict_target_combo.currentData() or ""),
        )
    )
    grp_dict.addSettingCard(
        WidgetSettingCard(
            load_qta_icon("mdi6.translate"),
            "Default dictionary translation language",
            "Target language used when clicking Translate in the dictionary popup.",
            dict_target_combo,
            grp_dict,
        )
    )

    vl.addWidget(grp_dict)
    vl.addStretch(1)
    return w
