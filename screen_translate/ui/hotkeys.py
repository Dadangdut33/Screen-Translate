"""Cross-OS global hotkey manager (pynput) and customizable task bindings."""

from __future__ import annotations

import copy
import logging
import os
import re
import sys
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot

from screen_translate.config.capture_presets import CAPTURE_PRESET_ACTION, load_capture_presets
from screen_translate.config.settings import DEFAULTS

if TYPE_CHECKING:
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

HOTKEY_ACTIONS: tuple[tuple[str, str, str], ...] = (
    ("snip", "Capture region (Snip)", "snip"),
    ("snip_translate", "Snip & Translate (Direct)", "snip-translate"),
    ("snip_lens", "Area Translate Overlay (Lens)", "snip-lens"),
    ("snip_ocr", "Snip OCR Only (Copy Text)", "snip-ocr"),
    ("quick_translate", "Translate Selected Text (Popup)", "quick-translate"),
    ("send_selection_to_main", "Send Selected Text to Main Window", "send-selection"),
    ("send_selection_to_dictionary", "Look Up Selected Text in Dictionary", "send-selection-dict"),
    ("capture", "Capture Window: Capture and Translate", "capture"),
    ("capture_lens", "Capture Window: Lens Overlay", "capture-lens"),
    ("capture_ocr", "Capture Window: OCR Only (Copy Text)", "capture-ocr"),
    ("capture_grab", "Capture Window: Grab Result (Copy Translation)", "capture-grab"),
    ("capture_toggle", "Capture Window: Show / Hide", "capture-toggle"),
    ("capture_live_toggle", "Capture Window: Toggle Live Monitoring", "capture-live-toggle"),
    ("capture_live_capture", "Capture Window: Toggle Live (Capture Mode)", "capture-live-capture"),
    ("capture_live_lens", "Capture Window: Toggle Live (Lens Mode)", "capture-live-lens"),
    ("capture_live_mode_toggle", "Capture Window: Switch Live Mode (Capture / Lens)", "capture-live-mode"),
    ("capture_preset_switch", "Capture Window: Switch Preset…", "capture-preset-switch"),
    ("capture_preset_cycle", "Capture Window: Cycle Next Preset", "capture-preset-cycle"),
    ("capture_screen", "Capture entire screen", "capture-screen"),
    ("capture_monitor", "Capture active monitor", "capture-monitor"),
    ("capture_region", "Capture saved region", "capture-region"),
    ("grab_result", "Grab result (Copy latest translation)", "grab-result"),
    ("mask_toggle", "Mask Window: Show / Hide", "mask-toggle"),
    ("show_main", "Show / Focus main window", "show"),
    ("toggle_main", "Toggle main window", "toggle"),
)
HOTKEY_ACTION_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Snip & Region", ("snip", "snip_translate", "snip_lens", "snip_ocr")),
    ("Selected Text (QTranslate)", ("quick_translate", "send_selection_to_main", "send_selection_to_dictionary")),
    (
        "Capture Window",
        (
            "capture",
            "capture_lens",
            "capture_ocr",
            "capture_grab",
            "capture_toggle",
            "capture_live_toggle",
            "capture_live_capture",
            "capture_live_lens",
            "capture_live_mode_toggle",
            "capture_preset_switch",
            "capture_preset_cycle",
        ),
    ),
    ("Screen & Saved Region", ("capture_screen", "capture_monitor", "capture_region")),
    ("App & Clipboard", ("grab_result", "mask_toggle", "show_main", "toggle_main")),
)

CUSTOM_ACTION_PREFIX = "custom:"


def is_custom_action_id(action_id: str) -> bool:
    """Return True when *action_id* refers to a user-defined custom action."""
    return str(action_id or "").strip().startswith(CUSTOM_ACTION_PREFIX)


def normalize_custom_action(raw: dict[str, Any], index: int = 0) -> dict[str, Any]:
    """Normalize one user-defined multi-step Custom Task definition."""
    from screen_translate.core.custom_tasks import normalize_step
    from screen_translate.core.sound import normalize_sound_override

    name = str(raw.get("name", "") or "").strip() or f"Custom Task {index + 1}"
    raw_id = str(raw.get("id", "") or "").strip()
    if not raw_id.startswith(CUSTOM_ACTION_PREFIX):
        slug = normalize_ipc_name(name) or f"task-{index + 1}"
        raw_id = f"{CUSTOM_ACTION_PREFIX}{slug}"
    icon = str(raw.get("icon", "") or "").strip() or "mdi6.star-outline"
    description = str(raw.get("description", "") or "").strip()

    raw_steps = raw.get("steps")
    steps = (
        [s for s in (normalize_step(item) for item in raw_steps) if s is not None]
        if isinstance(raw_steps, list)
        else []
    )

    result: dict[str, Any] = {
        "id": raw_id,
        "name": name,
        "description": description,
        "icon": icon,
        "steps": steps,
    }
    sound_ov = normalize_sound_override(raw.get("sound_override"))
    if (
        sound_ov.get("override_sound")
        or sound_ov.get("sound_enabled") != "default"
        or sound_ov.get("sound_file")
    ):
        result["sound_override"] = sound_ov
    return result


def load_custom_actions(settings: Any) -> list[dict[str, Any]]:
    """Load user-defined custom actions from settings."""
    raw = settings.get("custom_actions", []) if settings is not None else []
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        item = normalize_custom_action(entry, index=idx)
        base_id = item["id"]
        suffix = 2
        while item["id"] in seen:
            item["id"] = f"{base_id}-{suffix}"
            suffix += 1
        seen.add(item["id"])
        result.append(item)
    return result


def save_custom_actions(
    settings: Any, actions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Persist normalized user-defined custom actions."""
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, entry in enumerate(actions):
        if not isinstance(entry, dict):
            continue
        item = normalize_custom_action(entry, index=idx)
        base_id = item["id"]
        suffix = 2
        while item["id"] in seen:
            item["id"] = f"{base_id}-{suffix}"
            suffix += 1
        seen.add(item["id"])
        cleaned.append(item)
    settings.set("custom_actions", cleaned)
    return cleaned


def find_custom_action(settings: Any, action_id: str) -> dict[str, Any] | None:
    """Look up a user-defined custom action by its ``custom:...`` ID."""
    target = str(action_id or "").strip()
    if not is_custom_action_id(target):
        return None
    for item in load_custom_actions(settings):
        if item["id"] == target:
            return item
    return None


def action_label(action_id: str, settings: Any = None) -> str:
    """Return a human-readable label for an action ID."""
    if action_id.startswith(CAPTURE_PRESET_ACTION):
        ident = action_id.removeprefix(CAPTURE_PRESET_ACTION)
        if settings is not None:
            for preset in load_capture_presets(settings):
                if preset.id == ident:
                    return f"Capture Window: Change Preset — {preset.name}"
        return "Unavailable capture preset"
    if is_custom_action_id(action_id):
        custom = find_custom_action(settings, action_id)
        if custom is not None:
            return str(custom["name"])
        return action_id.removeprefix(CUSTOM_ACTION_PREFIX).replace("-", " ").title()
    if action_id in HOTKEY_ACTION_LABELS:
        return HOTKEY_ACTION_LABELS[action_id]
    return dict(SNIP_MENU_ACTIONS).get(action_id, action_id)


def populate_grouped_hotkey_action_combo(
    combo: Any,
    settings: Any,
    selected_action: str,
    *,
    with_icons: bool = False,
) -> None:
    """Populate a Fluent ComboBox with grouped hotkey tasks and disabled section headers."""
    from screen_translate.ui.widgets.icons import load_qta_icon

    combo.clear()
    for group_title, action_ids in HOTKEY_ACTION_GROUPS:
        combo.addItem(f"— {group_title} —", userData=None)
        if hasattr(combo, "items") and combo.items:
            combo.items[-1].isEnabled = False
        for act_id in action_ids:
            label = HOTKEY_ACTION_LABELS[act_id]
            if with_icons:
                combo.addItem(
                    label,
                    icon=load_qta_icon(default_icon_for_action(act_id)),
                    userData=act_id,
                )
            else:
                combo.addItem(label, userData=act_id)

    customs = load_custom_actions(settings)
    if customs:
        combo.addItem("— Custom Actions —", userData=None)
        if hasattr(combo, "items") and combo.items:
            combo.items[-1].isEnabled = False
        for custom in customs:
            if with_icons:
                combo.addItem(
                    custom["name"],
                    icon=load_qta_icon(custom["icon"]),
                    userData=custom["id"],
                )
            else:
                combo.addItem(custom["name"], userData=custom["id"])

    presets = load_capture_presets(settings)
    if presets:
        combo.addItem("— Capture Presets —", userData=None)
        if hasattr(combo, "items") and combo.items:
            combo.items[-1].isEnabled = False
        for preset in presets:
            act_id = f"{CAPTURE_PRESET_ACTION}{preset.id}"
            label = f"Change Preset: {preset.name}"
            if with_icons:
                combo.addItem(
                    label,
                    icon=load_qta_icon("mdi6.bookmark-outline"),
                    userData=act_id,
                )
            else:
                combo.addItem(label, userData=act_id)

    idx = combo.findData(selected_action)
    if idx < 0 and selected_action.startswith(CAPTURE_PRESET_ACTION):
        combo.addItem("Unavailable capture preset", userData=selected_action)
        idx = combo.count() - 1
    if idx < 0:
        # Select the first enabled item
        for i, item in enumerate(getattr(combo, "items", [])):
            if getattr(item, "isEnabled", True) and item.userData is not None:
                idx = i
                break
    combo.setCurrentIndex(max(0, idx))


def populate_grouped_snip_action_combo(
    combo: Any,
    settings: Any,
    selected_action: str,
    *,
    with_icons: bool = False,
) -> None:
    """Populate a Fluent ComboBox with grouped Quick Menu actions and custom actions."""
    from screen_translate.ui.widgets.icons import load_qta_icon

    combo.clear()
    groups: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
        ("Built-in Actions", _BUILTIN_SNIP_ACTIONS),
        ("Quick Controls", SNIP_MENU_CONTROLS),
    )
    for group_title, entries in groups:
        combo.addItem(f"— {group_title} —", userData=None)
        if hasattr(combo, "items") and combo.items:
            combo.items[-1].isEnabled = False
        for act_id, label in entries:
            if with_icons:
                combo.addItem(
                    label,
                    icon=load_qta_icon(default_icon_for_action(act_id)),
                    userData=act_id,
                )
            else:
                combo.addItem(label, userData=act_id)

    customs = load_custom_actions(settings)
    if customs:
        combo.addItem("— Custom Actions —", userData=None)
        if hasattr(combo, "items") and combo.items:
            combo.items[-1].isEnabled = False
        for custom in customs:
            if with_icons:
                combo.addItem(
                    custom["name"],
                    icon=load_qta_icon(custom["icon"]),
                    userData=custom["id"],
                )
            else:
                combo.addItem(custom["name"], userData=custom["id"])

    idx = combo.findData(selected_action)
    if idx < 0:
        for i, item in enumerate(getattr(combo, "items", [])):
            if getattr(item, "isEnabled", True) and item.userData is not None:
                idx = i
                break
    combo.setCurrentIndex(max(0, idx))


HOTKEY_ACTION_LABELS: dict[str, str] = {
    action_id: label for action_id, label, _cli in HOTKEY_ACTIONS
}
HOTKEY_ACTION_CLI: dict[str, str] = {
    action_id: cli for action_id, _label, cli in HOTKEY_ACTIONS
}

SNIP_MODE_ACTIONS: tuple[tuple[str, str], ...] = (
    ("lens", "Overlay"),
    ("grab_ocr", "Grab OCR"),
    ("grab_result", "Grab Translated"),
    ("translate", "OCR and Translate"),
    ("ocr_only", "OCR Only"),
    ("translate_only", "Translate Only"),
)
_SNIP_MODE_ACTION_SET: frozenset[str] = frozenset(aid for aid, _label in SNIP_MODE_ACTIONS)


def normalize_snip_quick_menu_mode(value: object) -> str:
    """Return a valid Quick Menu mode id, defaulting to ``'lens'``."""
    mode = str(value or "").strip()
    return mode if mode in _SNIP_MODE_ACTION_SET else "lens"


AFTER_CAPTURE_ACTIONS: tuple[tuple[str, str], ...] = (
    ("lens", "Overlay"),
    ("grab_ocr", "Grab OCR (OCR → Copy)"),
    ("grab_result", "Grab Translated (OCR → Translate → Copy)"),
    ("translate", "OCR and Translate"),
    ("ocr_only", "OCR Only (Show OCR Window)"),
    ("translate_only", "Translate Only (Show Translate Window)"),
    ("copy_image", "Copy Image to Clipboard"),
    ("save_image", "Save Image…"),
)

_BUILTIN_SNIP_ACTIONS: tuple[tuple[str, str], ...] = (
    *AFTER_CAPTURE_ACTIONS,
    ("reselect", "Reselect area"),
    ("cancel", "Cancel"),
)

SNIP_MENU_CONTROLS: tuple[tuple[str, str], ...] = (
    ("mode_picker", "Mode Switch (Overlay / Grab / Windows)"),
    ("run_mode", "Run Selected Mode"),
    ("separator", "Divider Line"),
    ("source_lang_picker", "Language From (Dropdown)"),
    ("swap_languages", "Switch Languages (From ↔ To)"),
    ("target_lang_picker", "Language To (Dropdown)"),
    ("ocr_engine_picker", "OCR Engine (Picker)"),
)

SNIP_MENU_CONTROL_IDS: set[str] = {aid for aid, _label in SNIP_MENU_CONTROLS}

SNIP_MENU_ACTIONS: tuple[tuple[str, str], ...] = (
    *_BUILTIN_SNIP_ACTIONS,
    *SNIP_MENU_CONTROLS,
)

DEFAULT_ACTION_ICONS: dict[str, str] = {
    "snip": "mdi6.crop",
    "snip_translate": "mdi6.translate",
    "snip_lens": "mdi6.google-lens",
    "snip_ocr": "mdi6.text-recognition",
    "quick_translate": "mdi6.tooltip-text-outline",
    "send_selection_to_main": "mdi6.text-box-plus-outline",
    "send_selection_to_dictionary": "mdi6.book-open-page-variant-outline",
    "capture": "mdi6.camera-outline",
    "capture_lens": "mdi6.google-lens",
    "capture_ocr": "mdi6.text-recognition",
    "capture_grab": "mdi6.clipboard-text-outline",
    "capture_toggle": "mdi6.monitor-screenshot",
    "capture_live_toggle": "mdi6.radar",
    "capture_live_capture": "mdi6.camera-outline",
    "capture_live_lens": "mdi6.google-lens",
    "capture_live_mode_toggle": "mdi6.swap-horizontal",
    "capture_preset_switch": "mdi6.bookmark-multiple-outline",
    "capture_preset_cycle": "mdi6.skip-next-circle-outline",
    "capture_screen": "mdi6.monitor-screenshot",
    "capture_monitor": "mdi6.monitor",
    "capture_region": "mdi6.selection-drag",
    "grab_result": "mdi6.clipboard-text-outline",
    "mask_toggle": "mdi6.blur",
    "show_main": "mdi6.window-restore",
    "toggle_main": "mdi6.application-outline",
    "translate": "mdi6.translate",
    "lens": "mdi6.google-lens",
    "grab_ocr": "mdi6.clipboard-text-search-outline",
    "ocr_only": "mdi6.text-recognition",
    "translate_only": "mdi6.message-text-outline",
    "mode_picker": "mdi6.google-lens",
    "run_mode": "mdi6.play-outline",
    "separator": "mdi6.minus",
    "copy_image": "mdi6.content-copy",
    "save_image": "mdi6.content-save-outline",
    "reselect": "mdi6.selection-drag",
    "cancel": "mdi6.close",
    "source_lang_picker": "mdi6.translate",
    "swap_languages": "mdi6.swap-horizontal",
    "target_lang_picker": "mdi6.translate",
    "ocr_engine_picker": "mdi6.text-recognition",
}

TRI_STATE_VALUES: tuple[str, ...] = ("default", "yes", "no")
SNIP_BUTTON_COLOR_PRESETS: tuple[tuple[str, str, str, str], ...] = (
    # (id, label, dark_hex, light_hex)
    ("auto", "Auto (Default)", "", ""),
    ("primary", "Theme Accent", "", ""),
    ("surface", "Neutral Surface", "#2f2f35", "#f3f4f6"),
    ("blue", "Blue", "#1f5ea8", "#2563eb"),
    ("teal", "Teal", "#147a73", "#0d9488"),
    ("green", "Green", "#1d7a46", "#16a34a"),
    ("amber", "Amber", "#b45309", "#d97706"),
    ("red", "Red", "#a82835", "#dc2626"),
    ("purple", "Purple", "#6d38a8", "#7c3aed"),
)

SNIP_FG_COLOR_PRESETS: tuple[tuple[str, str, str, str], ...] = (
    ("auto", "Auto (Contrast)", "", ""),
    ("accent", "Theme Accent", "", ""),
    ("light", "Light", "#f6f6f6", "#ffffff"),
    ("dark", "Dark", "#161616", "#1c1c1c"),
    ("blue", "Blue", "#60a5fa", "#1d4ed8"),
    ("teal", "Teal", "#2dd4bf", "#0f766e"),
    ("green", "Green", "#4ade80", "#15803d"),
    ("amber", "Amber", "#fbbf24", "#b45309"),
    ("red", "Red", "#f87171", "#b91c1c"),
    ("purple", "Purple", "#c084fc", "#6d28d9"),
)

_BUTTON_PRESET_MAP = {
    pid: (label, dark, light) for pid, label, dark, light in SNIP_BUTTON_COLOR_PRESETS
}
_FG_PRESET_MAP = {
    pid: (label, dark, light) for pid, label, dark, light in SNIP_FG_COLOR_PRESETS
}
_AFTER_CAPTURE_SET = {action_id for action_id, _label in AFTER_CAPTURE_ACTIONS}
_SNIP_MENU_SET = {action_id for action_id, _label in SNIP_MENU_ACTIONS}
_LEGACY_DIRECT_ACTIONS: dict[str, str] = {
    "snip_translate": "translate",
    "snip_lens": "lens",
    "snip_ocr": "ocr_only",
    "capture_lens": "lens",
    "capture_ocr": "ocr_only",
    "capture_grab": "grab_result",
}

_MODIFIER_MAP: dict[str, str] = {
    "ctrl": "<ctrl>",
    "control": "<ctrl>",
    "alt": "<alt>",
    "option": "<alt>",
    "shift": "<shift>",
    "win": "<cmd>",
    "super": "<cmd>",
    "meta": "<cmd>",
    "cmd": "<cmd>",
    "command": "<cmd>",
}

_SPECIAL_KEYS: set[str] = {
    "alt_l",
    "alt_r",
    "alt_gr",
    "backspace",
    "caps_lock",
    "cmd",
    "cmd_r",
    "ctrl_l",
    "ctrl_r",
    "delete",
    "down",
    "end",
    "enter",
    "esc",
    "home",
    "insert",
    "left",
    "menu",
    "num_lock",
    "page_down",
    "page_up",
    "pause",
    "print_screen",
    "right",
    "scroll_lock",
    "shift_l",
    "shift_r",
    "space",
    "tab",
    "up",
    *(f"f{i}" for i in range(1, 25)),
}

_KEY_ALIASES: dict[str, str] = {
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "ins": "insert",
    "pgup": "page_up",
    "pgdn": "page_down",
    "prtsc": "print_screen",
    "printscreen": "print_screen",
    "plus": "+",
}


def _normalize_tri(value: object) -> str:
    text = str(value or "default").strip().lower()
    return text if text in TRI_STATE_VALUES else "default"


def default_task_settings(action: str = "snip") -> dict[str, Any]:
    """Return baseline task workflow settings for *action*."""
    direct_action = _LEGACY_DIRECT_ACTIONS.get(action, "translate")
    show_quick_menu = action == "snip"
    return {
        "override_after_capture": False,
        "show_quick_menu": show_quick_menu,
        "after_capture_action": direct_action,
        "copy_ocr_text": "default",
        "copy_translated_text": "default",
        "copy_image": "default",
        "save_image": "default",
        "save_history": "default",
        "override_visibility": False,
        "hide_main_on_capture": "default",
        "restore_main_after": "default",
        "hide_query_on_capture": "default",
        "hide_result_on_capture": "default",
        "show_query_after": "default",
        "show_result_after": "default",
        "update_main_window": "default",
        "override_languages": False,
        "source_lang": "",
        "target_lang": "",
        "translation_engine": "",
        "ocr_engine": "",
        "override_sound": False,
        "sound_enabled": "default",
        "sound_file": "",
    }


def normalize_task_settings(
    raw: dict[str, Any] | None, action: str = "snip"
) -> dict[str, Any]:
    """Validate and merge *raw* task settings onto defaults for *action*."""
    base = default_task_settings(action)
    if not isinstance(raw, dict):
        return base
    after_act = str(
        raw.get("after_capture_action", base["after_capture_action"])
    ).strip()
    if after_act not in _AFTER_CAPTURE_SET:
        after_act = str(base["after_capture_action"])
    return {
        "override_after_capture": bool(
            raw.get("override_after_capture", base["override_after_capture"])
        ),
        "show_quick_menu": bool(raw.get("show_quick_menu", base["show_quick_menu"])),
        "after_capture_action": after_act,
        "copy_ocr_text": _normalize_tri(
            raw.get("copy_ocr_text", base["copy_ocr_text"])
        ),
        "copy_translated_text": _normalize_tri(
            raw.get("copy_translated_text", base["copy_translated_text"])
        ),
        "copy_image": _normalize_tri(raw.get("copy_image", base["copy_image"])),
        "save_image": _normalize_tri(raw.get("save_image", base["save_image"])),
        "save_history": _normalize_tri(raw.get("save_history", base["save_history"])),
        "override_visibility": bool(
            raw.get("override_visibility", base["override_visibility"])
        ),
        "hide_main_on_capture": _normalize_tri(
            raw.get("hide_main_on_capture", base["hide_main_on_capture"])
        ),
        "restore_main_after": _normalize_tri(
            raw.get("restore_main_after", base["restore_main_after"])
        ),
        "hide_query_on_capture": _normalize_tri(
            raw.get("hide_query_on_capture", base["hide_query_on_capture"])
        ),
        "hide_result_on_capture": _normalize_tri(
            raw.get("hide_result_on_capture", base["hide_result_on_capture"])
        ),
        "show_query_after": _normalize_tri(
            raw.get("show_query_after", base["show_query_after"])
        ),
        "show_result_after": _normalize_tri(
            raw.get("show_result_after", base["show_result_after"])
        ),
        "update_main_window": _normalize_tri(
            raw.get("update_main_window", base["update_main_window"])
        ),
        "override_languages": bool(
            raw.get("override_languages", base["override_languages"])
        ),
        "source_lang": str(raw.get("source_lang", "") or "").strip(),
        "target_lang": str(raw.get("target_lang", "") or "").strip(),
        "translation_engine": str(raw.get("translation_engine", "") or "").strip(),
        "ocr_engine": str(raw.get("ocr_engine", "") or "").strip(),
        "override_sound": bool(raw.get("override_sound", base["override_sound"])),
        "sound_enabled": _normalize_tri(raw.get("sound_enabled", base["sound_enabled"])),
        "sound_file": str(raw.get("sound_file", "") or "").strip(),
    }


def _compact_task_settings(raw: dict[str, Any], action: str) -> dict[str, Any]:
    """Return only fields needed when persisting non-default workflow settings."""
    normalized = normalize_task_settings(raw, action)
    defaults = default_task_settings(action)
    if normalized == defaults:
        return {}
    return normalized


def compact_task_settings(raw: dict[str, Any], action: str) -> dict[str, Any]:
    """Return compact workflow overrides containing only non-default values."""
    return _compact_task_settings(raw, action)


def normalize_item_color_choice(raw: object, *, is_background: bool) -> str:
    """Normalize a button/icon/text color preset or #RRGGBB hex string."""
    presets = _BUTTON_PRESET_MAP if is_background else _FG_PRESET_MAP
    return normalize_color_choice(raw, allowed_presets=presets)


def default_icon_for_action(action: str) -> str:
    """Return the default icon name for a task or snip menu action."""
    if action.startswith(CAPTURE_PRESET_ACTION):
        return "mdi6.bookmark-outline"
    return DEFAULT_ACTION_ICONS.get(action, "mdi6.application-outline")


def binding_display_title(entry: dict[str, Any]) -> str:
    """Return the custom description if set, otherwise the action's display label."""
    desc = str(entry.get("description", "") or "").strip()
    if desc:
        return desc
    action = str(entry.get("action", "snip")).strip()
    return HOTKEY_ACTION_LABELS.get(action, action)


def binding_icon(entry: dict[str, Any]) -> str:
    """Return the custom icon if set, otherwise the action's default icon."""
    custom = str(entry.get("icon", "") or "").strip()
    if custom:
        return custom
    return default_icon_for_action(str(entry.get("action", "snip")).strip())


def binding_task_settings(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the full normalized task settings for *entry*."""
    action = str(entry.get("action", "snip")).strip()
    raw_ts = entry.get("task_settings")
    return normalize_task_settings(raw_ts if isinstance(raw_ts, dict) else None, action)


def has_custom_task_settings(entry: dict[str, Any]) -> bool:
    """Return True when *entry* defines any custom workflow, visibility, sound, or language overrides."""
    ts = binding_task_settings(entry)
    return bool(
        ts.get("override_after_capture")
        or ts.get("override_visibility")
        or ts.get("override_languages")
        or ts.get("override_sound")
        or str(entry.get("description", "") or "").strip()
        or str(entry.get("icon", "") or "").strip()
    )


def normalize_ipc_name(raw: object) -> str:
    """Normalize a user-provided custom IPC command identifier."""
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    text = re.sub(r"[\s/]+", "-", text)
    text = re.sub(r"[^a-z0-9_-]", "", text)
    return text.strip("-_")


def binding_action_summary(entry: dict[str, Any], settings: Any = None) -> str:
    """Return a concise human-readable action/workflow summary for the hotkeys table."""
    action = str(entry.get("action", "snip")).strip()
    base_label = action_label(action, settings)
    ts = entry.get("task_settings")
    if isinstance(ts, dict) and ts.get("override_after_capture"):
        if ts.get("show_quick_menu"):
            return f"{base_label} (Quick Menu)"
        after = str(ts.get("after_capture_action", "translate"))
        after_label = dict(AFTER_CAPTURE_ACTIONS).get(after, after)
        return f"{base_label} → {after_label}"
    return base_label


def find_binding_by_ipc_name(
    settings: SettingsManager, name: str
) -> dict[str, Any] | None:
    """Find the first enabled/configured binding whose ``ipc_name`` matches *name*."""
    target = normalize_ipc_name(name)
    if not target:
        return None
    for entry in load_hotkey_bindings(settings):
        if normalize_ipc_name(entry.get("ipc_name", "")) == target:
            return entry
    return None


def default_hotkey_bindings() -> list[dict[str, Any]]:
    """Return a fresh copy of the factory default hotkey bindings."""
    return copy.deepcopy(list(DEFAULTS["hotkey_bindings"]))


def normalize_binding(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalize a single hotkey binding dictionary."""
    action = str(entry.get("action", "")).strip()
    if action not in HOTKEY_ACTION_LABELS and not is_custom_action_id(action) and not action.startswith(CAPTURE_PRESET_ACTION):
        return None
    shortcut = str(entry.get("shortcut", "")).strip().lower()
    try:
        delay_ms = max(0, min(10000, int(entry.get("delay_ms", 0))))
    except (TypeError, ValueError):
        delay_ms = 0
    enabled = bool(entry.get("enabled", True))
    result: dict[str, Any] = {
        "action": action,
        "shortcut": shortcut,
        "delay_ms": delay_ms,
        "enabled": enabled,
    }
    description = str(entry.get("description", "") or "").strip()
    if description:
        result["description"] = description
    ipc_name = normalize_ipc_name(entry.get("ipc_name", ""))
    if ipc_name:
        result["ipc_name"] = ipc_name
    icon = str(entry.get("icon", "") or "").strip()
    if icon and icon != default_icon_for_action(action):
        result["icon"] = icon
    raw_ts = entry.get("task_settings")
    if isinstance(raw_ts, dict):
        compact_ts = _compact_task_settings(raw_ts, action)
        if compact_ts:
            result["task_settings"] = compact_ts
    return result


def default_snip_menu_items() -> list[dict[str, Any]]:
    """Return a fresh copy of the factory default snip quick-menu items."""
    return copy.deepcopy(list(DEFAULTS["snip_menu_items"]))


def normalize_color_choice(
    raw: object, *, allowed_presets: dict[str, tuple[str, str, str]]
) -> str:
    """Normalize a preset name or #RRGGBB hex color, defaulting to ``'auto'``."""
    text = str(raw or "").strip().lower()
    if not text or text == "auto":
        return "auto"
    if text in allowed_presets:
        return text
    if re.fullmatch(r"#[0-9a-f]{6}", text):
        return text
    return "auto"


def color_choice_label(choice: str, *, is_background: bool) -> str:
    """Return a friendly label for a color preset or hex code."""
    presets = _BUTTON_PRESET_MAP if is_background else _FG_PRESET_MAP
    norm = normalize_color_choice(choice, allowed_presets=presets)
    if norm in presets:
        return presets[norm][0]
    return norm.upper()


def _hex_luminance(hex_color: str) -> float:
    cleaned = hex_color.lstrip("#")
    if len(cleaned) != 6:
        return 128.0
    r = int(cleaned[0:2], 16)
    g = int(cleaned[2:4], 16)
    b = int(cleaned[4:6], 16)
    return 0.299 * r + 0.587 * g + 0.114 * b


def resolve_snip_item_colors(
    entry: dict[str, Any],
    *,
    is_dark: bool,
    is_primary: bool,
    accent_hex: str,
) -> tuple[str | None, str, str | None]:
    """Resolve adaptive ``(button_bg_hex_or_none, icon_hex, text_hex_or_none)`` for a snip button."""
    btn_choice = normalize_color_choice(
        entry.get("button_color", "auto"), allowed_presets=_BUTTON_PRESET_MAP
    )
    icon_choice = normalize_color_choice(
        entry.get("icon_color", "auto"), allowed_presets=_FG_PRESET_MAP
    )
    text_choice = normalize_color_choice(
        entry.get("text_color", "auto"), allowed_presets=_FG_PRESET_MAP
    )

    bg_hex: str | None
    if btn_choice == "auto":
        bg_hex = None
        effective_bg = (
            accent_hex if is_primary else ("#2a2a2e" if is_dark else "#f4f4f6")
        )
    elif btn_choice == "primary":
        bg_hex = accent_hex
        effective_bg = accent_hex
    elif btn_choice in _BUTTON_PRESET_MAP:
        _lbl, dark_hex, light_hex = _BUTTON_PRESET_MAP[btn_choice]
        bg_hex = dark_hex if is_dark else light_hex
        effective_bg = bg_hex
    else:
        bg_hex = btn_choice
        effective_bg = btn_choice

    auto_fg = "#111111" if _hex_luminance(effective_bg) > 140.0 else "#f6f6f6"

    def _resolve_fg(choice: str) -> str:
        if choice == "auto":
            return auto_fg
        if choice == "accent":
            return accent_hex
        if choice in _FG_PRESET_MAP:
            _lbl, dark_hex, light_hex = _FG_PRESET_MAP[choice]
            return dark_hex if is_dark else light_hex
        return choice

    icon_hex = _resolve_fg(icon_choice)
    if text_choice == "auto":
        text_hex: str | None = None if bg_hex is None else auto_fg
    else:
        text_hex = _resolve_fg(text_choice)
    return bg_hex, icon_hex, text_hex


SNIP_MENU_MAX_ROWS = 7


def normalize_snip_menu_row(raw: object) -> int:
    """Normalize a Quick Menu row number into ``1..SNIP_MENU_MAX_ROWS``."""
    try:
        val = int(str(raw if raw is not None else 1).strip())
    except (TypeError, ValueError):
        return 1
    return max(1, min(SNIP_MENU_MAX_ROWS, val))


def normalize_snip_menu_item(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalize one snip quick-menu item."""
    action = str(entry.get("action", "")).strip()
    if action not in _SNIP_MENU_SET and not is_custom_action_id(action):
        return None
    item_id = str(entry.get("id", "") or "").strip() or action
    label = str(entry.get("label", "") or "").strip()
    if not label:
        label = action_label(action)
    icon = str(entry.get("icon", "") or "").strip() or default_icon_for_action(action)
    row_val = normalize_snip_menu_row(entry.get("row", 1))
    item: dict[str, Any] = {
        "id": item_id,
        "label": label,
        "action": action,
        "icon": icon,
        "row": row_val,
        "show_text": bool(entry.get("show_text", True)),
        "enabled": bool(entry.get("enabled", True)),
    }
    btn_color = normalize_color_choice(
        entry.get("button_color", "auto"), allowed_presets=_BUTTON_PRESET_MAP
    )
    if btn_color != "auto":
        item["button_color"] = btn_color
    icon_color = normalize_color_choice(
        entry.get("icon_color", "auto"), allowed_presets=_FG_PRESET_MAP
    )
    if icon_color != "auto":
        item["icon_color"] = icon_color
    text_color = normalize_color_choice(
        entry.get("text_color", "auto"), allowed_presets=_FG_PRESET_MAP
    )
    if text_color != "auto":
        item["text_color"] = text_color
    raw_ts = entry.get("task_settings")
    if isinstance(raw_ts, dict) and (action in _AFTER_CAPTURE_SET or is_custom_action_id(action)):
        compact_ts = _compact_task_settings(raw_ts, "snip")
        if compact_ts:
            item["task_settings"] = compact_ts
    return item


_LEGACY_STOCK_ROW1: tuple[tuple[str, str, str], ...] = (
    ("translate", "translate", "OCR and Translate"),
    ("lens", "lens", "Overlay (Lens)"),
    ("grab_result", "grab_result", "Grab Result"),
    ("ocr_only", "ocr_only", "OCR Only"),
)


def _migrate_legacy_stock_row1(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Upgrade untouched stock Row 1 quick-menu items to Mode Switch + Run + Image actions."""
    row1 = [it for it in items if it.get("row", 1) == 1]
    if tuple((str(it.get("id", "")), str(it.get("action", "")), str(it.get("label", ""))) for it in row1) != _LEGACY_STOCK_ROW1:
        return items
    if any(
        it.get("button_color") or it.get("icon_color") or it.get("text_color")
        for it in row1
    ):
        return items
    new_row1 = [it for it in default_snip_menu_items() if normalize_snip_menu_row(it.get("row", 1)) == 1]
    other_rows = [
        it
        for it in items
        if it.get("row", 1) != 1
        and not (
            str(it.get("id", "")) == str(it.get("action", ""))
            and str(it.get("action", "")) in {"copy_image", "save_image"}
            and not it.get("button_color")
            and not it.get("icon_color")
            and not it.get("text_color")
            and not it.get("task_settings")
        )
    ]
    return [*new_row1, *other_rows]


def load_snip_menu_items(settings: SettingsManager) -> list[dict[str, Any]]:
    """Load customized snip quick-menu items, falling back to factory defaults."""
    raw = settings.get("snip_menu_items", default_snip_menu_items())
    if not isinstance(raw, list):
        return default_snip_menu_items()
    items = [
        item
        for entry in raw
        if isinstance(entry, dict)
        and (item := normalize_snip_menu_item(entry)) is not None
    ]
    return _migrate_legacy_stock_row1(items) or default_snip_menu_items()


def save_snip_menu_items(
    settings: SettingsManager, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Persist normalized snip quick-menu items."""
    cleaned = [
        item for entry in items if (item := normalize_snip_menu_item(entry)) is not None
    ]
    if not cleaned:
        cleaned = default_snip_menu_items()
    settings.set("snip_menu_items", cleaned)
    return cleaned


def load_hotkey_bindings(settings: SettingsManager) -> list[dict[str, Any]]:
    """Load customizable bindings, migrating legacy hk_snip_cap/hk_cap_window on first run."""
    all_keys: set[str] = set()
    if hasattr(settings, "all_keys"):
        try:
            raw_keys = settings.all_keys()
            if isinstance(raw_keys, (list, tuple, set)):
                all_keys = {str(k) for k in raw_keys}
        except Exception:
            all_keys = set()
    if "hotkey_bindings" not in all_keys and (
        "hk_snip_cap" in all_keys or "hk_cap_window" in all_keys
    ):
        migrated: list[dict[str, Any]] = []
        snip_hk = str(settings.get("hk_snip_cap", "shift+alt+t")).strip()
        snip_delay = int(settings.get("hk_snip_cap_delay", 0))
        if snip_hk:
            migrated.append(
                {
                    "action": "snip",
                    "shortcut": snip_hk,
                    "delay_ms": snip_delay,
                    "enabled": True,
                }
            )
        cap_hk = str(settings.get("hk_cap_window", "")).strip()
        cap_delay = int(settings.get("hk_cap_window_delay", 1000))
        if cap_hk:
            migrated.append(
                {
                    "action": "capture",
                    "shortcut": cap_hk,
                    "delay_ms": cap_delay,
                    "enabled": True,
                }
            )
        if not migrated:
            migrated = default_hotkey_bindings()
        settings.set("hotkey_bindings", migrated)
        return migrated

    raw = settings.get("hotkey_bindings", default_hotkey_bindings())
    if not isinstance(raw, list):
        return default_hotkey_bindings()
    bindings = [
        item
        for entry in raw
        if isinstance(entry, dict) and (item := normalize_binding(entry)) is not None
    ]
    return bindings


def save_hotkey_bindings(
    settings: SettingsManager, bindings: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Persist normalized bindings and mirror legacy keys for backwards compatibility."""
    cleaned = [
        item for entry in bindings if (item := normalize_binding(entry)) is not None
    ]
    settings.set("hotkey_bindings", cleaned)
    first_snip = next(
        (
            b
            for b in cleaned
            if b["action"] in {"snip", "snip_translate", "snip_lens"} and b["enabled"]
        ),
        None,
    )
    first_cap = next(
        (
            b
            for b in cleaned
            if b["action"] in {"capture", "capture_lens"} and b["enabled"]
        ),
        None,
    )
    settings.set("hk_snip_cap", first_snip["shortcut"] if first_snip else "")
    settings.set("hk_snip_cap_delay", first_snip["delay_ms"] if first_snip else 0)
    settings.set("hk_cap_window", first_cap["shortcut"] if first_cap else "")
    settings.set("hk_cap_window_delay", first_cap["delay_ms"] if first_cap else 1000)
    return cleaned


def format_pynput_hotkey(shortcut: str) -> str:
    """Convert a human shortcut like ``ctrl+alt+t`` into pynput GlobalHotKeys syntax."""
    raw = shortcut.strip()
    if not raw:
        return ""
    tokens = [part.strip().lower() for part in raw.split("+") if part.strip()]
    if not tokens:
        return ""
    formatted: list[str] = []
    for token in tokens:
        if token.startswith("<") and token.endswith(">"):
            formatted.append(token)
            continue
        if token in _MODIFIER_MAP:
            formatted.append(_MODIFIER_MAP[token])
            continue
        mapped = _KEY_ALIASES.get(token, token)
        if mapped in _SPECIAL_KEYS:
            formatted.append(f"<{mapped}>")
        elif len(mapped) == 1:
            formatted.append(mapped)
        else:
            raise ValueError(f"Unsupported key token in shortcut '{shortcut}': {token}")
    return "+".join(formatted)


def _macos_accessibility_trusted() -> bool:
    """Check whether macOS Accessibility permission is granted for global hotkeys."""
    if sys.platform != "darwin":
        return True
    try:
        import ctypes

        app_services = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        fn = app_services.AXIsProcessTrusted
        fn.restype = ctypes.c_bool
        return bool(fn())
    except Exception:
        return False


def platform_hotkey_status() -> dict[str, Any]:
    """Return platform hotkey availability, concise status, and OS-specific guidance."""
    if sys.platform == "win32":
        return {
            "platform": "Windows",
            "supported": True,
            "available": True,
            "summary": (
                "System-wide shortcuts work in the background — even when Screen Translate is minimized or behind other apps."
            ),
            "guidance": (
                "Enable any shortcut below to trigger captures, Lens overlay, or custom tasks from anywhere. "
                "You can also trigger tasks from scripts or launchers with `screen-translate --action <name>`."
            ),
        }
    if sys.platform == "darwin":
        trusted = _macos_accessibility_trusted()
        return {
            "platform": "macOS",
            "supported": True,
            "available": trusted,
            "summary": (
                "Accessibility permission is granted — shortcuts work system-wide while Screen Translate is running."
                if trusted
                else "Accessibility permission is missing — system-wide shortcuts will not fire until you grant it."
            ),
            "guidance": (
                "Make sure Screen Recording is also enabled in System Settings → Privacy & Security so captures are not blank. "
                "CLI trigger: `screen-translate --action snip`."
                if trusted
                else "Open System Settings → Privacy & Security → Accessibility and enable Screen Translate "
                "(also enable Screen Recording for capture), then restart the app. "
                "Alternative: bind macOS Shortcuts to `screen-translate --action snip`."
            ),
        }
    if sys.platform.startswith("linux"):
        session = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
        if session == "wayland":
            return {
                "platform": "Linux (Wayland)",
                "supported": False,
                "available": False,
                "summary": "Wayland does not allow apps to listen for system-wide shortcuts directly.",
                "guidance": (
                    "Instead, add a custom keyboard shortcut in your desktop settings (GNOME, KDE, Hyprland, Sway) "
                    "that runs `screen-translate --action snip` or `screen-translate --action <ipc-name>`."
                ),
            }
        has_display = bool(os.environ.get("DISPLAY"))
        return {
            "platform": "Linux (X11)",
            "supported": True,
            "available": has_display,
            "summary": (
                "System-wide shortcuts work in the background on X11 (no root/sudo needed)."
                if has_display
                else "No X11 display detected (DISPLAY is unset) — system-wide shortcuts cannot be registered."
            ),
            "guidance": (
                "Enable any shortcut below to trigger tasks from any window, or call them from scripts with "
                "`screen-translate --action <name>`."
                if has_display
                else "Launch Screen Translate inside an X11 session or trigger tasks via `screen-translate --action <name>`."
            ),
        }
    return {
        "platform": sys.platform,
        "supported": False,
        "available": False,
        "summary": f"System-wide shortcuts are not supported on {sys.platform}.",
        "guidance": "Use the app buttons or trigger tasks via `screen-translate --action <name>`.",
    }


def dispatch_hotkey_action(
    controller: AppController,
    action: str,
    binding: dict[str, Any] | None = None,
) -> None:
    """Execute one hotkey/IPC task or action safely on the Qt main thread."""
    if binding is not None and hasattr(controller, "execute_task_binding"):
        controller.execute_task_binding(binding)
        return
    if action == "snip":
        if controller.main_window is not None:
            controller.main_window._trigger_snip()
        else:
            controller.start_snip_capture(mode="menu")
    elif action == "snip_translate":
        controller.start_snip_capture(mode="translate")
    elif action == "snip_lens":
        if controller.main_window is not None:
            controller.main_window._trigger_snip_lens()
        else:
            controller.start_snip_capture(mode="lens")
    elif action == "snip_ocr":
        controller.start_snip_capture(mode="ocr_only")
    elif action == "capture":
        controller.start_capture_window_ocr(lens=False)
    elif action == "capture_lens":
        controller.start_capture_window_ocr(lens=True)
    elif action == "capture_ocr":
        controller.start_capture_window_ocr(lens=False, after_action="ocr_only")
    elif action == "capture_grab":
        controller.start_capture_window_ocr(lens=False, after_action="grab_result")
    elif action in {
        "quick_translate",
        "send_selection_to_main",
        "send_selection_to_dictionary",
        "capture_toggle",
        "capture_live_toggle",
        "capture_live_capture",
        "capture_live_lens",
        "capture_live_mode_toggle",
        "capture_screen",
        "capture_monitor",
        "capture_region",
        "grab_result",
        "mask_toggle",
        "toggle_main",
    }:
        if hasattr(controller, "execute_task_binding"):
            controller.execute_task_binding(
                {"action": action, "shortcut": "", "delay_ms": 0, "enabled": True}
            )
    elif action == "show_main":
        if controller.main_window is not None:
            controller.main_window.show_and_raise()


class HotkeyManager(QObject):
    """Thread-safe global hotkey listener backed by pynput."""

    triggered = pyqtSignal(str, int)
    triggered_binding = pyqtSignal(object, int)
    status_changed = pyqtSignal()

    def __init__(
        self,
        controller: AppController,
        settings: SettingsManager,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.settings = settings
        self._listener: Any = None
        self.last_error = ""
        self.active_count = 0
        self.triggered_binding.connect(self._on_triggered_binding)

    def start(self) -> None:
        """Start or restart global hotkey registration from current settings."""
        self.stop()
        self.last_error = ""
        self.active_count = 0

        status = platform_hotkey_status()
        if not status["supported"]:
            self.last_error = str(status["summary"])
            logger.info("Global hotkeys skipped: %s", self.last_error)
            self.status_changed.emit()
            return

        bindings = load_hotkey_bindings(self.settings)
        mapping: dict[str, Any] = {}
        for entry in bindings:
            if not entry.get("enabled", True):
                continue
            shortcut = str(entry.get("shortcut", "")).strip()
            if not shortcut:
                continue
            action = str(entry["action"])
            delay_ms = int(entry.get("delay_ms", 0))
            try:
                combo = format_pynput_hotkey(shortcut)
            except ValueError as exc:
                logger.warning("Skipping invalid hotkey %r: %s", shortcut, exc)
                self.last_error = str(exc)
                continue
            if combo:
                snapshot = copy.deepcopy(entry)

                def _fire(
                    act: str = action, d: int = delay_ms, b: dict[str, Any] = snapshot
                ) -> None:
                    self.triggered.emit(act, d)
                    self.triggered_binding.emit(b, d)

                mapping[combo] = _fire

        if not mapping:
            self.status_changed.emit()
            return

        try:
            from pynput import keyboard as pynput_keyboard

            listener = pynput_keyboard.GlobalHotKeys(mapping)
            listener.start()
            self._listener = listener
            self.active_count = len(mapping)
            logger.info("Registered %d global hotkey(s) via pynput", self.active_count)
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("Could not register global hotkeys via pynput: %s", exc)
        self.status_changed.emit()

    def reload(self) -> None:
        """Re-register hotkeys after edits in Settings or Onboarding."""
        self.start()

    def stop(self) -> None:
        """Stop the active pynput hotkey listener."""
        listener = self._listener
        self._listener = None
        self.active_count = 0
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass

    @pyqtSlot(str, int)
    def _on_triggered(self, action: str, delay_ms: int) -> None:
        if delay_ms > 0:
            QTimer.singleShot(
                delay_ms, lambda: dispatch_hotkey_action(self.controller, action)
            )
        else:
            dispatch_hotkey_action(self.controller, action)

    @pyqtSlot(object, int)
    def _on_triggered_binding(self, binding: object, delay_ms: int) -> None:
        if not isinstance(binding, dict):
            return
        action = str(binding.get("action", "snip"))
        if delay_ms > 0:
            QTimer.singleShot(
                delay_ms,
                lambda act=action, b=dict(binding): dispatch_hotkey_action(
                    self.controller, act, binding=b
                ),
            )
        else:
            dispatch_hotkey_action(self.controller, action, binding=dict(binding))
