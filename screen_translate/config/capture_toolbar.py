"""Configuration schema and persistence for customizable Capture Window toolbar items."""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

from screen_translate.config.capture_presets import CAPTURE_PRESET_ACTION, load_capture_presets

if TYPE_CHECKING:
    from screen_translate.config.settings import SettingsManager

CAPTURE_TOOLBAR_MAX_ROWS = 7

# (action, default_label, default_icon, default_row, default_show_text, supports_icon, supports_label)
ToolbarSpec = tuple[str, str, str, int, bool, bool, bool]

CAPTURE_TOOLBAR_BUILTIN_SPECS: tuple[ToolbarSpec, ...] = (
    ("drag", "Drag Handle", "mdi6.drag", 1, False, True, True),
    ("mode_switch", "Mode Switch (Lens / Capture)", "mdi6.google-lens", 1, True, False, False),
    ("capture_trigger", "Translate", "mdi6.play-outline", 1, True, True, True),
    ("set_region", "Region", "mdi6.selection-drag", 1, True, True, True),
    ("lens_toggle", "Switch Original / Translation", "mdi6.toggle-switch-outline", 1, False, True, True),
    ("lens_clear", "Clear Lens Overlay", "mdi6.eraser", 1, False, True, True),
    ("spacer", "Flexible Spacer", "mdi6.arrow-expand-horizontal", 1, False, False, False),
    ("live", "Live Monitoring", "mdi6.radar", 1, False, True, True),
    ("dict_mode", "Dictionary Hover", "mdi6.book-open-variant", 1, False, True, True),
    ("open_main", "Open Main Window", "mdi6.open-in-new", 1, False, True, True),
    ("copy", "Copy Result", "mdi6.content-copy", 1, False, True, True),
    ("separator", "Divider Line", "mdi6.minus", 1, False, False, False),
    ("close", "Hide Capture Window", "mdi6.close", 1, False, True, True),
    ("lang_source", "Source Language", "mdi6.translate", 2, False, False, True),
    ("lang_swap", "Swap Languages", "mdi6.swap-horizontal", 2, False, True, True),
    ("lang_target", "Target Language", "mdi6.translate", 2, False, False, True),
    ("ocr_picker", "OCR Engine Picker", "mdi6.text-recognition", 2, False, True, True),
    ("engine_picker", "Translation Engine Picker", "mdi6.translate", 2, False, True, True),
    ("ocr_only", "OCR Only Toggle", "mdi6.translate-off", 2, False, True, True),
    ("presets", "Capture Presets", "mdi6.bookmark-multiple-outline", 2, False, True, True),
    ("click_through", "Click-Through", "mdi6.cursor-default-click-outline", 2, False, True, True),
    ("lock", "Lock Position & Size", "mdi6.lock-open-variant-outline", 2, False, True, True),
)

CAPTURE_TOOLBAR_EXTRA_SPECS: tuple[ToolbarSpec, ...] = (
    ("capture_translate", "Capture & Translate", "mdi6.camera-outline", 1, True, True, True),
    ("capture_lens", "Lens Overlay", "mdi6.google-lens", 1, True, True, True),
    ("capture_ocr_only", "OCR Only (Copy Text)", "mdi6.text-recognition", 1, True, True, True),
    ("snip", "Snip Screen Region", "mdi6.crop", 1, True, True, True),
    ("switch_preset", "Switch Preset…", "mdi6.bookmark-multiple-outline", 1, True, True, True),
    ("cycle_preset", "Cycle Next Preset", "mdi6.skip-next-circle-outline", 1, True, True, True),
    ("open_settings", "Capture Settings", "mdi6.cog-outline", 1, True, True, True),
)

_SPEC_BY_ACTION: dict[str, ToolbarSpec] = {
    spec[0]: spec for spec in (*CAPTURE_TOOLBAR_BUILTIN_SPECS, *CAPTURE_TOOLBAR_EXTRA_SPECS)
}
CAPTURE_TOOLBAR_BUILTIN_ACTIONS: frozenset[str] = frozenset(spec[0] for spec in CAPTURE_TOOLBAR_BUILTIN_SPECS)
CAPTURE_TOOLBAR_LAYOUT_ACTIONS: frozenset[str] = frozenset({"spacer", "separator"})
CAPTURE_TOOLBAR_EXTRA_ACTIONS: frozenset[str] = frozenset(spec[0] for spec in CAPTURE_TOOLBAR_EXTRA_SPECS)
CAPTURE_TOOLBAR_WORKFLOW_ACTIONS: frozenset[str] = frozenset(
    {"capture_trigger", "capture_translate", "capture_lens", "capture_ocr_only", "snip"}
)


def is_toolbar_custom_or_preset_action(action: str) -> bool:
    """Return True when *action* targets a saved Capture Preset or Custom Task."""
    return action.startswith(CAPTURE_PRESET_ACTION) or action.startswith("custom:")


def is_known_toolbar_action(action: str) -> bool:
    """Return True when *action* is a built-in control, extra action, preset, or custom task."""
    return action in _SPEC_BY_ACTION or is_toolbar_custom_or_preset_action(action)


def normalize_capture_toolbar_row(value: object) -> int:
    """Clamp toolbar row number to ``1..CAPTURE_TOOLBAR_MAX_ROWS``."""
    if isinstance(value, bool):
        return 1
    try:
        row_int = int(value) if isinstance(value, (int, float, str)) else 1
    except ValueError:
        return 1
    return max(1, min(CAPTURE_TOOLBAR_MAX_ROWS, row_int))


def default_icon_for_toolbar_action(action: str) -> str:
    """Return the default qtawesome mdi6 icon name for *action*."""
    spec = _SPEC_BY_ACTION.get(action)
    if spec is not None:
        return spec[2]
    if action.startswith(CAPTURE_PRESET_ACTION):
        return "mdi6.bookmark-outline"
    if action.startswith("custom:"):
        return "mdi6.star-outline"
    return "mdi6.play-outline"


def default_label_for_toolbar_action(action: str, settings: SettingsManager | None = None) -> str:
    """Return a user-facing default label or tooltip for *action*."""
    spec = _SPEC_BY_ACTION.get(action)
    if spec is not None:
        return spec[1]
    if action.startswith(CAPTURE_PRESET_ACTION):
        ident = action.removeprefix(CAPTURE_PRESET_ACTION)
        if settings is not None:
            for preset in load_capture_presets(settings):
                if preset.id == ident:
                    return preset.name
        return "Capture Preset"
    if action.startswith("custom:"):
        if settings is not None:
            from screen_translate.ui.hotkeys import find_custom_action

            custom = find_custom_action(settings, action)
            if custom is not None:
                return str(custom.get("name") or action)
        return action.removeprefix("custom:").replace("-", " ").title()
    return action


def default_show_text_for_toolbar_action(action: str) -> bool:
    """Return the factory default ``show_text`` flag for *action*."""
    spec = _SPEC_BY_ACTION.get(action)
    if spec is not None:
        return spec[4]
    return is_toolbar_custom_or_preset_action(action)


def action_supports_text(action: str) -> bool:
    """Return True when the toolbar item can toggle an inline text label."""
    return action not in CAPTURE_TOOLBAR_LAYOUT_ACTIONS


def action_supports_icon(action: str) -> bool:
    """Return True when the toolbar item uses an editable icon."""
    spec = _SPEC_BY_ACTION.get(action)
    if spec is not None:
        return spec[5]
    return is_toolbar_custom_or_preset_action(action)


def action_supports_label(action: str) -> bool:
    """Return True when editing the label affects button text or tooltip."""
    spec = _SPEC_BY_ACTION.get(action)
    if spec is not None:
        return spec[6]
    return is_toolbar_custom_or_preset_action(action)


def action_supports_expand(action: str) -> bool:
    """Return True when the toolbar item can expand horizontally to fill spare width."""
    return action not in CAPTURE_TOOLBAR_LAYOUT_ACTIONS


def action_supports_colors(action: str) -> bool:
    """Return True when the toolbar item supports custom button/icon/text colors."""
    return action not in CAPTURE_TOOLBAR_LAYOUT_ACTIONS


def action_supports_workflow(action: str) -> bool:
    """Return True when the toolbar item can attach capture/language/visibility/sound overrides."""
    return action in CAPTURE_TOOLBAR_WORKFLOW_ACTIONS or action.startswith("custom:")


def default_capture_toolbar_items() -> list[dict[str, Any]]:
    """Build the default two-row Capture Window toolbar configuration."""
    items: list[dict[str, Any]] = []
    # Match the default row 2 order cleanly with a divider between languages and pickers.
    row1 = [spec for spec in CAPTURE_TOOLBAR_BUILTIN_SPECS if spec[3] == 1]
    row2 = [spec for spec in CAPTURE_TOOLBAR_BUILTIN_SPECS if spec[3] == 2]
    for idx, spec in enumerate(row1):
        action, label, icon, row, default_show_text, _si, _sl = spec
        items.append(
            {
                "id": f"cap_{idx}_{action}",
                "action": action,
                "enabled": True,
                "icon": icon,
                "label": label,
                "row": row,
                "show_text": default_show_text,
                "expand": False,
            }
        )
    # Row 2: Source, Swap, Target | OCR Picker, Engine Picker, OCR Only | Presets, Click-Through, Lock
    for idx, spec in enumerate(row2):
        action, label, icon, row, default_show_text, _si, _sl = spec
        if action == "ocr_picker":
            items.append(
                {
                    "id": "cap_r2_sep",
                    "action": "separator",
                    "enabled": True,
                    "icon": "mdi6.minus",
                    "label": "Divider Line",
                    "row": 2,
                    "show_text": False,
                    "expand": False,
                }
            )
        elif action == "presets":
            items.append(
                {
                    "id": "cap_r2_spacer",
                    "action": "spacer",
                    "enabled": True,
                    "icon": "mdi6.arrow-expand-horizontal",
                    "label": "Flexible Spacer",
                    "row": 2,
                    "show_text": False,
                    "expand": False,
                }
            )
            items.append(
                {
                    "id": "cap_r2_sep_right",
                    "action": "separator",
                    "enabled": True,
                    "icon": "mdi6.minus",
                    "label": "Divider Line",
                    "row": 2,
                    "show_text": False,
                    "expand": False,
                }
            )
        items.append(
            {
                "id": f"cap_r2_{idx}_{action}",
                "action": action,
                "enabled": True,
                "icon": icon,
                "label": label,
                "row": row,
                "show_text": default_show_text,
                "expand": False,
            }
        )
    return items


def normalize_capture_toolbar_item(raw: Any, *, settings: SettingsManager | None = None) -> dict[str, Any] | None:
    """Validate and normalize one serialized Capture Window toolbar item."""
    if not isinstance(raw, dict):
        return None
    action = str(raw.get("action", "")).strip()
    if not action or not is_known_toolbar_action(action):
        return None
    default_icon = default_icon_for_toolbar_action(action)
    icon = str(raw.get("icon", "") or "").strip() or default_icon
    default_label = default_label_for_toolbar_action(action, settings)
    label = str(raw.get("label", "") or "").strip() or default_label
    show_text_default = default_show_text_for_toolbar_action(action)
    show_text = bool(raw.get("show_text", show_text_default)) if action_supports_text(action) else False
    expand = bool(raw.get("expand", False)) if action_supports_expand(action) else False
    result: dict[str, Any] = {
        "id": str(raw.get("id", "") or "").strip() or f"cap_{action}",
        "action": action,
        "enabled": bool(raw.get("enabled", True)),
        "icon": icon,
        "label": label,
        "row": normalize_capture_toolbar_row(raw.get("row", 1)),
        "show_text": show_text,
        "expand": expand,
    }
    if action_supports_colors(action):
        from screen_translate.ui.hotkeys import normalize_item_color_choice

        btn_color = normalize_item_color_choice(raw.get("button_color", "auto"), is_background=True)
        if btn_color != "auto":
            result["button_color"] = btn_color
        icon_color = normalize_item_color_choice(raw.get("icon_color", "auto"), is_background=False)
        if icon_color != "auto":
            result["icon_color"] = icon_color
        text_color = normalize_item_color_choice(raw.get("text_color", "auto"), is_background=False)
        if text_color != "auto":
            result["text_color"] = text_color
    raw_ts = raw.get("task_settings")
    if isinstance(raw_ts, dict) and action_supports_workflow(action):
        from screen_translate.ui.hotkeys import compact_task_settings

        compact_ts = compact_task_settings(raw_ts, action)
        if compact_ts:
            result["task_settings"] = compact_ts
    return result


def _expand_legacy_languages_entry(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Migrate a legacy bundled ``languages`` item into independent Source/Swap/Target items."""
    base_id = str(entry.get("id", "") or "cap_r2_languages").strip()
    row = normalize_capture_toolbar_row(entry.get("row", 2))
    enabled = bool(entry.get("enabled", True))
    expand = bool(entry.get("expand", False))
    shared_colors = {
        k: entry[k]
        for k in ("button_color", "icon_color", "text_color")
        if isinstance(entry.get(k), str) and entry.get(k) != "auto"
    }
    return [
        {
            "id": f"{base_id}_source",
            "action": "lang_source",
            "enabled": enabled,
            "icon": "mdi6.translate",
            "label": "Source Language",
            "row": row,
            "show_text": False,
            "expand": expand,
            **shared_colors,
        },
        {
            "id": f"{base_id}_swap",
            "action": "lang_swap",
            "enabled": enabled,
            "icon": "mdi6.swap-horizontal",
            "label": "Swap Languages",
            "row": row,
            "show_text": False,
            "expand": False,
            **shared_colors,
        },
        {
            "id": f"{base_id}_target",
            "action": "lang_target",
            "enabled": enabled,
            "icon": "mdi6.translate",
            "label": "Target Language",
            "row": row,
            "show_text": False,
            "expand": expand,
            **shared_colors,
        },
    ]


def load_capture_toolbar_items(settings: SettingsManager) -> list[dict[str, Any]]:
    """Load persisted Capture Window toolbar items, falling back to defaults when unset."""
    raw = settings.get("capture_window_toolbar_items", [])
    if not isinstance(raw, list) or not raw:
        return default_capture_toolbar_items()
    cleaned: list[dict[str, Any]] = []
    for entry in raw:
        if isinstance(entry, dict) and str(entry.get("action", "")).strip() == "languages":
            for split_entry in _expand_legacy_languages_entry(entry):
                norm_split = normalize_capture_toolbar_item(split_entry, settings=settings)
                if norm_split is not None:
                    cleaned.append(norm_split)
            continue
        norm = normalize_capture_toolbar_item(entry, settings=settings)
        if norm is not None:
            cleaned.append(norm)
    return cleaned if cleaned else default_capture_toolbar_items()


def save_capture_toolbar_items(settings: SettingsManager, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize and persist Capture Window toolbar items."""
    cleaned: list[dict[str, Any]] = []
    for entry in items:
        norm = normalize_capture_toolbar_item(entry, settings=settings)
        if norm is not None:
            cleaned.append(norm)
    if not cleaned:
        cleaned = default_capture_toolbar_items()
    settings.set("capture_window_toolbar_items", copy.deepcopy(cleaned))
    return cleaned
