"""Reusable UI widgets."""

from .changelog_dialog import (
    ChangelogDialog,
    load_changelog_text,
    mark_changelog_seen,
    parse_changelog_sections,
    should_show_update_changelog,
)
from .dictionary_text_edit import DictionaryTextEdit
from .icon_picker import IconPickerButton, IconPickerDialog, IconPickerToolButton
from .icons import bind_toggle_qta_icon, load_colored_qta_icon, load_primary_qta_icon, load_qta_icon
from .info_banner_card import InfoBannerCard
from .language_flags import language_flag_icon
from .ocr_model_selector import AddOCRModelDialog, OCRModelInfoCard, OCRModelSelectorWidget
from .ocr_setup import (
    OCRRecommendationDialog,
    OCRSetupConsole,
    OCRSetupFlowBanner,
    OCRSystemRequirementsCard,
)
from .profile_bar import LLMProfileBar
from .setting_cards import (
    SettingsCardGroup,
    WidgetSettingCard,
    make_row_widget,
    make_switch_setting_card,
)
from .suggestion_combo import SuggestionComboBox
from .update_dialog import UpdateAvailableDialog, UpgradeProgressCard, parse_release_changelog

__all__ = [
    "AddOCRModelDialog",
    "ChangelogDialog",
    "DictionaryTextEdit",
    "IconPickerButton",
    "IconPickerDialog",
    "IconPickerToolButton",
    "InfoBannerCard",
    "LLMProfileBar",
    "OCRModelInfoCard",
    "OCRModelSelectorWidget",
    "OCRRecommendationDialog",
    "OCRSetupConsole",
    "OCRSetupFlowBanner",
    "OCRSystemRequirementsCard",
    "SettingsCardGroup",
    "SuggestionComboBox",
    "UpdateAvailableDialog",
    "UpgradeProgressCard",
    "WidgetSettingCard",
    "bind_toggle_qta_icon",
    "language_flag_icon",
    "load_changelog_text",
    "load_colored_qta_icon",
    "load_primary_qta_icon",
    "load_qta_icon",
    "make_row_widget",
    "make_switch_setting_card",
    "mark_changelog_seen",
    "parse_changelog_sections",
    "parse_release_changelog",
    "should_show_update_changelog",
]
