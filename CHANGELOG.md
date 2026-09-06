# Changelog

All notable changes to **Screen Translate** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added

- OpenAI-compatible translation provider for local LLM servers and hosted connectors, with a configurable API base URL, model ID, optional bearer key, timeout, prompt templates, and translation proxy support.
- **PyQt6 UI** - Complete migration from `tkinter` to PyQt6.
  - `MainWindow` with menubar, toolbar, system tray icon, and split query/result editor.
  - `CaptureWindow` - frameless, draggable, resizable transparent overlay for continuous capture.
  - `SnipOverlay` - per-monitor full-screen overlay with rubber-band selection (multi-monitor, Task 3).
  - `DetachedWindow` - floating query and result labels with drag, opacity, and colour settings.
  - `MaskWindow` - solid-colour overlay with colour picker.
  - `HistoryWindow` - searchable/filterable translation history table.
  - `LogWindow` - live Python logging viewer with level selection.
  - `SettingsDialog` - 5-tab settings editor; every change auto-saved (no Save button, Task 4).
  - `AboutDialog` - version and links.
- **Multi-monitor support** (Task 3) - one `SnipOverlay` per connected monitor, coordinated by `AppController`.
- **Auto-save settings** (Task 4) - `SettingsManager` wraps `QSettings` (INI format); every widget write is immediately persisted.
- **Pluggable OCR backend** (Task 5) - `OCRBackend` ABC; `TesseractOCRBackend` with Pillow preprocessing (grayscale, autocontrast, sharpen). Per-platform install instructions on Tesseract not found.
- **Pluggable translation backends** (Task 6):
  - `GoogleTranslateBackend`, `MyMemoryBackend`, `DeepLFreeBackend`, `PonsBackend`, `LibreTranslateBackend` - all via `deep_translator`.
  - `ArgosTranslateBackend` - optional offline neural backend (`pip install screen-translate[argos]`).
  - `DeepLOfficialBackend` - optional official DeepL API backend (`pip install screen-translate[deepl]`).
- **`AppController`** - central `QObject` replacing the global `gClass`/`fJson` pattern. Uses `QThreadPool` for async OCR and translation workers.
- **GitHub Actions CI** (Task 7) - `build.yml` with Ubuntu/Windows/macOS matrix, system Tesseract install, `ruff` + `mypy` checks, `pytest`, PyInstaller single-file build, artifact upload, GitHub Release on tag push.
- **Semantic versioning** (Task 8) - version in `pyproject.toml`; exposed via `importlib.metadata`; shown in title bar and About dialog.
- **`pipx` installability** (Task 9) - `[project.scripts]` entry point; assets loaded via `importlib.resources`; `INSTALL.md` covering `pipx install`, editable install, silent start.
- **`pyproject.toml`** - replaces `requirements.txt`, `setup.py`, `build_cx.py`, `build_pyinstaller.py`.
- **`logging_setup.py`** - centralised logging with optional file output via `platformdirs`.
- **`core/history.py`** - JSON history persistence using `platformdirs` user data directory.
- **`INSTALL.md`** - install, extras, Tesseract setup, and silent startup documentation.
- **`-s` flag** - silent startup (main window hidden, runs in system tray only).

### Changed

- Translation history stored in the `platformdirs` user data directory (previously `user/` subdirectory relative to the install path).
- Settings stored as an INI file (previously `user/settings.json`).
- Captured images stored in the `platformdirs` user data directory.
- Tesseract preprocessing simplified to Pillow-based pipeline (previously `opencv-contrib-python`).

### Removed

- `tkinter` - replaced entirely by PyQt6.
- `pystray` - replaced by `QSystemTrayIcon`.
- `opencv-contrib-python` / `cv2` - removed; Pillow preprocessing is sufficient.
- `pyautogui` - replaced by `QScreen.grabWindow`.
- `screeninfo` - replaced by `QApplication.screens()`.
- `playwright` / `deepl-cli` / `Deepl_Scraper.py` - replaced by the official `deepl-python` package (optional).
- `notify-py` - replaced by `QSystemTrayIcon.showMessage`.
- `simpleaudio` - removed (notification sound); Qt message boxes are sufficient.
- `tksheet` - no equivalent needed; history uses `QTableWidget`.
- `darkdetect` - removed; Qt uses the system theme automatically.
- `requirements.txt`, `build_cx.py`, `build_pyinstaller.py` - superseded by `pyproject.toml` and GitHub Actions.
- Global state (`gClass`, `fJson`, `Globals.py`) - replaced by `AppController` with Qt signals/slots.

---

## [2.x] - Previous releases

See [GitHub releases](https://github.com/Dadangdut33/Screen-Translate/releases)
for the previous tkinter-based version history.
