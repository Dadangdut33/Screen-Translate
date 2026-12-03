<!-- markdownlint-disable MD029 MD041 MD036 MD056 MD033 -->

<p align="center">
    <img src="https://raw.github.com/Dadangdut33/Screen-Translate/main/assets/logo.png" width="250px" alt="Screen Translate Logo">
</p>

<h1 align="center"> Screen Translate - An Easy to Use OCR Translator </h1>
<p align="center">
    <a href="https://github.com/Dadangdut33/Screen-Translate/issues"><img alt="GitHub issues" src="https://img.shields.io/github/issues/Dadangdut33/Screen-Translate"></a>
    <a href="https://github.com/Dadangdut33/Screen-Translate/pulls"><img alt="GitHub pull requests" src="https://img.shields.io/github/issues-pr/Dadangdut33/Screen-Translate"></a>
    <a href="https://github.com/Dadangdut33/Screen-Translate/releases/latest"><img alt="GitHub release (latest SemVer)" src="https://img.shields.io/github/v/release/Dadangdut33/Screen-Translate"></a>
    <a href="https://github.com/Dadangdut33/Screen-Translate/actions/workflows/build.yml"><img alt="Build Status" src="https://github.com/Dadangdut33/Screen-Translate/actions/workflows/build.yml/badge.svg"></a>
</p>

Screen Translate turns screen captures into translated text using **Tesseract, PaddleOCR, EasyOCR, or Unlimited OCR** and a variety of translation providers. The desktop app uses **PyQt6** and Fluent Widgets, with OCR setup and recognition running in the background.

Also available to download at [sourceforge](https://sourceforge.net/projects/screen-translate/).

<p align="center">
    <a href="https://sourceforge.net/projects/screen-translate/"><img width="125px"alt="GitHub forks" src="https://sourceforge.net/cdn/syndication/badge_img/3437888/oss-rising-star-white?achievement=oss-rising-star"></a>
</p>

<h1>Jump to</h1>

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
  - [GitHub releases](#github-releases)
  - [pipx from a release](#pipx-from-a-release)
  - [uvx from a release](#uvx-from-a-release)
  - [Choose and set up OCR](#choose-and-set-up-ocr)
  - [OpenAI-compatible translation](#openai-compatible-translation)
  - [Capture Backends](#capture-backends)
  - [Network Notes](#network-notes)
  - [Wayland](#wayland)
  - [Tiling / Scrolling Compositors](#tiling--scrolling-compositors)
- [Development](#development)
- [Contributing](#contributing)
- [Attribution](#attribution)

---

# Features

- **Multi-Engine Translation**: 39 available translation engines with the help of [Translators](https://github.com/UlionTse/translators) library, Support for Argos Translate (Offline Neural), DeepL (Official API).
- **OpenAI-compatible translation**: Connect local LLM servers and hosted provider connectors using your own base URL, model ID, and optional API key.
- **Three OCR engines**: Tesseract, PaddleOCR and EasyOCR, with a workspace chooser, readiness checks, model management, and separate language overrides for each engine.
- **Multi-Monitor**: Multi monitor should now be supported.
- **Quick Snip Action Menu**: Selecting an area (`ctrl+alt+s`) shows a customizable quick toolbar with icons to choose **OCR and Translate**, **Overlay (Lens)**, **Grab Result**, **OCR Only**, **Copy Image**, or **Save Image…** (with customizable buttons, labels, icons, and workflow overrides).
- **Area Translate Overlay (Google Lens mode)**: Dedicated button and default shortcut (`ctrl+alt+t`) that translates detected text blocks and overlays them directly over the captured image. Also ships with a 1-click toggleable **VN Mode** (`space`, 500 ms delay) for Capture Window Lens overlay.
- **Quick Translate Selected Text**: Highlight text in any application and press `ctrl+alt+q` to open a sleek floating translation popup near your cursor (with engine switching, language swap, pin, copy, and open-in-main-window).
- **Customizable Task Workflows & IPC CLI**: Duplicate and edit hotkey tasks with custom icons, after-capture steps, window visibility flags, and language/engine overrides powered by `pynput` (Windows, macOS Accessibility, Linux X11), plus `screen-translate --action ...` (`snip-lens`, `snip`, `quick-translate`, `send-selection`, `capture-toggle`, `capture-lens`, `grab-result`, etc.) for Wayland compositors and scripts.
- **Continuous Capture**: Frameless overlay window designed to read continuously updating text zones.
- **Detached Result Windows**: Floating, frameless, opacity-adjustable query and result windows.
- **Linux support**: Wayland support with multiple capture backends (Qt, Spectacle, GNOME Shell, grim).

# Requirements

- **Python 3.12+** for source, pipx, or uvx installation; **Python 3.14 is recommended** for native dependency wheels. Packaged executables include Python.
- A desktop running Windows, macOS, or Linux with Qt support. Native dependency availability varies by CPU architecture.
- **One ready OCR engine** for capture. Tesseract is optional if you use PaddleOCR or EasyOCR. Typing or pasting text for translation requires no OCR.
- For managed neural OCR setup, install [uv](https://docs.astral.sh/uv/getting-started/installation/) and restart the app. Python 3.12 / 3.13 source or pipx installs can use a venv/pip fallback; packaged executables need uv.

# Installation

## GitHub releases

Open [GitHub Releases](https://github.com/Dadangdut33/Screen-Translate/releases) and read the notes for the version you want.
Download the executable archive matching your OS and architecture, extract it, and run `screen-translate.exe` on Windows,
`screen-translate.app` on macOS, or `screen-translate` on Linux. These packages include the app, but OCR engines and models still need the setup below.

The latest published release may still be the older **2.x tkinter app**. The instructions and OCR setup on this branch describe **3.x**;
use the source instructions under [Development](#development) until a 3.x release is published. Available assets, supported platforms, and installation details are listed on each release.

## pipx from a release

Install [pipx](https://pipx.pypa.io/) and Python 3.14. In a **3.x release's Assets**, copy the link to
`screen_translate-<VERSION>-py3-none-any.whl`. Replace `RELEASE_WHEEL_URL` below with that complete HTTPS link:

```bash
pipx install --python 3.14 "RELEASE_WHEEL_URL"
screen-translate
```

The link has the form
`https://github.com/Dadangdut33/Screen-Translate/releases/download/<TAG>/screen_translate-<VERSION>-py3-none-any.whl`.
Use the actual tag and asset filename; an executable archive is not a Python wheel.
To move to another release, run `pipx install --force --python 3.14 "NEW_RELEASE_WHEEL_URL"`.

## uvx from a release

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then use the same wheel asset link:

```bash
uvx --python 3.14 --from "RELEASE_WHEEL_URL" screen-translate
```

uv can download Python automatically. To install a persistent command instead:

```bash
uv tool install --python 3.14 "RELEASE_WHEEL_URL"
screen-translate
```

See the [uv tools guide](https://docs.astral.sh/uv/guides/tools/) for tool environments and upgrades.
For silent startup (system tray only), append `-s` to the app command:

```bash
screen-translate -s
```

## Choose and set up OCR

On first launch, a separate **OCR setup** window helps you choose and configure an engine.
Runtime installation, model downloads, and setup instructions stay in that window.
Click **Finish** when the selected engine is ready, or **Use text translation only** to finish without OCR.
The app remembers completion; closing setup without finishing leaves it pending for the next launch.
Tray-only startup defers onboarding until you open the main window.

You can reopen setup at any time using the **gear icon** beside the compact OCR chooser.
Capture availability details appear in tooltips, keeping the translation workspace free of setup text.

| Engine | Start here when… | Setup |
| --- | --- | --- |
| Tesseract | You want a lightweight option for clear printed text | Click **Install Tesseract** in setup and download any needed language packs, or use **Show alternative manual setup** |
| PaddleOCR | You want to try neural OCR for scene text or varied layouts | Install its runtime in Settings, then download language models; start with CPU and mobile models |
| EasyOCR | You want another neural option for supported scripts and scene text | Install its runtime in Settings, then download language models; start with CPU |
| LLM vision | You want a vision model to translate a screenshot directly | Configure an image-capable OpenRouter or OpenAI-compatible model and test the image connection |

Results depend on the image and language. Neural runtimes can take several minutes to install and use substantial disk space.
Tesseract, PaddleOCR, and EasyOCR run locally after setup. LLM vision sends screenshots to your configured endpoint;
hosted providers receive those images and may charge per request. Local vision servers can keep processing on your computer.

**Tesseract:**

1. In the separate setup window, choose **Tesseract** and click **Open setup**, or open **Settings → OCR → Tesseract**.
2. Choose **Version** (`Latest` by default) and click **Install Tesseract** to install or update directly from the app (`winget` / UB-Mannheim installer on Windows, Homebrew on macOS, or `pkexec` with your package manager on Linux). Use **Check for updates** to check newer releases, open or change **Runtime / install folder** (Windows), or remove it with **Uninstall Tesseract**.
3. Select a language (or check **Download all languages**) and click **Download language pack** to download `.traineddata` packs into your configured **Language packs folder** (`ocr/tessdata` by default). You can open or move this folder at any time.
4. Or click **Show alternative manual setup** to copy manual commands, browse to an existing `tesseract` executable, and click **Refresh OCR status**:

```powershell
# Windows
winget install UB-Mannheim.TesseractOCR
```

```bash
# macOS
brew install tesseract tesseract-lang
# Debian / Ubuntu
sudo apt install tesseract-ocr tesseract-ocr-all
```

On other distributions, use the corresponding Tesseract and language-data packages. On Windows, you can also run the
[Tesseract installer](https://github.com/UB-Mannheim/tesseract/wiki) manually and browse to `C:\Program Files\Tesseract-OCR\tesseract.exe`.

**PaddleOCR / EasyOCR:**

1. In the separate setup window, choose an engine and click **Open setup**, or use its tab in **Settings → OCR**.
   You can configure an engine before it is selectable.
2. Choose **Version** (`Latest` by default, or pick a specific version after **Check for updates**) and click **Install / repair runtime**. The app creates an isolated environment; these frameworks are not installed into the app's Python environment.
   If uv is missing, accept **Install and continue** to download a private copy into the app's data directory.
   This works with packaged executables too; no administrator access, PATH changes, or restart is needed.
3. Choose **Language for Auto / download** (or check **Download all languages**), optionally change or open the **Runtime directory** or **Model directory**, and leave **Device** on **cpu** initially.
4. Click **Download / validate models** and wait for completion. Progress and errors appear in the tab; **Cancel** stops the operation, and **Uninstall runtime** / **Delete downloaded models** can remove them later.
5. Click **Finish** in onboarding to select the ready engine, or select it from the main window's **OCR** chooser.
   Explicit source languages require their own downloaded models.

For neural OCR, **Auto uses your configured OCR language**; it does not automatically load models for every language.
Download each language you intend to use. **Settings → OCR Key Override** has separate tabs for Tesseract, PaddleOCR, and EasyOCR,
with independent mappings for each translation provider. Double-click an override cell to edit it; overrides take priority over automatic matching.

**LLM vision (direct image translation):**

1. Choose **LLM vision → Open setup**, or open **Settings → OCR → LLM vision**.
2. Enter an API base URL, optional API key, and an **image-capable model ID**. You can copy the connection from
   your OpenRouter or OpenAI-compatible translation settings, then change the model for vision.
3. Click **Test image connection**. It sends a generated sample, not a screen capture, and checks that the model can read it.
4. Finish setup or select **LLM vision** in the OCR chooser. Choose a target language in the main window and capture.

The screenshot is translated in one request. Results appear in the usual result area, floating result window, clipboard
(when enabled), and history. There is no separate source transcription, so the query area is cleared.
Typed text still uses the selected text translation provider; image translation also works when that provider is **None**.
The vision prompt, timeout, and maximum image size are configurable. Connection or prompt changes require another image test.
OCR language overrides do not apply to this mode. **Cancel** discards the result when the request returns or times out.

Only ready engines appear in the OCR chooser. Capture, snipping, hotkeys, and continuous capture wait until the selected engine
and source-language model are ready (or the vision connection has passed its image test). You can still type or paste text and translate. Use the refresh button after an external installation
or model change. See [INSTALL.md](INSTALL.md#neural-ocr-runtimes-and-models) for runtime locations, device requirements, and troubleshooting.

**Window size:** adjust **Settings → General → Initial main window size**. A remembered size takes precedence when
**Save main window size** is enabled. **Use initial size now** clears the remembered value and reapplies your chosen dimensions.

## OpenAI-compatible translation

1. Open **Settings → Translation → OpenAI-compatible**.
2. Enter your server's **Base URL**, including its API prefix (for example,
   `http://127.0.0.1:1234/v1` or `https://your-connector.example/api/v1`).
   A complete URL ending in `/chat/completions` is also accepted.
3. Enter the exact **Model ID** exposed by your server or connector. Set an **API key**
   if it requires bearer authentication; leave this blank for servers without authentication.
4. Select **OpenAI-compatible** in the main window's translation engine selector,
   choose the target language, and translate or capture text as usual.

The provider sends non-streaming [Chat Completions requests](https://developers.openai.com/api/reference/resources/chat).
The server must expose that API; endpoints that only implement Responses or a
provider-specific protocol require a compatible connector. A URL with no path uses
`/v1/chat/completions`; custom API prefixes are preserved.

Settings save automatically. You can adjust the request timeout and system/user
prompt templates using `{{source_language}}`, `{{target_language}}`, and `{{text}}`.
Clear the system template to omit the system message if your server requires that.
Language choices are available without network access; translation quality and
language support depend on your model. These settings are independent of OpenRouter.
Translation proxy settings also apply; add your local server host to **Proxy → NO_PROXY**
when it should bypass a configured proxy.

## Capture Backends

Screen Translate can use different screenshot backends depending on the operating system and desktop session.

- Windows:
  - Qt screen capture is the normal path.
  - No special backend selection is usually needed.
- macOS:
  - Qt screen capture is the normal path.
  - You may need to grant Screen Recording permission to your terminal or app bundle in System Settings.
- Linux:
  - X11: Qt screen capture usually works directly.
  - Wayland:
    - KDE Plasma: `Auto` prefers `Spectacle`
    - GNOME: `Auto` prefers `GNOME Shell`
    - wlroots compositors such as Sway / Hyprland / niri: `Auto` falls back to `grim`

Linux users can override the capture backend in `Settings -> Capture`:

- `Auto`
- `Spectacle`
- `GNOME Shell`
- `grim`

The `Capture mode for capture window` setting is Linux-focused and mainly exists to work around Wayland window-position restrictions. On Windows and macOS, the standard Qt capture path should usually be enough.

## Network Notes

> [!NOTE]
> This app does not collect or send any telemetry data. However, some features require network access to third-party services.

Translation engines are provided by the third-party `translators` package. When using those web-backed engines:

- If you set the region selection to auto (by default the app set it to EN region), the library may try to detect a default region by contacting endpoints such as `geolocation.onetrust.com`, `httpbin.org`, or `ip.taobao.com`.
- Actual translation requests may also use the remote provider directly, such as `translate.google.com`.
- HTTP/3 / QUIC transport can emit low-level probe or keepalive logs like `PING (probe)`. These are transport logs, not separate app-defined telemetry.
- This project now defaults `translators_default_region=EN` before importing `translators` and suppresses noisy low-level dependency logs in normal app output so you might not see them (the PING logs).

## Wayland

If you want to force the app to run using xwayland, you can set the environment variable `QT_QPA_PLATFORM=xcb` before launching the app. Example: 

```bash
QT_QPA_PLATFORM=xcb screen-translate
```

This app should work on Wayland sessions, but there are some caveats:

- Due to Wayland's security model, the app cannot accurately get the position windows or overlays. (There is already a workaround for this by allowing users to set capture window to virtual overlay mode)
- Some feature like dragging the window by dragging a label does not work
- Keybind does not work. So the app provided a workaround using IPC that you can set to your keybind in your compositor / DE. example in `niri`:

```kdl
binds {
  Mod+Shift+T {
    spawn-sh "screen-translate --ipc send snip_translate"
  }
}
```

## Tiling / Scrolling Compositors

Some tiling, scrolling, or other Wayland compositors may need special configuration because they treat windows differently.

The app has provided workaround for this. You can do these:

- `Capture mode for capture window -> Virtual Overlay` for persistent capture regions
- Set a compositor-specific rules for each overlay to a specific monitor/output. Example rules in `niri`:

```kdl
window-rule {
    // Match the screen index
    match title=r#"(?i)overlay \(screen 1\)"#

    // match it with your output name
    open-on-output "ASUSTek COMPUTER INC ASUS VG249 0x0002DD87"

    // make it float
    open-fullscreen false
    open-floating true

    // add offset if there is something like bar
    default-floating-position x=0 y=-24 relative-to="top"

    // match this with your output width and height
    default-column-width { fixed 1920; }
    default-window-height { fixed 1080; }

    // remove blur
    background-effect {
        blur false
        xray false
    }
}

// if you have multiple monitor, add it again
window-rule {
    // Match the screen index, again
    match title=r#"(?i)overlay \(screen 2\)"#

    // match it with your output name
    open-on-output "Microstep MSI G27C4X Unknown"

    // make it float
    open-fullscreen false
    open-floating true

    // add offset if there is something like bar
    default-floating-position x=0 y=-24 relative-to="top"

    // match this with your output width and height
    default-column-width { fixed 1920; }
    default-window-height { fixed 1080; }

    // remove blur
    background-effect {
        blur false
        xray false
    }
}
```

The app, by default generate the window with the format like this: 

- For capture region / capture window overlay: `Capture Region Overlay (Screen {screen_index + 1})`
- For snip overlay: `Snip Overlay (Screen {screen_index + 1})`

Adjust the following values for your own system:

- overlay title: match `overlay (screen x)`, etc.
- output names
- offsets for bars / panels
- output width and height

# Development

> [!NOTE]
> It is recommended to use `uv` for faster and better dependency management.

1. Clone the repository.
2. Initialize the virtual environment and install in editable mode with development dependencies:

   ```bash
   uv sync --locked
   ```

3. Run the application:

   ```bash
   uv run python -m screen_translate
   ```

See [INSTALL.md](INSTALL.md) for installation details and development commands.
Project guidance for coding agents lives in [AGENTS.md](AGENTS.md), with imports
for Claude Code and Gemini CLI.

# Contributing 

If you encounter any bugs with the program, please report them by opening an issue on the github repository. You can also request a feature by opening an issue or posting in discussion.

Also feel free to contribute to the project by submitting a pull request. A PR is always welcome, whether it is a bug fix, a new feature, or an improvement to the documentation.

# Attribution

- **Translate Icon** used in the logo is from [Icons8](https://icons8.com/).
- Checkout [Speech Translate](https://github.com/Dadangdut33/Speech-Translate/) for real-time speech transcription and translation.
