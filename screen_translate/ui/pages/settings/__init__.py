"""Builders for individual settings dialog pages."""

from .appearance import build_appearance_page
from .backup import build_backup_page
from .capture import build_capture_page
from .capture_toolbar import build_capture_toolbar_page
from .dictionary import build_dictionary_page
from .general import build_general_page
from .hotkeys import build_hotkeys_page
from .monitor_debug import build_monitor_debug_page
from .ocr import build_ocr_page
from .ocr_overrides import build_ocr_overrides_page
from .performance import build_performance_page
from .proxy import build_proxy_page
from .snip_menu import build_snip_menu_page
from .sound import build_sound_page
from .storage import build_storage_page
from .translation import build_translation_page

__all__ = [
    "build_appearance_page",
    "build_backup_page",
    "build_capture_page",
    "build_capture_toolbar_page",
    "build_dictionary_page",
    "build_general_page",
    "build_hotkeys_page",
    "build_monitor_debug_page",
    "build_ocr_overrides_page",
    "build_ocr_page",
    "build_performance_page",
    "build_proxy_page",
    "build_snip_menu_page",
    "build_sound_page",
    "build_storage_page",
    "build_translation_page",
]
