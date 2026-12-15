"""Cross-OS CLI argument parsing and QLocalServer/QLocalSocket IPC."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import logging
import sys
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

from screen_translate import __version__
from screen_translate.ui.hotkeys import (
    binding_display_title,
    dispatch_hotkey_action,
    find_binding_by_ipc_name,
    load_hotkey_bindings,
    normalize_ipc_name,
    platform_hotkey_status,
)

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

IPC_ACTIONS: tuple[str, ...] = (
    "snip",
    "snip-translate",
    "snip-lens",
    "snip-ocr",
    "quick-translate",
    "send-selection",
    "send-selection-dict",
    "capture",
    "capture-lens",
    "capture-ocr",
    "capture-grab",
    "capture-toggle",
    "capture-live-toggle",
    "capture-live-capture",
    "capture-live-lens",
    "capture-live-mode",
    "capture-screen",
    "capture-monitor",
    "capture-region",
    "grab-result",
    "mask-toggle",
    "translate",
    "show",
    "hide",
    "toggle",
    "status",
    "quit",
)

_ACTION_TO_HOTKEY: dict[str, str] = {
    "snip": "snip",
    "snip-translate": "snip_translate",
    "snip-lens": "snip_lens",
    "snip-ocr": "snip_ocr",
    "quick-translate": "quick_translate",
    "send-selection": "send_selection_to_main",
    "send-selection-dict": "send_selection_to_dictionary",
    "capture": "capture",
    "capture-lens": "capture_lens",
    "capture-ocr": "capture_ocr",
    "capture-grab": "capture_grab",
    "capture-toggle": "capture_toggle",
    "capture-live-toggle": "capture_live_toggle",
    "capture-live-capture": "capture_live_capture",
    "capture-live-lens": "capture_live_lens",
    "capture-live-mode": "capture_live_mode_toggle",
    "capture-screen": "capture_screen",
    "capture-monitor": "capture_monitor",
    "capture-region": "capture_region",
    "grab-result": "grab_result",
    "mask-toggle": "mask_toggle",
    "show": "show_main",
}

TEXT_IPC_ACTIONS: frozenset[str] = frozenset(
    {
        "translate",
        "quick-translate",
        "send-selection",
        "send-selection-dict",
    }
)


def _read_stream_text(stream: Any) -> str:
    if stream is None or getattr(stream, "closed", False):
        return ""
    try:
        raw = stream.read()
    except (OSError, ValueError):
        return ""
    return str(raw or "").rstrip("\r\n")


def resolve_cli_text(
    text_arg: str,
    *,
    action: str = "",
    task: str = "",
    stdin: Any = None,
) -> str:
    """Resolve CLI text from ``--text`` or piped (non-TTY) standard input.

    When ``--text -`` is passed, reads directly from stdin. When ``--text`` is
    omitted for text/selection or custom-task actions and stdin is piped (not a TTY),
    reads stdin automatically so commands like ``wl-paste -p | screen-translate --action quick-translate``
    work seamlessly on Wayland and in shell scripts.
    """
    stream = sys.stdin if stdin is None else stdin
    if text_arg == "-":
        return _read_stream_text(stream)
    if text_arg:
        return text_arg

    wants_stdin = (
        action in TEXT_IPC_ACTIONS
        or bool(task)
        or (bool(action) and action not in IPC_ACTIONS)
    )
    if not wants_stdin or stream is None or getattr(stream, "closed", False):
        return ""
    isatty = getattr(stream, "isatty", None)
    try:
        if callable(isatty) and isatty():
            return ""
    except (OSError, ValueError):
        return ""
    return _read_stream_text(stream)


def default_ipc_server_name() -> str:
    """Return a per-user IPC socket/pipe name."""
    try:
        user = getpass.getuser()
    except Exception:
        user = "default"
    digest = hashlib.sha256(user.encode("utf-8")).hexdigest()[:12]
    return f"screen-translate-ipc-{digest}"


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="screen-translate",
        description="Screen Translate desktop OCR & translation application and IPC CLI.",
    )
    parser.add_argument(
        "-s",
        "--silent",
        action="store_true",
        help="Start minimized to the system tray.",
    )
    parser.add_argument(
        "--action",
        default="",
        help=(
            "Built-in action ("
            + ", ".join(IPC_ACTIONS)
            + ") or a custom hotkey IPC name."
        ),
    )
    parser.add_argument(
        "--task",
        default="",
        help="Trigger a custom hotkey task workflow by its configured IPC name.",
    )
    parser.add_argument(
        "--text",
        default="",
        help=(
            "Text for translate or selection actions (use '-' or pipe stdin, "
            "e.g. 'wl-paste -p | screen-translate --action quick-translate')."
        ),
    )
    parser.add_argument("--source", default="", help="Optional source language code override.")
    parser.add_argument("--target", default="", help="Optional target language code override.")
    parser.add_argument("--engine", default="", help="Optional translation backend name override.")
    parser.add_argument("--json", action="store_true", help="Output IPC response as JSON.")
    parser.add_argument("--wait-for-exit", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="IPC connection and response timeout in seconds (default: 5.0).",
    )
    return parser


def parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = build_cli_parser()
    # Use parse_known_args so Qt platform args (e.g. -platform offscreen) don't fail CLI parsing.
    args, _unknown = parser.parse_known_args(argv)
    return args


def send_ipc_command(
    server_name: str,
    payload: dict[str, Any],
    *,
    timeout_ms: int = 5000,
) -> dict[str, Any] | None:
    """Connect to an existing Screen Translate IPC server, send *payload*, and return its response."""
    socket = QLocalSocket()
    socket.connectToServer(server_name)
    if not socket.waitForConnected(min(600, max(100, timeout_ms))):
        return None
    try:
        data = (json.dumps(payload, ensure_ascii=True) + "\n").encode("utf-8")
        socket.write(data)
        socket.flush()
        socket.waitForBytesWritten(min(1000, timeout_ms))
        buffer = b""
        while b"\n" not in buffer:
            if not socket.waitForReadyRead(timeout_ms):
                break
            buffer += socket.readAll().data()
        line = buffer.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
        if not line:
            return {"ok": False, "error": "Empty IPC response from running instance."}
        parsed = json.loads(line)
        return parsed if isinstance(parsed, dict) else {"ok": False, "error": "Invalid IPC response."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        socket.disconnectFromServer()
        socket.deleteLater()


def focus_existing_instance(
    server_name: str,
    *,
    silent: bool = False,
    timeout_ms: int = 1500,
) -> bool:
    """Return True if another Screen Translate instance is already running.

    When *silent* is False, asks the running instance to show and focus its main window.
    When *silent* is True, pings ``status`` so a tray-only startup does not pop the window open.
    """
    payload = {"action": "status" if silent else "show"}
    response = send_ipc_command(server_name, payload, timeout_ms=timeout_ms)
    return response is not None


def handle_ipc_request(controller: AppController, request: dict[str, Any]) -> dict[str, Any]:
    """Execute one IPC request on the GUI thread and return a JSON-serializable response."""
    action = str(request.get("action", "")).strip()
    task_name = str(request.get("task", "")).strip()
    lookup_name = task_name or action
    custom_binding: dict[str, Any] | None = None
    if action not in IPC_ACTIONS:
        custom_binding = find_binding_by_ipc_name(controller.settings, lookup_name)
        if custom_binding is None:
            return {"ok": False, "error": f"Unknown IPC action or task: {lookup_name}"}

    source = str(request.get("source", "")).strip()
    target = str(request.get("target", "")).strip()
    engine = str(request.get("engine", "")).strip()
    if source:
        controller.settings.set("sourceLang", source)
    if target:
        controller.settings.set("targetLang", target)
    if engine and (engine == "None" or engine in controller._backends):
        controller.set_active_backend(engine)
    if (source or target or engine) and controller.main_window is not None:
        controller.main_window._restore_state()

    if custom_binding is not None:
        task_action = str(custom_binding.get("action", "snip"))
        ts = custom_binding.get("task_settings")
        ocr_override = ts.get("ocr_engine") if isinstance(ts, dict) and ts.get("override_languages") else ""
        if (
            task_action
            not in {
                "quick_translate",
                "send_selection_to_main",
                "send_selection_to_dictionary",
                "grab_result",
                "show_main",
                "toggle_main",
                "capture_toggle",
                "capture_live_toggle",
                "capture_live_mode_toggle",
                "mask_toggle",
            }
            and not ocr_override
            and (reason := controller.capture_unavailable_reason())
        ):
            return {"ok": False, "error": reason}
        selected_text = str(request.get("text", "")).strip() or None
        if selected_text is not None and task_action in {
            "quick_translate",
            "send_selection_to_main",
            "send_selection_to_dictionary",
        }:
            task_ctx = dict(ts) if isinstance(ts, dict) else None
            if task_action == "quick_translate":
                QTimer.singleShot(
                    0,
                    lambda t=selected_text, ctx=task_ctx: controller.quick_translate_selection(
                        text=t, task_context=ctx
                    ),
                )
            elif task_action == "send_selection_to_main":
                QTimer.singleShot(
                    0,
                    lambda t=selected_text, ctx=task_ctx: controller.send_selection_to_main_window(
                        text=t, task_context=ctx
                    ),
                )
            else:
                QTimer.singleShot(
                    0,
                    lambda t=selected_text, ctx=task_ctx: controller.send_selection_to_dictionary(
                        text=t, task_context=ctx
                    ),
                )
        else:
            QTimer.singleShot(
                0,
                lambda act=task_action, b=dict(custom_binding): dispatch_hotkey_action(
                    controller, act, binding=b
                ),
            )
        return {
            "ok": True,
            "message": f"Triggered custom task '{normalize_ipc_name(lookup_name)}' ({binding_display_title(custom_binding)}).",
        }

    if action == "status":
        custom_tasks = [
            {
                "ipc_name": str(b.get("ipc_name", "")),
                "title": binding_display_title(b),
                "action": str(b.get("action", "")),
            }
            for b in load_hotkey_bindings(controller.settings)
            if b.get("ipc_name")
        ]
        return {
            "ok": True,
            "running": True,
            "version": __version__,
            "ocr_backend": controller.active_ocr_backend_name(),
            "ocr_ready": controller.ocr.ready_engines(),
            "translation_backend": controller.active_backend_name(),
            "hotkeys": platform_hotkey_status(),
            "custom_tasks": custom_tasks,
        }

    if action == "show":
        if controller.main_window is not None:
            controller.main_window.show_and_raise()
        return {"ok": True, "message": "Main window shown."}

    if action == "hide":
        if controller.main_window is not None:
            controller.main_window.hide()
        return {"ok": True, "message": "Main window hidden."}

    if action == "toggle":
        mw = controller.main_window
        if mw is not None:
            if mw.isVisible() and not mw.isMinimized():
                mw.hide()
                return {"ok": True, "message": "Main window hidden."}
            mw.show_and_raise()
        return {"ok": True, "message": "Main window shown."}

    if action == "quit":
        mw = controller.main_window
        if mw is not None:
            QTimer.singleShot(50, mw._quit_app)
        return {"ok": True, "message": "Shutting down Screen Translate."}

    if action == "translate":
        text = str(request.get("text", ""))
        if not text.strip():
            return {"ok": False, "error": "--text or piped stdin is required for --action translate."}
        controller.translate_text(text)
        return {"ok": True, "message": "Translation started."}

    if action == "quick-translate":
        selected_text = str(request.get("text", "")).strip() or None
        QTimer.singleShot(
            0,
            lambda t=selected_text: controller.quick_translate_selection(text=t),
        )
        return {"ok": True, "message": "Triggered quick translate popup."}

    if action == "send-selection":
        selected_text = str(request.get("text", "")).strip() or None
        QTimer.singleShot(
            0,
            lambda t=selected_text: controller.send_selection_to_main_window(text=t),
        )
        return {"ok": True, "message": "Triggered send selection to main window."}

    if action == "send-selection-dict":
        selected_text = str(request.get("text", "")).strip() or None
        QTimer.singleShot(
            0,
            lambda t=selected_text: controller.send_selection_to_dictionary(text=t),
        )
        return {"ok": True, "message": "Triggered send selection to dictionary."}

    if action == "grab-result":
        if hasattr(controller, "grab_latest_result_to_clipboard"):
            copied = controller.grab_latest_result_to_clipboard()
            if copied:
                return {"ok": True, "message": "Copied latest translation result.", "text": copied}
            return {"ok": False, "error": "No translated result is available yet."}

    if action == "capture-toggle":
        QTimer.singleShot(0, lambda: dispatch_hotkey_action(controller, "capture_toggle"))
        return {"ok": True, "message": "Toggled capture window."}

    if action == "capture-live-toggle":
        QTimer.singleShot(0, lambda: dispatch_hotkey_action(controller, "capture_live_toggle"))
        return {"ok": True, "message": "Toggled capture window live monitoring."}

    if action == "capture-live-capture":
        QTimer.singleShot(0, lambda: dispatch_hotkey_action(controller, "capture_live_capture"))
        return {"ok": True, "message": "Toggled live monitoring (Capture mode)."}

    if action == "capture-live-lens":
        QTimer.singleShot(0, lambda: dispatch_hotkey_action(controller, "capture_live_lens"))
        return {"ok": True, "message": "Toggled live monitoring (Lens mode)."}

    if action == "capture-live-mode":
        QTimer.singleShot(0, lambda: dispatch_hotkey_action(controller, "capture_live_mode_toggle"))
        return {"ok": True, "message": "Switched live monitoring mode between Capture and Lens."}

    if action == "mask-toggle":
        QTimer.singleShot(0, lambda: dispatch_hotkey_action(controller, "mask_toggle"))
        return {"ok": True, "message": "Toggled mask window."}

    if action in {
        "snip",
        "snip-translate",
        "snip-lens",
        "snip-ocr",
        "capture",
        "capture-lens",
        "capture-ocr",
        "capture-grab",
        "capture-screen",
        "capture-monitor",
        "capture-region",
    }:
        if reason := controller.capture_unavailable_reason():
            return {"ok": False, "error": reason}
        hotkey_action = _ACTION_TO_HOTKEY[action]
        QTimer.singleShot(0, lambda act=hotkey_action: dispatch_hotkey_action(controller, act))
        return {"ok": True, "message": f"Triggered {action}."}

    return {"ok": False, "error": f"Unhandled IPC action: {action}"}


class IPCServer(QObject):
    """Cross-platform local socket server listening for CLI/IPC commands."""

    command_received = pyqtSignal(dict)

    def __init__(
        self,
        controller: AppController,
        server_name: str | None = None,
        parent: QObject | None = None,
        *,
        allow_actions: bool = True,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.allow_actions = allow_actions
        self.server_name = server_name or default_ipc_server_name()
        self.server = QLocalServer(self)
        self.server.newConnection.connect(self._on_new_connection)

    def start(self) -> bool:
        """Start listening, removing a stale socket only if no live server answers."""
        if self.server.isListening():
            return True
        if not self.server.listen(self.server_name):
            # Remove stale Unix domain socket left by a crash and retry once.
            QLocalServer.removeServer(self.server_name)
            if not self.server.listen(self.server_name):
                logger.warning("Could not start IPC server %s: %s", self.server_name, self.server.errorString())
                return False
        logger.info("IPC server listening on %s", self.server_name)
        return True

    def stop(self) -> None:
        if self.server.isListening():
            self.server.close()
        QLocalServer.removeServer(self.server_name)

    def _on_new_connection(self) -> None:
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if socket is None:
                continue
            socket.readyRead.connect(lambda s=socket: self._read_socket(s))
            socket.disconnected.connect(socket.deleteLater)
            if socket.bytesAvailable() > 0:
                self._read_socket(socket)

    def _read_socket(self, socket: QLocalSocket) -> None:
        raw = socket.readAll().data().decode("utf-8", errors="replace").strip()
        if not raw:
            return
        try:
            request = json.loads(raw.splitlines()[0])
            if not isinstance(request, dict):
                raise ValueError("IPC payload must be a JSON object.")
            if not self.allow_actions and (
                request.get("task") or request.get("action") not in {"show", "status"}
            ):
                raise ValueError("Use Screen Translate's own controls while it is running as administrator.")
            self.command_received.emit(request)
            response = handle_ipc_request(self.controller, request)
        except Exception as exc:
            response = {"ok": False, "error": str(exc)}
        try:
            socket.write((json.dumps(response, ensure_ascii=True) + "\n").encode("utf-8"))
            socket.flush()
            socket.disconnectFromServer()
        except Exception:
            pass
