# INSTALL.md

## Installation

### Requirements

- Python 3.12 or newer
- [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) installed and on `PATH`

---

### pipx install (recommended)

```bash
pipx install .
screen-translate
```

### pipx editable install (for development)

```bash
pipx install --editable .
screen-translate
```

### Uninstall

```bash
pipx uninstall screen-translate
```

---

### pip install (standard)

```bash
pip install .
screen-translate
```

### pip editable install

```bash
python -m pip install -e .
python -m pip install --group dev
screen-translate
```

---

### Development with uv (recommended)

From the cloned repository:

```bash
uv sync --locked
uv run screen-translate
uv run pytest
```

`uv` manages `.venv` and uses `.python-version`; manual activation is unnecessary.
Python 3.12+ is declared supported; the repository currently selects Python 3.13.
Native dependency wheels can restrict which OS, architecture, and Python combinations install successfully.

The `dev` dependency group contains pytest, PyInstaller, Ruff, and mypy. The pip
`--group dev` command requires pip 25.1 or newer and runs from the repository root.
Argos Translate and DeepL are included in the standard installation; no extras
are defined. Argos language models must be downloaded separately through the app,
and the official DeepL backend requires an API key configured in Settings.

For a runtime-only environment:

```bash
uv sync --locked --no-dev
uv run --no-dev screen-translate
```

---

### Tesseract installation

**Windows** (winget):
```powershell
winget install UB-Mannheim.TesseractOCR
```

**macOS** (Homebrew):
```bash
brew install tesseract tesseract-lang
```

**Linux** (apt):
```bash
sudo apt install tesseract-ocr tesseract-ocr-all
```

---

### Silent startup (run minimised to tray)

```bash
screen-translate -s
```

Useful for adding to login/startup scripts.
