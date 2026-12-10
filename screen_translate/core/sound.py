"""Cross-platform sound feedback catalog, resolution, and non-blocking playback."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
_SOUNDS_DIR = _ASSETS_DIR / "sounds"

# Built-in sound definitions: (sound_id, label, relative_path_under_assets)
BUILTIN_SOUNDS: tuple[tuple[str, str, str], ...] = (
    ("soft_chime", "Soft Chime", "sounds/soft_chime.wav"),
    ("success_chord", "Success Chord", "sounds/success_chord.wav"),
    ("shutter_soft", "Soft Shutter", "sounds/shutter_soft.wav"),
    ("crisp_pop", "Crisp Pop", "sounds/crisp_pop.wav"),
    ("crystal_ping", "Crystal Ping", "sounds/crystal_ping.wav"),
    ("subtle_tick", "Subtle Tick", "sounds/subtle_tick.wav"),
    ("gentle_error", "Gentle Error", "sounds/gentle_error.wav"),
    ("classic_beep", "Classic Beep", "beep.wav"),
)

BUILTIN_SOUND_MAP: dict[str, tuple[str, str]] = {
    sid: (label, rel_path) for sid, label, rel_path in BUILTIN_SOUNDS
}

# Action keys, UI labels, descriptions, and default built-in sound IDs.
SOUND_ACTIONS: tuple[tuple[str, str, str, str], ...] = (
    ("capture", "Screen / Snip Capture", "Plays when a screen region or Capture Window snapshot is captured.", "shutter_soft"),
    ("ocr_complete", "OCR Complete", "Plays when text recognition finishes.", "soft_chime"),
    ("translate_complete", "Translation Complete", "Plays when text or capture translation finishes.", "success_chord"),
    ("lens_complete", "Lens Overlay Ready", "Plays when an interactive Lens overlay renders.", "success_chord"),
    ("copy", "Copy Text / Image", "Plays when copied result or captured image is placed on the clipboard.", "subtle_tick"),
    ("save_image", "Save Image", "Plays when a captured or snipped image is saved.", "crystal_ping"),
    ("quick_translate", "Quick Translate Popup", "Plays when selected text is translated in the popup.", "soft_chime"),
    ("window_toggle", "Window & Live Mode Toggle", "Plays when toggling floating windows or Live Monitoring.", "crisp_pop"),
    ("custom_task", "Custom Task Complete", "Plays when a multi-step Custom Task pipeline finishes.", "crystal_ping"),
    ("error", "Errors & Alerts", "Plays when OCR, translation, or capture fails or is blocked.", "gentle_error"),
)

DEFAULT_SOUND_BY_ACTION: dict[str, str] = {
    action_id: default_sound for action_id, _label, _desc, default_sound in SOUND_ACTIONS
}

_SOUND_EFFECT_CACHE: dict[str, Any] = {}


def builtin_sound_path(sound_id: str) -> Path | None:
    """Return the filesystem Path for a built-in *sound_id*, or ``None`` if unknown."""
    entry = BUILTIN_SOUND_MAP.get(sound_id)
    if entry is None:
        return None
    candidate = _ASSETS_DIR / entry[1]
    return candidate if candidate.is_file() else None


def resolve_sound_path(sound_spec: str, fallback_sound_id: str = "soft_chime") -> Path | None:
    """Resolve a built-in sound ID or custom WAV file path to an existing ``Path``."""
    cleaned = str(sound_spec or "").strip()
    if cleaned in BUILTIN_SOUND_MAP:
        resolved = builtin_sound_path(cleaned)
        if resolved is not None:
            return resolved
    if cleaned:
        custom = Path(cleaned).expanduser()
        if custom.is_file():
            return custom
    return builtin_sound_path(fallback_sound_id)


def sound_display_label(sound_spec: str, *, default_sound_id: str = "") -> str:
    """Return a concise user-facing label for a sound ID or custom file path."""
    cleaned = str(sound_spec or "").strip()
    if not cleaned:
        if default_sound_id in BUILTIN_SOUND_MAP:
            return f"Default ({BUILTIN_SOUND_MAP[default_sound_id][0]})"
        return "Default"
    if cleaned in BUILTIN_SOUND_MAP:
        return BUILTIN_SOUND_MAP[cleaned][0]
    return Path(cleaned).name


def default_sound_actions_map() -> dict[str, dict[str, Any]]:
    """Return normalized default per-action sound preferences."""
    return {
        action_id: {"enabled": True, "sound": default_sound}
        for action_id, _label, _desc, default_sound in SOUND_ACTIONS
    }


def load_sound_actions_config(settings: Any) -> dict[str, dict[str, Any]]:
    """Load and normalize ``sound_feedback_actions`` from *settings*."""
    base = default_sound_actions_map()
    if settings is None:
        return base
    raw = settings.get("sound_feedback_actions", {})
    if not isinstance(raw, dict):
        return base
    for action_id, _label, _desc, default_sound in SOUND_ACTIONS:
        entry = raw.get(action_id)
        if not isinstance(entry, dict):
            continue
        sound_val = str(entry.get("sound", default_sound) or default_sound).strip()
        base[action_id] = {
            "enabled": bool(entry.get("enabled", True)),
            "sound": sound_val or default_sound,
        }
    return base


def save_sound_actions_config(
    settings: Any,
    config: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Normalize and persist ``sound_feedback_actions`` to *settings*."""
    normalized = default_sound_actions_map()
    for action_id, _label, _desc, default_sound in SOUND_ACTIONS:
        entry = config.get(action_id)
        if isinstance(entry, dict):
            sound_val = str(entry.get("sound", default_sound) or default_sound).strip()
            normalized[action_id] = {
                "enabled": bool(entry.get("enabled", True)),
                "sound": sound_val or default_sound,
            }
    if settings is not None:
        settings.set("sound_feedback_actions", normalized)
    return normalized


def normalize_sound_override(raw: Any) -> dict[str, Any]:
    """Normalize per-task sound override metadata dictionary."""
    if not isinstance(raw, dict):
        return {"override_sound": False, "sound_enabled": "default", "sound_file": ""}
    mode = str(raw.get("sound_enabled", "default") or "default").strip().lower()
    if mode not in {"default", "yes", "no"}:
        mode = "default"
    return {
        "override_sound": bool(raw.get("override_sound", False)),
        "sound_enabled": mode,
        "sound_file": str(raw.get("sound_file", "") or "").strip(),
    }


def resolve_sound_for_action(
    settings: Any,
    action_key: str,
    *,
    task_context: dict[str, Any] | None = None,
) -> tuple[bool, Path | None, int]:
    """Resolve ``(should_play, wav_path, volume_0_to_100)`` for *action_key*.

    Per-task sound overrides in *task_context* (``override_sound``,
    ``sound_enabled`` = ``"default" | "yes" | "no"``, ``sound_file``) can force
    a sound on even if the action is disabled globally, force-mute an action,
    or substitute a specific built-in/custom sound.
    """
    global_enabled = bool(settings.get("sound_feedback_enabled", True)) if settings is not None else True
    try:
        volume = max(0, min(100, int(settings.get("sound_feedback_volume", 80) if settings is not None else 80)))
    except (TypeError, ValueError):
        volume = 80

    actions_cfg = load_sound_actions_config(settings)
    fallback_id = DEFAULT_SOUND_BY_ACTION.get(action_key, "soft_chime")
    action_entry = actions_cfg.get(action_key, {"enabled": True, "sound": fallback_id})

    should_play = global_enabled and bool(action_entry.get("enabled", True))
    sound_spec = str(action_entry.get("sound", fallback_id) or fallback_id).strip()

    if task_context and task_context.get("override_sound"):
        mode = str(task_context.get("sound_enabled", "default") or "default").strip().lower()
        if mode == "no":
            should_play = False
        elif mode == "yes":
            should_play = True
        custom_spec = str(task_context.get("sound_file", "") or "").strip()
        if custom_spec:
            sound_spec = custom_spec

    if not should_play or volume <= 0:
        return False, None, volume

    wav_path = resolve_sound_path(sound_spec, fallback_sound_id=fallback_id)
    if wav_path is None:
        return False, None, volume
    return True, wav_path, volume


def _play_with_qt_multimedia(path: Path, volume: int) -> bool:
    """Attempt async playback using PyQt6.QtMultimedia.QSoundEffect on the GUI thread."""
    try:
        from PyQt6.QtCore import QThread, QUrl
        from PyQt6.QtMultimedia import QMediaDevices, QSoundEffect
        from PyQt6.QtWidgets import QApplication
    except Exception:
        return False

    app = QApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        return False
    try:
        if not QMediaDevices.audioOutputs():
            return False
        key = str(path.resolve())
        effect = _SOUND_EFFECT_CACHE.get(key)
        if effect is None:
            if len(_SOUND_EFFECT_CACHE) >= 16:
                _SOUND_EFFECT_CACHE.clear()
            effect = QSoundEffect(app)
            effect.setSource(QUrl.fromLocalFile(key))
            _SOUND_EFFECT_CACHE[key] = effect
        effect.setVolume(max(0.0, min(1.0, volume / 100.0)))
        effect.play()
        return True
    except Exception as exc:
        logger.debug("QSoundEffect playback failed for %s: %s", path, exc)
        return False


def _play_with_os_fallback(path: Path) -> bool:
    """Non-blocking OS-native WAV fallback when QtMultimedia is unavailable."""
    try:
        if sys.platform == "win32":
            import winsound

            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(str(path), flags)
            return True
        if sys.platform == "darwin":
            afplay = shutil.which("afplay")
            if afplay:
                subprocess.Popen(
                    [afplay, str(path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return True
            return False
        for tool in ("pw-play", "paplay", "aplay"):
            exe = shutil.which(tool)
            if exe:
                subprocess.Popen(
                    [exe, str(path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return True
    except Exception as exc:
        logger.debug("OS sound fallback failed for %s: %s", path, exc)
    return False


def _play_wav_backend(path: Path, volume: int) -> bool:
    """Play *path* asynchronously without blocking the UI thread."""
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or "PYTEST_CURRENT_TEST" in os.environ:
        return False
    if _play_with_qt_multimedia(path, volume):
        return True
    return _play_with_os_fallback(path)


def play_sound_preview(
    sound_spec: str,
    volume: int = 80,
    *,
    fallback_sound_id: str = "soft_chime",
) -> bool:
    """Immediately preview a built-in sound ID or custom WAV file."""
    path = resolve_sound_path(sound_spec, fallback_sound_id=fallback_sound_id)
    if path is None:
        return False
    clamped_vol = max(0, min(100, int(volume)))
    if clamped_vol <= 0:
        return False
    return _play_wav_backend(path, clamped_vol)


def play_action_sound(
    settings: Any,
    action_key: str,
    *,
    task_context: dict[str, Any] | None = None,
) -> bool:
    """Resolve and asynchronously play the feedback sound for *action_key*."""
    should_play, path, volume = resolve_sound_for_action(
        settings,
        action_key,
        task_context=task_context,
    )
    if not should_play or path is None:
        return False
    return _play_wav_backend(path, volume)
