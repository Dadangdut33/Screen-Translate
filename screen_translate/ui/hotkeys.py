"""Cross-OS global hotkey manager (pynput) and customizable ShareX-style bindings."""

from __future__ import annotations

import copy
import logging
import os
import sys
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot

from screen_translate.config.settings import DEFAULTS

if TYPE_CHECKING:
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

HOTKEY_ACTIONS: tuple[tuple[str, str, str], ...] = (
    ("snip", "Snip (Action Menu / Default)", "snip"),
    ("snip_translate", "Snip & Translate", "snip-translate"),
    ("snip_lens", "Area Translate Overlay (Lens)", "snip-lens"),
    ("snip_ocr", "Snip OCR Only (Copy Text)", "snip-ocr"),
    ("capture", "Capture Window", "capture"),
    ("capture_lens", "Capture Window Overlay (Lens)", "capture-lens"),
    ("show_main", "Show / Focus Main Window", "show"),
)
HOTKEY_ACTION_LABELS: dict[str, str] = {action_id: label for action_id, label, _cli in HOTKEY_ACTIONS}
HOTKEY_ACTION_CLI: dict[str, str] = {action_id: cli for action_id, _label, cli in HOTKEY_ACTIONS}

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


def default_hotkey_bindings() -> list[dict[str, Any]]:
    """Return a fresh copy of the factory default hotkey bindings."""
    return copy.deepcopy(list(DEFAULTS["hotkey_bindings"]))


def normalize_binding(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalize a single hotkey binding dictionary."""
    action = str(entry.get("action", "")).strip()
    if action not in HOTKEY_ACTION_LABELS:
        return None
    shortcut = str(entry.get("shortcut", "")).strip().lower()
    try:
        delay_ms = max(0, min(10000, int(entry.get("delay_ms", 0))))
    except (TypeError, ValueError):
        delay_ms = 0
    enabled = bool(entry.get("enabled", True))
    return {
        "action": action,
        "shortcut": shortcut,
        "delay_ms": delay_ms,
        "enabled": enabled,
    }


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
        snip_hk = str(settings.get("hk_snip_cap", "ctrl+alt+t")).strip()
        snip_delay = int(settings.get("hk_snip_cap_delay", 0))
        if snip_hk:
            migrated.append(
                {"action": "snip", "shortcut": snip_hk, "delay_ms": snip_delay, "enabled": True}
            )
        cap_hk = str(settings.get("hk_cap_window", "")).strip()
        cap_delay = int(settings.get("hk_cap_window_delay", 1000))
        if cap_hk:
            migrated.append(
                {"action": "capture", "shortcut": cap_hk, "delay_ms": cap_delay, "enabled": True}
            )
        if not migrated:
            migrated = default_hotkey_bindings()
        settings.set("hotkey_bindings", migrated)
        return migrated

    raw = settings.get("hotkey_bindings", default_hotkey_bindings())
    if not isinstance(raw, list):
        return default_hotkey_bindings()
    bindings = [item for entry in raw if isinstance(entry, dict) and (item := normalize_binding(entry)) is not None]
    return bindings


def save_hotkey_bindings(settings: SettingsManager, bindings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Persist normalized bindings and mirror legacy keys for backwards compatibility."""
    cleaned = [item for entry in bindings if (item := normalize_binding(entry)) is not None]
    settings.set("hotkey_bindings", cleaned)
    first_snip = next((b for b in cleaned if b["action"] in {"snip", "snip_translate"} and b["enabled"]), None)
    first_cap = next((b for b in cleaned if b["action"] in {"capture", "capture_lens"} and b["enabled"]), None)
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
            "summary": "Global hotkeys are supported and active on Windows.",
            "guidance": (
                "Press any shortcut globally to trigger captures or Lens overlay. "
                "You can also trigger actions from scripts via `screen-translate --action ...`."
            ),
        }
    if sys.platform == "darwin":
        trusted = _macos_accessibility_trusted()
        return {
            "platform": "macOS",
            "supported": True,
            "available": trusted,
            "summary": (
                "Global hotkeys are active on macOS."
                if trusted
                else "Global hotkeys require Accessibility permission on macOS."
            ),
            "guidance": (
                "Grant permission in System Settings → Privacy & Security → Accessibility (for global hotkeys) "
                "and Screen Recording (for capture). You can also bind macOS Shortcuts or Automator to "
                "`screen-translate --action snip`."
            ),
        }
    if sys.platform.startswith("linux"):
        session = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
        if session == "wayland":
            return {
                "platform": "Linux (Wayland)",
                "supported": False,
                "available": False,
                "summary": "Global hotkeys are blocked by Wayland compositors for security.",
                "guidance": (
                    "Bind a custom keyboard shortcut in your desktop environment (GNOME, KDE, Hyprland, Sway) "
                    "to run `screen-translate --action snip` or `screen-translate --action snip-lens`."
                ),
            }
        has_display = bool(os.environ.get("DISPLAY"))
        return {
            "platform": "Linux (X11)",
            "supported": True,
            "available": has_display,
            "summary": (
                "Global hotkeys are active on Linux X11 (no root permissions required)."
                if has_display
                else "X11 DISPLAY is not set; global hotkeys are unavailable."
            ),
            "guidance": (
                "Global hotkeys use X11 directly via pynput without needing sudo/evdev access. "
                "You can also trigger actions via `screen-translate --action ...`."
            ),
        }
    return {
        "platform": sys.platform,
        "supported": False,
        "available": False,
        "summary": f"Global hotkeys are not verified on {sys.platform}.",
        "guidance": "Use workspace buttons or CLI commands (`screen-translate --action ...`).",
    }


def dispatch_hotkey_action(controller: AppController, action: str) -> None:
    """Execute one hotkey/IPC action safely on the Qt main thread."""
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
    elif action == "show_main":
        if controller.main_window is not None:
            controller.main_window.show_and_raise()


class HotkeyManager(QObject):
    """Thread-safe global hotkey listener backed by pynput."""

    triggered = pyqtSignal(str, int)
    status_changed = pyqtSignal()

    def __init__(self, controller: AppController, settings: SettingsManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.settings = settings
        self._listener: Any = None
        self.last_error = ""
        self.active_count = 0
        self.triggered.connect(self._on_triggered)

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
                mapping[combo] = lambda act=action, d=delay_ms: self.triggered.emit(act, d)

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
            QTimer.singleShot(delay_ms, lambda: dispatch_hotkey_action(self.controller, action))
        else:
            dispatch_hotkey_action(self.controller, action)
