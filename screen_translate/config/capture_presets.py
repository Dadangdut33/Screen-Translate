"""Named capture configurations stored alongside existing capture settings."""

import re
from dataclasses import asdict, dataclass
from uuid import uuid4

from screen_translate.config.settings import SettingsManager

CAPTURE_PRESET_ACTION = "capture_preset:"


@dataclass(frozen=True)
class CapturePreset:
    id: str
    name: str
    region: tuple[int, int, int, int]
    mode: str
    ocr: str
    provider: str
    source: str
    target: str
    output: str
    auto_capture: bool = False
    window_match: str = ""

    @classmethod
    def from_dict(cls, row: dict[str, object]) -> CapturePreset:
        raw = row["region"]
        if not isinstance(raw, (tuple, list)) or len(raw) != 4 or not all(type(value) is int for value in raw):
            raise ValueError("Invalid capture region")
        x, y, width, height = raw
        mode, output = str(row["mode"]), str(row["output"])
        if width < 1 or height < 1 or any(abs(value) > 1_000_000 for value in raw):
            raise ValueError("Invalid capture region")
        if mode not in {"Floating Window", "Virtual Overlay"} or output not in {"translate", "lens", "ocr_only"}:
            raise ValueError("Invalid capture mode")
        return cls(
            str(row["id"]),
            str(row["name"]),
            (x, y, width, height),
            mode,
            str(row["ocr"]),
            str(row["provider"]),
            str(row["source"]),
            str(row["target"]),
            output,
            bool(row.get("auto_capture", False)),
            str(row.get("window_match", "") or "").strip(),
        )


def preset_matches_window(preset: CapturePreset, title: str, process_name: str) -> bool:
    """Return True if *preset.window_match* contains a token matching *title* or *process_name*."""
    raw_match = preset.window_match.strip()
    if not raw_match:
        return False
    tokens = [tok.strip().casefold() for tok in re.split(r"[,;\n]+", raw_match) if tok.strip()]
    if not tokens:
        return False
    title_cf = title.strip().casefold()
    proc_cf = process_name.strip().casefold()
    proc_stem = proc_cf[:-4] if proc_cf.endswith(".exe") else proc_cf
    haystacks = [h for h in (title_cf, proc_cf, proc_stem) if h]
    if not haystacks:
        return False
    return any(tok in hay for tok in tokens for hay in haystacks)


def load_capture_presets(settings: SettingsManager) -> list[CapturePreset]:
    presets = []
    for row in settings.get("capture_presets", []):
        if isinstance(row, dict):
            try:
                preset = CapturePreset.from_dict(row)
            except (KeyError, ValueError):
                continue
            if preset.id and preset.name.strip():
                presets.append(preset)
    return presets


def save_capture_presets(settings: SettingsManager, presets: list[CapturePreset]) -> None:
    settings.set("capture_presets", [asdict(preset) for preset in presets])


def new_preset_id() -> str:
    return uuid4().hex


def delete_capture_preset_cascade(settings: SettingsManager, preset_id: str) -> dict[str, int]:
    """Delete *preset_id* and cascade-remove all hotkey, toolbar, quick-menu, and task references.

    Returns a summary mapping with counts of removed items per entity type.
    """
    target_id = str(preset_id or "").strip()
    if not target_id:
        return {"presets": 0, "hotkeys": 0, "toolbar_items": 0, "snip_items": 0, "custom_steps": 0}

    action_key = f"{CAPTURE_PRESET_ACTION}{target_id}"
    db = getattr(settings, "db", None)
    if getattr(settings, "storage_mode", "") == "sqlite" and db is not None:
        return db.delete_capture_preset(target_id)

    presets = load_capture_presets(settings)
    kept_presets = [p for p in presets if p.id != target_id]
    removed_presets = len(presets) - len(kept_presets)
    if removed_presets:
        save_capture_presets(settings, kept_presets)

    # 1. Remove hotkey bindings targeting capture_preset:<id>
    from screen_translate.ui.hotkeys import (
        load_custom_actions,
        load_hotkey_bindings,
        load_snip_menu_items,
        save_custom_actions,
        save_hotkey_bindings,
        save_snip_menu_items,
    )

    bindings = load_hotkey_bindings(settings)
    kept_bindings = [b for b in bindings if str(b.get("action", "")).strip() != action_key]
    removed_hotkeys = len(bindings) - len(kept_bindings)
    if removed_hotkeys:
        save_hotkey_bindings(settings, kept_bindings)

    # 2. Remove Capture Window toolbar items targeting capture_preset:<id> (when persisted)
    removed_toolbar = 0
    raw_toolbar = settings.get("capture_window_toolbar_items", [])
    if isinstance(raw_toolbar, list) and raw_toolbar:
        from screen_translate.config.capture_toolbar import (
            load_capture_toolbar_items,
            save_capture_toolbar_items,
        )

        toolbar_items = load_capture_toolbar_items(settings)
        kept_toolbar = [it for it in toolbar_items if str(it.get("action", "")).strip() != action_key]
        removed_toolbar = len(toolbar_items) - len(kept_toolbar)
        if removed_toolbar:
            save_capture_toolbar_items(settings, kept_toolbar)

    # 3. Remove Quick Menu items targeting capture_preset:<id> (when persisted)
    removed_snip = 0
    raw_snip = settings.get("snip_menu_items", [])
    if isinstance(raw_snip, list) and raw_snip:
        snip_items = load_snip_menu_items(settings)
        kept_snip = [it for it in snip_items if str(it.get("action", "")).strip() != action_key]
        removed_snip = len(snip_items) - len(kept_snip)
        if removed_snip:
            save_snip_menu_items(settings, kept_snip)

    # 4. Remove change_capture_preset steps targeting this preset from Custom Tasks
    removed_steps = 0
    customs = load_custom_actions(settings)
    if customs:
        updated_customs = []
        customs_changed = False
        for custom in customs:
            steps = custom.get("steps")
            if isinstance(steps, list):
                kept_steps = [
                    s
                    for s in steps
                    if not (
                        isinstance(s, dict)
                        and str(s.get("type", "")).strip() == "change_capture_preset"
                        and str(s.get("preset_id", "")).strip() == target_id
                    )
                ]
                if len(kept_steps) != len(steps):
                    removed_steps += len(steps) - len(kept_steps)
                    custom = {**custom, "steps": kept_steps}
                    customs_changed = True
            updated_customs.append(custom)
        if customs_changed:
            save_custom_actions(settings, updated_customs)

    return {
        "presets": removed_presets,
        "hotkeys": removed_hotkeys,
        "toolbar_items": removed_toolbar,
        "snip_items": removed_snip,
        "custom_steps": removed_steps,
    }
