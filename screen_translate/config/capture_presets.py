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
