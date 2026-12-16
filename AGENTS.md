# Project guidance

## Purpose and stack

Screen Translate is a desktop screen OCR and translation app. Prioritize easy
installation and consistent behavior on Windows, macOS, Linux X11, and Wayland.
Use Python 3.12-compatible code, PyQt6, and `pyqt6-fluent-widgets` (imported as
`qfluentwidgets`). Follow existing Fluent widgets, theme helpers, and QSS styles.
Do not mix PySide, PyQt5, or another GUI framework into the app.

## Repository map

- `screen_translate/__main__.py`: application startup, tray, and IPC wiring.
- `screen_translate/ui/controller.py`: coordinates capture, OCR, and translation.
- `screen_translate/ui/pages/`: main window, pages, and settings sections.
- `screen_translate/ui/widgets/`, `windows/`, `overlays/`: reusable UI and capture windows.
- `screen_translate/ui/screen_capture.py`: platform-specific screenshot backends.
- `screen_translate/ui/theme/` and `ui/qss/`: themes and packaged styles.
- `screen_translate/core/ocr/`: OCR interface, Tesseract, and language compatibility.
- `screen_translate/core/translation/`: translation interfaces and provider adapters.
- `screen_translate/config/settings.py`: defaults and persistent QSettings.
- `screen_translate/core/history.py` and `ocr_images.py`: persisted history and images.
- `tests/`: pytest suite, with provider and OCR behavior mocked where practical.
- `pyproject.toml` and `uv.lock`: dependency declarations and reproducible resolution.
- `readme.md`: installation, platform requirements, and usage.

## Commands

Run from the repository root. Prefer uv; it manages `.venv` without activation.

```bash
uv sync --locked
uv run screen-translate
uv run pytest
uv run ruff check screen_translate/
uv run mypy screen_translate/
uv build
```

The `dev` dependency group supplies pytest, PyInstaller, Ruff, and mypy. It is
not a `[dev]` extra. For dependency upgrades, verify stable releases and Python
compatibility, edit `pyproject.toml`, run `uv lock --upgrade`, then sync and test.
Do not hand-edit `uv.lock`. Declare packages imported directly as direct dependencies.
Preserve Python 3.12 compatibility unless a task explicitly changes support.

## Implementation expectations

- Keep OCR, network calls, model downloads, and other slow operations off the GUI
  thread. Follow the existing QRunnable/QThreadPool and signal patterns; manipulate
  widgets only on the GUI thread and create QApplication before widgets.
- Keep providers behind the existing OCR and translation interfaces. Handle missing
  executables, credentials, language models, and unavailable services gracefully.
- Use platformdirs/pathlib for writable data. Keep packaged assets and QSS working
  from installed wheels and frozen builds; avoid checkout-relative assumptions.
- Preserve existing settings keys and stored history formats, or provide migration.
- Guard OS-specific imports and subprocesses. Account for macOS capture permissions
  and Wayland capture/position/hotkey restrictions; preserve IPC alternatives.
- Never log credentials, translated user content, or captured images unnecessarily.
  Tests should use temporary storage and mocked services rather than real API keys,
  user settings, screenshots, or model downloads.
- Use type annotations and the existing Ruff configuration (120-character lines).
  Avoid unrelated formatting or cleanup when making focused changes.

### Fluent UI icons and scroll backgrounds

- Always use `load_primary_qta_icon(...)` (never `load_qta_icon(...)`) for icons on
  `PrimaryPushButton` and `PrimaryToolButton`.
- Always bind `ToggleToolButton` and `TogglePushButton` icons with
  `bind_toggle_qta_icon(...)` so checked accent buttons use a dark icon in dark mode
  and a light icon in light mode.
- Always configure `SmoothScrollArea` with `enableTransparentBackground()`,
  `QFrame.Shape.NoFrame`, and a transparent child container widget so pages match the
  Fluent surface without opaque default Qt grey/black boxes.
- Use closeable Fluent `InfoBar` banners for transient notifications rather than raw
  static labels, and build settings views with `SettingsCardGroup`,
  `WidgetSettingCard`, and `make_switch_setting_card`.

## Verification and handoff

Conserve quota and run checks proportionally to the risk of the change:
- Skip running tests for small, low-risk, or cosmetic changes (wording/copy updates,
  minor UI layout or styling tweaks, documentation edits, or simple config changes)
  unless the user explicitly asks for tests.
- When tests are warranted (core logic, data or storage formats, worker/IPC
  protocols, bug fixes with regression risk, or dependency/packaging changes), run
  only the narrowest targeted test file or `-k` filter rather than the full suite.
- Reserve full `uv run pytest` runs for broad refactors, release prep, or explicit
  user requests.

Run relevant tests and a package build for dependency or packaging changes. For UI
changes, smoke-test affected widgets and both themes where a display is available.
An offscreen import/widget check does not validate actual desktop capture or tray
behavior. Report honestly which checks were run (and which were skipped), which
OS/Python combination was tested, and any checks that fail; do not claim
cross-platform runtime validation from dependency resolution alone.
Lint/type checks may expose existing upgrade debt; distinguish it from regressions.
Review `git diff` and preserve unrelated user changes. Do not hand-maintain generated
`*.egg-info`, build outputs, caches, or lockfile contents. Keep installation docs
aligned with actual dependency groups, entry points, and external requirements.

## Changelog style

When writing or polishing release notes in `screen_translate/assets/Changelog.txt`:
- Keep bullets concise, high-level, and end-user-focused rather than listing every
  small sub-option, button, minor layout move, or filename template (e.g., summarize
  as "improved logging system" rather than enumerating each logging control).
- Use plain user-facing terms instead of internal implementation jargon or class
  names (e.g., "auto language detection" rather than "offline script-based language
  detection").
- Omit fixes for intermediate bugs introduced while building new features in the
  same unreleased cycle; only call out fixes for issues present in prior releases.
- Skip minor expected UX polish inside a larger feature bullet unless it is a
  notable standalone change.

## Agent entry points

This file is the shared source of project guidance for Codex and other agents.
`CLAUDE.md` and `GEMINI.md` import it; update shared guidance here rather than
duplicating it in each tool's file.
