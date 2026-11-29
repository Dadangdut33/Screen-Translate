# INSTALL.md

## Installation

### Requirements

- Python 3.12 or newer
- One configured capture engine: Tesseract, PaddleOCR, EasyOCR, or an image-capable LLM endpoint. Typed translation works without OCR.
- Python 3.13 is recommended for native wheel availability; packaged executables include Python.

### GitHub release, pipx, and uvx installation

See the [README release instructions](readme.md#github-releases) for executable archives,
[pipx wheel URLs](readme.md#pipx-from-a-release), and [uvx wheel URLs](readme.md#uvx-from-a-release).
Choose assets from an actual 3.x release. Older 2.x releases use the previous app and do not include the new OCR settings.
The commands below install from a **cloned checkout**.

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

Tesseract is optional if you choose a neural engine or LLM vision.

In the **OCR setup** window or **Settings → OCR → Tesseract**, you can set it up directly from the app:

1. Choose **Version** (`Latest` by default; on Windows, **Check for updates** also lists release tags from `UB-Mannheim/tesseract`) and click **Install Tesseract** to install or update using your OS package manager (`winget` on Windows for the system default or the UB-Mannheim installer staged and relocated as a portable runtime when a custom **Runtime / install folder** or pinned version is set, Homebrew on macOS, or `pkexec` + `apt-get`/`dnf`/`pacman`/`zypper`/`apk` on Linux). Use **Check for updates** to compare your installed version with the latest release, open the runtime folder, or remove it with **Uninstall Tesseract**.
2. Choose a language (or check **Download all languages**) and click **Download language pack** to download `.traineddata` files from `tessdata_fast` into your configured **Language packs folder** (`ocr/tessdata` by default). You can open, change, or delete downloaded packs at any time.
3. Alternatively, click **Show alternative manual setup** to view manual commands, open the installation guide, or browse to an existing `tesseract` executable, then click **Refresh OCR status**.

**Manual commands:**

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

### Neural OCR runtimes and models

The app manages **PaddleOCR 3.7.0 / PaddlePaddle 3.3.1** and **EasyOCR 1.7.2** in
separate environments to avoid conflicts between their native dependencies and Qt/OpenCV in the app.
They are optional downloads, not pip extras. Use the separate **OCR setup** window or **Settings → OCR**:

1. Open PaddleOCR or EasyOCR, choose **Version** (`Latest` by default, or pick a specific release after clicking **Check for updates**), and click **Install / repair runtime**. If uv is missing, setup asks to install it
   in Screen Translate's writable data directory. Choose **Install and continue** to approve the download.
   You can also change or open the **Runtime directory**, check for PyPI updates, or remove the isolated environment with **Uninstall runtime**.
2. Choose the language for Auto and downloads (or check **Download all languages**). Keep Device on **cpu**.
3. Download models into the configured **Model directory** (which can be opened or moved). Only a successfully loaded model is marked ready.
4. Select the engine in the main window. The settings and override tabs remain accessible even before installation.

Onboarding opens automatically the first time the main window is shown. It is an
independent, non-modal window with its own setup controls. **Finish** selects a ready
engine and saves completion; **Use text translation only** also saves completion.
Closing it without finishing keeps onboarding pending for the next launch. Reopen
it later with the gear icon beside the main window's OCR chooser.

uv provisions Python 3.13 for these environments. The app first looks for its private copy, then for uv on `PATH`.
The private copy lives in the platformdirs app data directory at `ocr/tools/uv`, not beside the executable in a potentially
protected installation folder. Setup shows its full destination before asking for approval. It uses
[Astral's OS-specific unmanaged installer](https://docs.astral.sh/uv/reference/installer/#unmanaged-installations)
on Windows, macOS, and Linux to select the correct CPU architecture. It does not modify your system PATH or shell profiles,
does not require admin access, and continues OCR setup immediately. Windows needs PowerShell; macOS/Linux need a POSIX shell.
Access to `astral.sh`, GitHub, Python downloads, and package indexes is required. Failed or cancelled uv setup can be retried.
You can also [install uv manually](https://docs.astral.sh/uv/getting-started/installation/).
Framework wheel support still depends on OS and architecture;
the setup tab reports installation errors. Do not install Paddle/Torch into the
main application environment to fix a managed-runtime error.

Paddle uses explicitly selected PP-OCRv5 models; **mobile/server** changes the
detector size and the shared Chinese/Japanese recognizer. Other language groups
use their dedicated mobile recognizers. CPU threads, maximum image size, confidence,
rotation, model directory, language, and device are saved separately for each engine.
Capture only uses downloaded models. Runtime setup and model preparation use the network;
Cancel terminates the worker, and failed or partial downloads stay unavailable.

Managed runtimes live under the platformdirs application data directory at
`ocr/runtimes/<engine>-<version>`. Models live at `ocr/models/<engine>` by default.
The settings tab displays the full model path and provides **Open model folder**,
**Refresh**, **Download / validate models**, and **Delete downloaded models**.
A custom model directory is a parent directory; the app creates its own engine
subdirectory there. Deleting models does not uninstall the runtime or change other engines.

**GPU use is optional and requires manual framework setup.** Paddle's managed runtime
uses CPU PaddlePaddle. A compatible GPU framework must be installed into that engine's
managed environment according to [PaddlePaddle's installation guide](https://www.paddlepaddle.org.cn/en/install/quick)
or [PyTorch's installation guide](https://pytorch.org/get-started/locally/).
After choosing the device, use **Download / validate models** to validate loading on it
before capture is enabled. CPU is the supported starting point for the automated setup.

Language identifiers follow the upstream [PaddleOCR pipeline documentation](https://www.paddleocr.ai/main/en/version3.x/pipeline_usage/OCR.html)
and [EasyOCR language catalog](https://github.com/JaidedAI/EasyOCR/blob/v1.7.2/easyocr/config.py).
Source **Auto** uses the neural engine's configured language. Explicit source languages
and **OCR Key Override** mappings must point to a supported, downloaded model key.
Existing Tesseract override settings are preserved independently.

If an engine stays unavailable, check its setup status, configured language and model
directory, then refresh. Missing runtime imports need **Install / repair runtime**;
missing models need **Download / validate models**. If validation reports damaged files,
use **Delete downloaded models** and download again; this removes all models for that engine in the selected directory.
Larger models or slower machines may need a higher **Neural OCR timeout**. Typed translation remains available.

### LLM vision setup

LLM vision requires no OCR runtime or language packs. In **Settings → OCR → LLM vision**, configure a Chat Completions
endpoint that accepts `image_url` content with base64 PNG data. OpenRouter and compatible local/hosted connectors are supported;
the selected model and the connector must both accept images. Text-only models and Responses-only endpoints will not work.
The connection can be copied from existing translation settings; its model, prompt, timeout, and resize limit are independent.
Translation proxy settings apply (the first configured proxy for each scheme is used).

Click **Test image connection** to send a generated sample and verify image reading before enabling capture. Only the tested
configuration is marked ready; changing it requires another test. No automatic network request is made at startup.
Select LLM vision in the OCR chooser and choose your source/target languages in the main window. Screenshots go directly
to this endpoint for translation, including when the text translation provider is None. No local model is downloaded by this mode;
run/download models using your local server, or use your hosted provider's model ID.

Hosted endpoints receive screenshots and may charge for tests and captures. Image resizing and requests run off the UI thread.
Cancel discards an in-flight result once the request returns or its configured timeout expires. If a request fails, check the
endpoint, image model, credentials, and timeout, then test again. Model accuracy and language coverage depend on your chosen model.
See the [image input protocol](https://openrouter.ai/docs/guides/overview/multimodal/image-understanding).

---

### Silent startup (run minimised to tray)

```bash
screen-translate -s
```

Useful for adding to login/startup scripts.

---

### Global Shortcuts & IPC CLI (`--action`)

Screen Translate uses `pynput` for cross-OS global hotkeys on **Windows**, **macOS** (requires Accessibility permission in **System Settings → Privacy & Security → Accessibility**), and **Linux X11** (without root).
On **Linux Wayland**, compositors restrict global hotkeys; bind a custom desktop shortcut (GNOME, KDE, Hyprland, Sway) to Screen Translate's IPC CLI instead:

```bash
screen-translate --action snip             # Open area snip with ShareX-style action menu
screen-translate --action snip-translate   # Snip and translate directly
screen-translate --action snip-lens        # Snip and overlay translated text over the image (Lens)
screen-translate --action snip-ocr         # Snip and copy recognized text without translating
screen-translate --action capture          # Trigger Capture Window
screen-translate --action capture-lens     # Trigger Capture Window with Lens overlay
screen-translate --action translate --text "Hello" --target ja
screen-translate --action show             # Show main window (also: hide, toggle, status, quit)
```

If Screen Translate is not already running when an action command is invoked, it automatically starts silently in the system tray and runs the requested action once ready.
Customize shortcuts in **Settings → Hotkeys** or from **Customize shortcuts & OS guide** in onboarding.

