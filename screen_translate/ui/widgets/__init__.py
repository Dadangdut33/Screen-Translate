"""Reusable UI widgets."""

from .icon_picker import IconPickerButton, IconPickerDialog, IconPickerToolButton
from .icons import load_colored_qta_icon, load_qta_icon
from .info_banner_card import InfoBannerCard
from .ocr_setup import OCRSetupConsole
from .setting_cards import (
    SettingsCardGroup,
    WidgetSettingCard,
    make_row_widget,
    make_switch_setting_card,
)
from .suggestion_combo import SuggestionComboBox

__all__ = [
    "IconPickerButton",
    "IconPickerDialog",
    "IconPickerToolButton",
    "InfoBannerCard",
    "OCRSetupConsole",
    "SettingsCardGroup",
    "SuggestionComboBox",
    "WidgetSettingCard",
    "load_colored_qta_icon",
    "load_qta_icon",
    "make_row_widget",
    "make_switch_setting_card",
]
