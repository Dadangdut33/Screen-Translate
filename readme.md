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

Screen Translate is an OCR translator tool utilizing Tesseract and a variety of translation engines. It has been newly rewritten in modern **PyQt6** for a blazing fast, asynchronous, and scalable Desktop experience.

<h1>Jump to</h1>

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
  - [Capture Backends](#capture-backends)
  - [Network Notes](#network-notes)
  - [Wayland](#wayland)
  - [Tiling / Scrolling Compositors](#tiling--scrolling-compositors)
- [Development](#development)
- [Attribution](#attribution)

---

# Features

- **Multi-Engine Translation**: 39 available translation engines with the help of [Translators](https://github.com/UlionTse/translators) library, Support for Argos Translate (Offline Neural), DeepL (Official API).
- **OpenAI-compatible translation**: Connect local LLM servers and hosted provider connectors using your own base URL, model ID, and optional API key.
- **OCR Detection**: Tesseract OCR with built-in Pillow image preprocessing (Grayscale + Autocontrast).
- **Multi-Monitor**: Multi monitor should now be supported.
- **Continuous Capture**: Frameless overlay window designed to read continuously updating text zones.
- **Detached Result Windows**: Floating, frameless, opacity-adjustable query and result windows.
- **Linux support**: Wayland support with multiple capture backends (Qt, Spectacle, GNOME Shell, grim).

# Requirements

- **Python 3.12+** (if running from source)
- **[Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki)** installed and available on your system `PATH`.
  - Windows:
    - Basic install: `winget install UB-Mannheim.TesseractOCR`
    - Install all language packs from the UB Mannheim installer options.
  - macOS:
    - `brew install tesseract tesseract-lang`
  - Linux:
    - Arch Linux: `sudo pacman -S tesseract tesseract-data`
    - Debian / Ubuntu: `sudo apt install tesseract-ocr tesseract-ocr-all`
    - Fedora: `sudo dnf install tesseract tesseract-langpack-*`

If you install only a subset of language packs, OCR will only work for the languages that are actually available in your local Tesseract data directory.

# Installation

From a cloned checkout, install with `pipx`:

```bash
pipx install .
screen-translate
```

For silent startup (system tray only), run with `-s`:

```bash
screen-translate -s
```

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

# Attribution

- **Translate Icon** used in the logo is from [Icons8](https://icons8.com/).
- Checkout [Speech Translate](https://github.com/Dadangdut33/Speech-Translate/) for real-time speech transcription and translation.
