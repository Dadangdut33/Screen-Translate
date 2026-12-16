"""Composable multi-step Custom Task pipeline schema, presets, and async runner."""

from __future__ import annotations

import copy
import logging
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyperclip
from PyQt6.QtCore import QObject, QPoint, QRect, QRunnable, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QImage
from PyQt6.QtWidgets import QApplication

from screen_translate.core.history import append_history
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.core.ocr_images import new_ocr_run_id
from screen_translate.core.sound import (
    normalize_sound_override,
    play_action_sound,
    play_sound_preview,
    sound_display_label,
)

if TYPE_CHECKING:
    from screen_translate.ui.controller import AppController

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------
# Step catalog & metadata
# ------------------------------------------------------------------

STEP_GROUPS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "Window Control",
        (
            ("hide_window", "Hide Window", "mdi6.eye-off-outline"),
            ("show_window", "Show Window", "mdi6.eye-outline"),
            ("toggle_window", "Toggle Window", "mdi6.swap-horizontal"),
            ("change_capture_preset", "Change Capture Preset", "mdi6.bookmark-outline"),
        ),
    ),
    (
        "Timing",
        (
            ("delay", "Delay / Wait", "mdi6.timer-sand"),
        ),
    ),
    (
        "Capture & Image",
        (
            ("capture", "Capture Screen / Area", "mdi6.camera-outline"),
            ("copy_image", "Copy Image to Clipboard", "mdi6.image-multiple-outline"),
            ("save_image", "Save Image to Disk", "mdi6.content-save-outline"),
        ),
    ),
    (
        "OCR & Translation",
        (
            ("ocr", "Run OCR (Extract Text)", "mdi6.text-recognition"),
            ("translate", "Translate Text / Blocks", "mdi6.translate"),
            ("show_lens", "Show Lens Overlay", "mdi6.google-lens"),
        ),
    ),
    (
        "Output & After-Task",
        (
            ("copy_text", "Copy Text to Clipboard", "mdi6.content-copy"),
            ("update_windows", "Update App Windows", "mdi6.application-edit-outline"),
            ("save_history", "Save to History", "mdi6.history"),
            ("notify", "Show Notification", "mdi6.bell-outline"),
            ("play_sound", "Play Sound Feedback", "mdi6.volume-high"),
            ("run_command", "Run External Command", "mdi6.console"),
        ),
    ),
)

STEP_META: dict[str, tuple[str, str]] = {
    step_type: (label, icon)
    for _group, items in STEP_GROUPS
    for step_type, label, icon in items
}

WINDOW_TARGETS: tuple[tuple[str, str], ...] = (
    ("main", "Main Window"),
    ("capture", "Capture Window"),
    ("query", "Query Window"),
    ("result", "Result Window"),
    ("mask", "Mask Window"),
    ("all", "All App Windows"),
)

CAPTURE_SOURCES: tuple[tuple[str, str], ...] = (
    ("use_existing", "Use Snipped Image (Quick Menu) or Active Monitor"),
    ("capture_window", "Capture Window Area"),
    ("active_monitor", "Active Monitor (at Cursor)"),
    ("all_monitors", "All Monitors (Virtual Desktop)"),
    ("saved_region", "Saved Virtual Capture Region"),
)

COPY_TEXT_MODES: tuple[tuple[str, str], ...] = (
    ("translated", "Translated Text"),
    ("ocr", "Captured OCR Text"),
    ("both", "Both (OCR + Translated)"),
)

CUSTOM_TASK_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "name": "Silent Grab Translation",
        "icon": "mdi6.clipboard-text-outline",
        "description": "Hide main window, capture active monitor, OCR, translate, copy result, and restore main window.",
        "steps": [
            {"type": "hide_window", "target": "main"},
            {"type": "delay", "ms": 150},
            {"type": "capture", "source": "active_monitor"},
            {"type": "ocr", "engine": "", "source_lang": "", "lens": False},
            {"type": "translate", "engine": "", "source_lang": "", "target_lang": ""},
            {"type": "copy_text", "which": "translated"},
            {"type": "save_history"},
            {"type": "show_window", "target": "main"},
            {"type": "notify", "title": "Translation Copied", "message": "Translated text copied to clipboard."},
        ],
    },
    {
        "name": "Delayed Capture Window Lens",
        "icon": "mdi6.google-lens",
        "description": "Wait 500 ms, capture the Capture Window area, run Lens OCR + translation, and render overlay in-place.",
        "steps": [
            {"type": "delay", "ms": 500},
            {"type": "capture", "source": "capture_window"},
            {"type": "ocr", "engine": "", "source_lang": "", "lens": True},
            {"type": "translate", "engine": "", "source_lang": "", "target_lang": ""},
            {"type": "show_lens"},
            {"type": "copy_text", "which": "translated"},
        ],
    },
    {
        "name": "Quick Menu: Save Image + Copy OCR",
        "icon": "mdi6.content-save-outline",
        "description": "Save the snipped image to disk, extract OCR text, copy OCR text to clipboard, and notify.",
        "steps": [
            {"type": "capture", "source": "use_existing"},
            {"type": "save_image", "folder": ""},
            {"type": "ocr", "engine": "", "source_lang": "", "lens": False},
            {"type": "copy_text", "which": "ocr"},
            {"type": "notify", "title": "OCR Saved & Copied", "message": "Image saved and OCR text copied."},
        ],
    },
    {
        "name": "Capture Window → Result Popup",
        "icon": "mdi6.message-text-outline",
        "description": "Capture from Capture Window, translate, update windows, and show the floating Result window.",
        "steps": [
            {"type": "capture", "source": "capture_window"},
            {"type": "ocr", "engine": "", "source_lang": "", "lens": False},
            {"type": "translate", "engine": "", "source_lang": "", "target_lang": ""},
            {"type": "update_windows", "update_main": True, "update_query": True, "update_result": True},
            {"type": "show_window", "target": "result"},
            {"type": "save_history"},
        ],
    },
)


def default_step(step_type: str) -> dict[str, Any]:
    """Return a clean default step dictionary for *step_type*."""
    if step_type in {"hide_window", "show_window", "toggle_window"}:
        return {"type": step_type, "target": "main" if step_type != "toggle_window" else "capture"}
    if step_type == "change_capture_preset":
        return {"type": "change_capture_preset", "preset_id": "__cycle__", "preset_name": "Cycle Next Preset"}
    if step_type == "delay":
        return {"type": "delay", "ms": 300}
    if step_type == "capture":
        return {"type": "capture", "source": "capture_window"}
    if step_type == "copy_image":
        return {"type": "copy_image"}
    if step_type == "save_image":
        return {"type": "save_image", "folder": ""}
    if step_type == "ocr":
        return {"type": "ocr", "engine": "", "source_lang": "", "lens": False}
    if step_type == "translate":
        return {"type": "translate", "engine": "", "source_lang": "", "target_lang": ""}
    if step_type == "show_lens":
        return {"type": "show_lens"}
    if step_type == "copy_text":
        return {"type": "copy_text", "which": "translated"}
    if step_type == "update_windows":
        return {"type": "update_windows", "update_main": True, "update_query": True, "update_result": True}
    if step_type == "save_history":
        return {"type": "save_history"}
    if step_type == "notify":
        return {"type": "notify", "title": "Task Complete", "message": "{translated}"}
    if step_type == "play_sound":
        return {"type": "play_sound", "sound": ""}
    if step_type == "run_command":
        return {"type": "run_command", "command": ""}
    return {"type": "delay", "ms": 100}


def normalize_step(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalize a single custom task step."""
    if not isinstance(raw, dict):
        return None
    step_type = str(raw.get("type", "")).strip()
    if step_type not in STEP_META:
        return None
    step = default_step(step_type)
    if step_type in {"hide_window", "show_window", "toggle_window"}:
        target = str(raw.get("target", step["target"])).strip()
        valid_targets = {t for t, _ in WINDOW_TARGETS}
        step["target"] = target if target in valid_targets else step["target"]
    elif step_type == "change_capture_preset":
        preset_id = str(raw.get("preset_id", "__cycle__") or "__cycle__").strip()
        step["preset_id"] = preset_id or "__cycle__"
        preset_name = str(raw.get("preset_name", "") or "").strip()
        step["preset_name"] = preset_name or ("Cycle Next Preset" if step["preset_id"] == "__cycle__" else step["preset_id"])
    elif step_type == "delay":
        try:
            step["ms"] = max(0, min(30000, int(raw.get("ms", 300))))
        except (TypeError, ValueError):
            step["ms"] = 300
    elif step_type == "capture":
        src = str(raw.get("source", step["source"])).strip()
        valid_src = {s for s, _ in CAPTURE_SOURCES}
        step["source"] = src if src in valid_src else "capture_window"
    elif step_type == "save_image":
        step["folder"] = str(raw.get("folder", "") or "").strip()
    elif step_type == "ocr":
        step["engine"] = str(raw.get("engine", "") or "").strip()
        step["source_lang"] = str(raw.get("source_lang", "") or "").strip()
        step["lens"] = bool(raw.get("lens", False))
    elif step_type == "translate":
        step["engine"] = str(raw.get("engine", "") or "").strip()
        step["source_lang"] = str(raw.get("source_lang", "") or "").strip()
        step["target_lang"] = str(raw.get("target_lang", "") or "").strip()
    elif step_type == "copy_text":
        which = str(raw.get("which", "translated")).strip()
        step["which"] = which if which in {m for m, _ in COPY_TEXT_MODES} else "translated"
    elif step_type == "update_windows":
        step["update_main"] = bool(raw.get("update_main", True))
        step["update_query"] = bool(raw.get("update_query", True))
        step["update_result"] = bool(raw.get("update_result", True))
    elif step_type == "notify":
        step["title"] = str(raw.get("title", "Task Complete") or "Task Complete").strip()
        step["message"] = str(raw.get("message", "") or "").strip()
    elif step_type == "play_sound":
        step["sound"] = str(raw.get("sound", "") or "").strip()
    elif step_type == "run_command":
        step["command"] = str(raw.get("command", "") or "").strip()
    return step


def step_summary(step: dict[str, Any]) -> str:
    """Return a concise human-readable summary of one pipeline step."""
    st = str(step.get("type", ""))
    label = STEP_META.get(st, (st, ""))[0]
    win_labels = dict(WINDOW_TARGETS)
    src_labels = dict(CAPTURE_SOURCES)
    copy_labels = dict(COPY_TEXT_MODES)

    if st in {"hide_window", "show_window", "toggle_window"}:
        return f"{label}: {win_labels.get(str(step.get('target', 'main')), 'Main Window')}"
    if st == "change_capture_preset":
        pid = str(step.get("preset_id", "__cycle__") or "__cycle__").strip()
        if pid == "__cycle__":
            return f"{label}: Cycle Next Preset"
        pname = str(step.get("preset_name", "") or "").strip() or pid
        return f"{label}: {pname}"
    if st == "delay":
        return f"{label}: {int(step.get('ms', 0))} ms"
    if st == "capture":
        return f"{label}: {src_labels.get(str(step.get('source', 'capture_window')), 'Capture Window')}"
    if st == "save_image":
        folder = str(step.get("folder", "")).strip()
        return f"{label}: {folder}" if folder else f"{label}: Default capture folder"
    if st == "ocr":
        eng = str(step.get("engine", "")).strip() or "Active OCR"
        lang = str(step.get("source_lang", "")).strip() or "Current lang"
        mode = "Lens blocks" if step.get("lens") else "Text"
        return f"{label}: {eng} · {lang} ({mode})"
    if st == "translate":
        eng = str(step.get("engine", "")).strip() or "Active provider"
        src = str(step.get("source_lang", "")).strip() or "Current"
        tgt = str(step.get("target_lang", "")).strip() or "Current"
        return f"{label}: {eng} ({src} → {tgt})"
    if st == "copy_text":
        return f"{label}: {copy_labels.get(str(step.get('which', 'translated')), 'Translated Text')}"
    if st == "update_windows":
        targets = [
            name
            for flag, name in (("update_main", "Main"), ("update_query", "Query"), ("update_result", "Result"))
            if step.get(flag, True)
        ]
        return f"{label}: {', '.join(targets) or 'None'}"
    if st == "notify":
        title = str(step.get("title", "Task Complete")).strip()
        return f"{label}: {title}"
    if st == "play_sound":
        snd = str(step.get("sound", "")).strip()
        return f"{label}: {sound_display_label(snd, default_sound_id='custom_task')}"
    if st == "run_command":
        cmd = str(step.get("command", "")).strip()
        return f"{label}: {cmd[:40]}" if cmd else f"{label}: (no command set)"
    return label


# ------------------------------------------------------------------
# Non-blocking async pipeline runner
# ------------------------------------------------------------------

@dataclass
class TaskExecutionContext:
    """Mutable state carried between consecutive steps of a Custom Task run."""

    image: Any = None
    anchor_rect: QRect | None = None
    from_capture_window: bool = False
    task_context: dict[str, Any] | None = None
    ocr_text: str = ""
    ocr_blocks: list[OCRTextBlock] = field(default_factory=list)
    translated_text: str = ""
    translated_pairs: list[tuple[OCRTextBlock, str]] = field(default_factory=list)
    saved_image_path: str = ""
    run_id: str = field(default_factory=new_ocr_run_id)
    ocr_engine_used: str = ""
    translation_engine_used: str = ""
    source_lang_used: str = ""
    target_lang_used: str = ""


class _StepWorkerSignals(QObject):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)


class _FuncRunnable(QRunnable):
    def __init__(self, fn: Any) -> None:
        super().__init__()
        self.fn = fn
        self.signals = _StepWorkerSignals()

    def run(self) -> None:
        try:
            res = self.fn()
            self.signals.done.emit(res)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class CustomTaskRunner(QObject):
    """Execute a Custom Task's ordered steps without blocking the Qt GUI thread."""

    finished = pyqtSignal(bool, str)

    def __init__(
        self,
        controller: AppController,
        task_def: dict[str, Any],
        *,
        initial_image: Any = None,
        anchor_rect: QRect | None = None,
        task_context: dict[str, Any] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.task_def = copy.deepcopy(task_def)
        raw_steps = task_def.get("steps")
        self._steps: list[dict[str, Any]] = [
            s for s in (normalize_step(item) for item in (raw_steps or [])) if s is not None
        ]
        self._index = 0
        self.ctx = TaskExecutionContext(
            image=initial_image,
            anchor_rect=QRect(anchor_rect) if anchor_rect is not None else None,
            task_context=dict(task_context) if task_context is not None else None,
        )
        self._active_workers: list[_FuncRunnable] = []
        self._started_at: float = 0.0

    def _effective_sound_context(self) -> dict[str, Any] | None:
        task_ov = normalize_sound_override(self.task_def.get("sound_override"))
        base = task_ov if task_ov.get("override_sound") else None
        tctx = self.ctx.task_context
        if tctx and tctx.get("override_sound"):
            merged = dict(base or {})
            merged["override_sound"] = True
            mode = str(tctx.get("sound_enabled", "default") or "default").strip().lower()
            if mode != "default" or "sound_enabled" not in merged:
                merged["sound_enabled"] = mode
            sf = str(tctx.get("sound_file", "") or "").strip()
            if sf or "sound_file" not in merged:
                merged["sound_file"] = sf
            return merged
        return base

    def _finish_task(self, ok: bool, message: str) -> None:
        settings = getattr(self.controller, "settings", None)
        action_key = "custom_task" if ok else "error"
        task_name = str(self.task_def.get("name", "") or "Custom Task")
        elapsed_ms = (time.perf_counter() - self._started_at) * 1000.0 if self._started_at else 0.0
        if ok:
            logger.info(
                "Custom task '%s' completed (elapsed=%.0fms, run_id=%s)",
                task_name,
                elapsed_ms,
                self.ctx.run_id,
            )
        else:
            logger.warning(
                "Custom task '%s' failed: %s (elapsed=%.0fms, run_id=%s)",
                task_name,
                message,
                elapsed_ms,
                self.ctx.run_id,
            )
        play_action_sound(settings, action_key, task_context=self._effective_sound_context())
        self.finished.emit(ok, message)

    def start(self) -> None:
        """Begin executing step 0."""
        self._started_at = time.perf_counter()
        task_name = str(self.task_def.get("name", "") or "Custom Task")
        logger.info(
            "Starting custom task '%s' (steps=%d, run_id=%s)",
            task_name,
            len(self._steps),
            self.ctx.run_id,
        )
        if not self._steps:
            self._finish_task(True, "Task has no steps.")
            return
        self._run_next()

    def _run_next(self) -> None:
        if self._index >= len(self._steps):
            self._finish_task(True, "")
            return
        step = self._steps[self._index]
        self._index += 1
        step_type = step["type"]
        logger.debug(
            "Custom task '%s' step %d/%d: type=%s",
            str(self.task_def.get("name", "") or "Custom Task"),
            self._index,
            len(self._steps),
            step_type,
        )

        try:
            if step_type == "delay":
                ms = int(step.get("ms", 0))
                if ms <= 0:
                    self._run_next()
                else:
                    QTimer.singleShot(ms, self._run_next)
                return

            if step_type in {"hide_window", "show_window", "toggle_window"}:
                self._exec_window_step(step_type, str(step.get("target", "main")))
                self._run_next()
                return

            if step_type == "change_capture_preset":
                self._exec_change_capture_preset(str(step.get("preset_id", "__cycle__")))
                self._run_next()
                return

            if step_type == "capture":
                self._exec_capture_step(str(step.get("source", "capture_window")))
                self._run_next()
                return

            if step_type == "copy_image":
                self._exec_copy_image()
                self._run_next()
                return

            if step_type == "save_image":
                self._exec_save_image(str(step.get("folder", "")))
                self._run_next()
                return

            if step_type == "ocr":
                self._exec_ocr_step(step)
                return

            if step_type == "translate":
                self._exec_translate_step(step)
                return

            if step_type == "show_lens":
                self._exec_show_lens()
                self._run_next()
                return

            if step_type == "copy_text":
                self._exec_copy_text(str(step.get("which", "translated")))
                self._run_next()
                return

            if step_type == "update_windows":
                self._exec_update_windows(step)
                self._run_next()
                return

            if step_type == "save_history":
                self._exec_save_history()
                self._run_next()
                return

            if step_type == "notify":
                self._exec_notify(step)
                self._run_next()
                return

            if step_type == "play_sound":
                self._exec_play_sound(step)
                self._run_next()
                return

            if step_type == "run_command":
                self._exec_run_command(step)
                return

            self._run_next()
        except Exception as exc:
            logger.exception("Custom task step %s failed: %s", step_type, exc)
            self._finish_task(False, str(exc))

    # ------------------------------------------------------------------
    # Step implementations
    # ------------------------------------------------------------------

    def _window_for_target(self, target: str) -> list[Any]:
        c = self.controller
        mapping = {
            "main": [c.main_window],
            "capture": [c.capture_window],
            "query": [c.query_window],
            "result": [c.result_window],
            "mask": [c.mask_window],
            "all": [c.main_window, c.capture_window, c.query_window, c.result_window],
        }
        return [w for w in mapping.get(target, []) if w is not None]

    def _exec_window_step(self, op: str, target: str) -> None:
        for win in self._window_for_target(target):
            if op == "hide_window":
                win.hide()
            elif op == "show_window":
                if hasattr(win, "show_and_raise"):
                    win.show_and_raise()
                else:
                    if hasattr(win, "refresh_appearance"):
                        win.refresh_appearance()
                    win.show()
                    win.raise_()
            elif op == "toggle_window":
                if win.isVisible() and not win.isMinimized():
                    win.hide()
                elif hasattr(win, "show_and_raise"):
                    win.show_and_raise()
                else:
                    if hasattr(win, "refresh_appearance"):
                        win.refresh_appearance()
                    win.show()
                    win.raise_()

    def _exec_change_capture_preset(self, preset_id: str) -> None:
        from screen_translate.config.capture_presets import load_capture_presets

        cap_win = getattr(self.controller, "capture_window", None)
        if cap_win is None:
            return
        target_id = str(preset_id or "__cycle__").strip()
        if target_id == "__cycle__":
            if hasattr(cap_win, "cycle_next_preset"):
                cap_win.cycle_next_preset(trigger_capture=False)
            return
        settings = getattr(self.controller, "settings", None)
        if settings is None:
            return
        preset = next((p for p in load_capture_presets(settings) if p.id == target_id), None)
        if preset is not None and hasattr(cap_win, "apply_capture_preset"):
            cap_win.apply_capture_preset(preset, trigger_capture=False, preserve_focus=True)

    def _exec_capture_step(self, source: str) -> None:
        from screen_translate.ui.screen_capture import capture_rect_image, virtual_desktop_geometry

        if source == "use_existing" and self.ctx.image is not None:
            return

        c = self.controller
        was_cap_visible = False
        rect: QRect | None = None
        from_cap_win = False

        if source == "capture_window" and c.capture_window is not None:
            cw = c.capture_window
            was_cap_visible = cw.isVisible()
            mode = str(c.settings.get("capture_mode", "Floating Window"))
            if mode == "Virtual Overlay" and c.get_capture_region() is not None:
                rect = c.get_capture_region()
            else:
                top_left = cw.mapToGlobal(QPoint(0, 0))
                geo = cw.geometry()
                rect = QRect(top_left.x(), top_left.y(), geo.width(), geo.height())
            if was_cap_visible:
                cw.hide()
                QApplication.processEvents()
            from_cap_win = True
        elif source == "saved_region":
            rect = c.get_capture_region()
        elif source == "all_monitors":
            rect = virtual_desktop_geometry()
        else:
            screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            if screen is not None:
                rect = screen.geometry()

        if rect is None or rect.isEmpty():
            if was_cap_visible and c.capture_window is not None:
                c.capture_window.show()
            return

        screen = QApplication.screenAt(rect.center()) or QApplication.primaryScreen()
        img = capture_rect_image(
            rect,
            screen,
            keep_full_image=bool(c.settings.get("keep_image", False)),
            backend=str(c.settings.get("capture_backend", "Auto")),
            run_id=self.ctx.run_id,
        )
        if was_cap_visible and c.capture_window is not None:
            c.capture_window.show()
            c.capture_window.raise_()
        if img is not None:
            self.ctx.image = img
            self.ctx.anchor_rect = QRect(rect)
            self.ctx.from_capture_window = from_cap_win

    def _exec_copy_image(self) -> None:
        if self.ctx.image is None:
            return
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return
        rgb = self.ctx.image.convert("RGB")
        data = rgb.tobytes("raw", "RGB")
        qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
        clipboard.setImage(qimg.copy())

    def _exec_save_image(self, folder: str) -> None:
        if self.ctx.image is None:
            return
        from screen_translate.ui.screen_capture import capture_filename, captured_dir

        target_dir = Path(folder).expanduser() if folder else captured_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / capture_filename(prefix="custom_task")
        self.ctx.image.convert("RGB").save(out_path)
        self.ctx.saved_image_path = str(out_path)

    def _exec_ocr_step(self, step: dict[str, Any]) -> None:
        if self.ctx.image is None:
            self._run_next()
            return

        c = self.controller
        tctx = self.ctx.task_context
        tctx_ocr = (
            str(tctx.get("ocr_engine", "")).strip()
            if tctx and tctx.get("override_languages")
            else ""
        )
        tctx_src = (
            str(tctx.get("source_lang", "")).strip()
            if tctx and tctx.get("override_languages")
            else ""
        )
        engine = str(step.get("engine", "")).strip() or tctx_ocr or c.active_ocr_backend_name()
        source_lang = str(step.get("source_lang", "")).strip() or tctx_src or str(c.settings.get("sourceLang", "auto"))
        use_lens = bool(step.get("lens", False))
        backend_name = c.active_backend_name()
        normalized = c.normalize_backend_language_code(backend_name, source_lang)
        overrides = c.backend_ocr_overrides(backend_name, engine)
        if source_lang in overrides:
            overrides[normalized] = overrides[source_lang]

        self.ctx.ocr_engine_used = engine
        self.ctx.source_lang_used = source_lang

        def _work() -> tuple[str, list[OCRTextBlock]]:
            return c.ocr.run_sync_ocr(
                self.ctx.image,
                normalized,
                overrides,
                self.ctx.run_id,
                ocr_engine=engine,
                lens=use_lens,
            )

        worker = _FuncRunnable(_work)
        self._active_workers.append(worker)

        def _on_done(payload: object) -> None:
            if isinstance(payload, tuple) and len(payload) == 2:
                text, blocks = payload
                self.ctx.ocr_text = str(text or "")
                self.ctx.ocr_blocks = list(blocks) if isinstance(blocks, list) else []
            self._run_next()

        def _on_fail(err: str) -> None:
            self._finish_task(False, f"OCR failed: {err}")

        worker.signals.done.connect(_on_done)
        worker.signals.failed.connect(_on_fail)
        QThreadPool.globalInstance().start(worker)

    def _exec_translate_step(self, step: dict[str, Any]) -> None:
        c = self.controller
        tctx = self.ctx.task_context
        tctx_eng = (
            str(tctx.get("translation_engine", "")).strip()
            if tctx and tctx.get("override_languages")
            else ""
        )
        tctx_src = (
            str(tctx.get("source_lang", "")).strip()
            if tctx and tctx.get("override_languages")
            else ""
        )
        tctx_tgt = (
            str(tctx.get("target_lang", "")).strip()
            if tctx and tctx.get("override_languages")
            else ""
        )
        backend_name = str(step.get("engine", "")).strip() or tctx_eng or c.active_backend_name()
        backend = c._backends.get(backend_name)
        if backend is None:
            self._run_next()
            return
        source_lang = (
            str(step.get("source_lang", "")).strip()
            or tctx_src
            or self.ctx.source_lang_used
            or str(c.settings.get("sourceLang", "auto"))
        )
        target_lang = str(step.get("target_lang", "")).strip() or tctx_tgt or str(c.settings.get("targetLang", "en"))
        self.ctx.translation_engine_used = backend_name
        self.ctx.source_lang_used = source_lang
        self.ctx.target_lang_used = target_lang

        if not self.ctx.ocr_blocks and not self.ctx.ocr_text.strip():
            self._run_next()
            return

        def _work() -> tuple[str, list[tuple[OCRTextBlock, str]]]:
            started = time.perf_counter()
            if self.ctx.ocr_blocks:
                logger.info(
                    "Translating custom task blocks: backend=%s languages=%s->%s blocks=%d",
                    backend_name,
                    source_lang,
                    target_lang,
                    len(self.ctx.ocr_blocks),
                )
                pairs: list[tuple[OCRTextBlock, str]] = []
                for blk in self.ctx.ocr_blocks:
                    tr = backend.translate(blk.text, source_lang, target_lang) if blk.text.strip() else ""
                    pairs.append((blk, str(tr or "").strip()))
                joined = "\n".join(t for _b, t in pairs if t).strip()
                logger.info(
                    "Custom task block translation completed: backend=%s languages=%s->%s blocks=%d output_chars=%d elapsed=%.0fms",
                    backend_name,
                    source_lang,
                    target_lang,
                    len(pairs),
                    len(joined),
                    (time.perf_counter() - started) * 1000.0,
                )
                return joined, pairs
            logger.info(
                "Translating custom task text: backend=%s languages=%s->%s chars=%d",
                backend_name,
                source_lang,
                target_lang,
                len(self.ctx.ocr_text),
            )
            tr_text = backend.translate(self.ctx.ocr_text, source_lang, target_lang)
            cleaned_tr = str(tr_text or "").strip()
            logger.info(
                "Custom task text translation completed: backend=%s languages=%s->%s output_chars=%d elapsed=%.0fms",
                backend_name,
                source_lang,
                target_lang,
                len(cleaned_tr),
                (time.perf_counter() - started) * 1000.0,
            )
            return cleaned_tr, []

        worker = _FuncRunnable(_work)
        self._active_workers.append(worker)

        def _on_done(payload: object) -> None:
            if isinstance(payload, tuple) and len(payload) == 2:
                text, pairs = payload
                self.ctx.translated_text = str(text or "")
                self.ctx.translated_pairs = list(pairs) if isinstance(pairs, list) else []
                if self.ctx.translated_text:
                    c._last_translated_text = self.ctx.translated_text
            self._run_next()

        def _on_fail(err: str) -> None:
            self._finish_task(False, f"Translation failed: {err}")

        worker.signals.done.connect(_on_done)
        worker.signals.failed.connect(_on_fail)
        QThreadPool.globalInstance().start(worker)

    def _exec_show_lens(self) -> None:
        if self.ctx.image is None:
            return
        pairs = self.ctx.translated_pairs or [(b, b.text) for b in self.ctx.ocr_blocks]
        if not pairs and self.ctx.translated_text:
            h, w = getattr(self.ctx.image, "height", 100), getattr(self.ctx.image, "width", 200)
            pairs = [(OCRTextBlock(x=4, y=4, width=max(20, w - 8), height=max(20, h - 8), text=self.ctx.ocr_text), self.ctx.translated_text)]
        self.controller._pending_lens_rect = self.ctx.anchor_rect
        self.controller._pending_lens_in_capture_window = self.ctx.from_capture_window
        self.controller._show_lens_overlay(
            self.ctx.image,
            pairs,
            self.ctx.ocr_text,
            self.ctx.translated_text,
        )

    def _exec_copy_text(self, which: str) -> None:
        if which == "ocr":
            text = self.ctx.ocr_text.strip()
        elif which == "both":
            parts = [p for p in (self.ctx.ocr_text.strip(), self.ctx.translated_text.strip()) if p]
            text = "\n\n".join(parts)
        else:
            text = self.ctx.translated_text.strip() or self.ctx.ocr_text.strip()
        if text:
            pyperclip.copy(text)

    def _exec_update_windows(self, step: dict[str, Any]) -> None:
        c = self.controller
        if step.get("update_main", True) and c.main_window is not None:
            if self.ctx.ocr_text:
                c.main_window.tb_query.setPlainText(self.ctx.ocr_text)
            if self.ctx.translated_text:
                c.main_window.tb_result.setPlainText(self.ctx.translated_text)
        if step.get("update_query", True) and c.query_window is not None and self.ctx.ocr_text:
            c.query_window.set_text(self.ctx.ocr_text)
        if step.get("update_result", True) and c.result_window is not None and self.ctx.translated_text:
            c.result_window.set_text(self.ctx.translated_text)

    def _exec_save_history(self) -> None:
        if not self.ctx.ocr_text.strip() and not self.ctx.translated_text.strip():
            return
        append_history(
            {
                "from": self.ctx.source_lang_used or str(self.controller.settings.get("sourceLang", "auto")),
                "to": self.ctx.target_lang_used or str(self.controller.settings.get("targetLang", "en")),
                "query": self.ctx.ocr_text,
                "result": self.ctx.translated_text,
                "engine": self.ctx.translation_engine_used or self.controller.active_backend_name(),
                "ocr_run_id": self.ctx.run_id,
                "ocr_image_tags": [],
                "ocr_image_paths": [self.ctx.saved_image_path] if self.ctx.saved_image_path else [],
            }
        )
        if self.controller.history_window is not None:
            self.controller.history_window._load()

    def _format_template(self, template: str) -> str:
        return (
            template.replace("{ocr}", self.ctx.ocr_text)
            .replace("{translated}", self.ctx.translated_text)
            .replace("{image}", self.ctx.saved_image_path)
        )

    def _exec_notify(self, step: dict[str, Any]) -> None:
        title = self._format_template(str(step.get("title", "Task Complete")))
        message = self._format_template(str(step.get("message", ""))) or "Custom task completed."
        if self.controller.main_window is not None and self.controller.main_window.isVisible():
            from qfluentwidgets import InfoBar, InfoBarPosition

            InfoBar.success(
                title,
                message[:200],
                parent=self.controller.main_window,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2800,
            )

    def _exec_play_sound(self, step: dict[str, Any]) -> None:
        settings = getattr(self.controller, "settings", None)
        explicit = str(step.get("sound", "") or "").strip()
        if explicit:
            try:
                vol = int(settings.get("sound_feedback_volume", 80)) if settings is not None else 80
            except Exception:
                vol = 80
            play_sound_preview(explicit, vol, fallback_sound_id="custom_task")
        else:
            play_action_sound(
                settings,
                "custom_task",
                task_context=self._effective_sound_context(),
            )

    def _exec_run_command(self, step: dict[str, Any]) -> None:
        raw_cmd = str(step.get("command", "")).strip()
        if not raw_cmd:
            self._run_next()
            return
        formatted = self._format_template(raw_cmd)

        def _work() -> None:
            args = shlex.split(formatted, posix=False)
            if args:
                subprocess.run(args, check=False, capture_output=True, timeout=30)

        worker = _FuncRunnable(_work)
        self._active_workers.append(worker)
        worker.signals.done.connect(lambda _res: self._run_next())
        worker.signals.failed.connect(lambda _err: self._run_next())
        QThreadPool.globalInstance().start(worker)
