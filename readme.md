<!-- markdownlint-disable MD029 MD041 MD036 MD056 MD033 -->

<p align="center">
    <img src="https://raw.github.com/Dadangdut33/Screen-Translate/master/assets/logo.png" width="250px" alt="Screen Translate Logo">
</p>

<h1 align="center"> Screen Translate - An Easy to Use OCR Translator </h1>
<p align="center">
    <a href="https://github.com/Dadangdut33/Screen-Translate/issues"><img alt="GitHub issues" src="https://img.shields.io/github/issues/Dadangdut33/Screen-Translate"></a>
    <a href="https://github.com/Dadangdut33/Screen-Translate/pulls"><img alt="GitHub pull requests" src="https://img.shields.io/github/issues-pr/Dadangdut33/Screen-Translate"></a><br>
    <a href="https://github.com/Dadangdut33/Screen-Translate/releases/latest"><img alt="GitHub downloads" src="https://img.shields.io/github/downloads/Dadangdut33/Screen-Translate/total?label=github%20downloads&logo=github"></a>
    <a href="https://sourceforge.net/projects/screen-translate/files/latest/download"><img alt="SourceForge downloads" src="https://img.shields.io/sourceforge/dt/screen-translate.svg?label=sourceforge%20downloads&logo=sourceforge"></a><br>
    <a href="https://github.com/Dadangdut33/Screen-Translate/releases/latest"><img alt="GitHub release (latest SemVer)" src="https://img.shields.io/github/v/release/Dadangdut33/Screen-Translate"></a>
    <a href="https://github.com/Dadangdut33/Screen-Translate/commits/main"><img alt="GitHub commits since latest release (by date)" src="https://img.shields.io/github/commits-since/Dadangdut33/Screen-Translate/latest"></a>
    <a href="https://github.com/Dadangdut33/Screen-Translate/actions/workflows/build.yml"><img alt="Build Status" src="https://img.shields.io/github/actions/workflow/status/Dadangdut33/Screen-Translate/build.yml?label=build"></a><br>
    <a href="https://github.com/Dadangdut33/Screen-Translate/stargazers"><img alt="GitHub Repo stars" src="https://img.shields.io/github/stars/Dadangdut33/Screen-Translate?style=social"></a>
    <a href="https://github.com/Dadangdut33/Screen-Translate/network/members"><img alt="GitHub forks" src="https://img.shields.io/github/forks/Dadangdut33/Screen-Translate?style=social"></a>
</p>

STL a.k.a **Screen Translate** is a cross-platform desktop OCR and translation app built with **PyQt6** and **Fluent Widgets**, utilizing **Tesseract, PaddleOCR, EasyOCR, Baidu Unlimited OCR, or LLM Vision** alongside online, offline, and AI translation providers.

Inspired by software such as Visual Novel Reader (VNR), [Visual Novel OCR](https://github.com/leminhyen2/Visual-Novel-OCR), and [QTranslate](https://quest-app.appspot.com/). Also available to download at [SourceForge](https://sourceforge.net/projects/screen-translate/).

<p align="center">
    <a href="https://sourceforge.net/projects/screen-translate/"><img width="125px" alt="OSS Rising Star" src="https://sourceforge.net/cdn/syndication/badge_img/3437888/oss-community-choice-white?achievement=oss-community-choice"></a>
</p>

<h1>Jump to</h1>

- [Features](#features)
- [How the App Works](#how-the-app-works)
- [User Requirements](#user-requirements)
- [Downloads \& Installation](#downloads--installation)
  - [GitHub Releases / SourceForge](#github-releases--sourceforge)
  - [pipx](#pipx)
  - [uvx / uv tool](#uvx--uv-tool)
  - [Silent Startup \& Desktop Integration](#silent-startup--desktop-integration)
- [Setup](#setup)
  - [First-Launch OCR Setup](#first-launch-ocr-setup)
  - [Translation Providers (Offline \& LLM)](#translation-providers-offline--llm)
  - [Capture Backends \& Multi-Monitor](#capture-backends--multi-monitor)
  - [Wayland \& Tiling Compositors](#wayland--tiling-compositors)
  - [Network Notes](#network-notes)
- [How To Uninstall](#how-to-uninstall)
- [Development](#development)
  - [Setup Environment](#setup-environment)
  - [Building \& Packaging](#building--packaging)
  - [Contributing](#contributing)
- [Attribution](#attribution)
- [Other](#other)

---

<br>

<p align="center">
    <img src="user_manual/preview.png" alt="Screen Translate Preview">
</p>

# Features

- **Main Window (Light & Dark Themes)**: Fluent UI workspace for typing/pasting text, switching OCR & translation providers, reviewing history, and inspecting saved OCR images.
  <details open>
  <summary>Preview (Dark &amp; Light Mode)</summary>
  <p align="center">
    <img src="user_manual/1_1_main_window_dark.png" width="700" alt="Main Window Dark Theme"><br>
    <img src="user_manual/1_2_main_window_light.png" width="700" alt="Main Window Light Theme">
  </p>
  </details>
- **Multiple OCR Engines**: Choose between **Tesseract**, **PaddleOCR** (CPU/GPU runtimes), **EasyOCR** (CPU/GPU runtimes), **Unlimited OCR** (`Baidu Unlimited-OCR-2`), or **LLM Vision** (direct screenshot translation), with a guided first-launch setup wizard, readiness checks, and per-engine language overrides.
- **Multi-Engine Translation**:
  - **39 online providers** via the [Translators](https://github.com/UlionTse/translators) library (Google, Bing, DeepL, Yandex, Baidu, Papago, Reverso, MyMemory, etc.).
  - **Argos Translate** for offline neural translation (installed in a separate managed Python runtime).
  - **DeepL (Official API)** using your own API that you can get from the DeepL website.
  - **LibreTranslate** (public/self-hosted server or local LibreTranslate server management).
  - **OpenRouter** and **OpenAI-compatible** endpoints (local LLM servers like LM Studio / Ollama or hosted Chat Completions APIs with customizable prompt templates and proxy support).
  - **OCR Only / No Translation** mode when you just want to grab text from the screen.
- **Snip & Translate + Quick Menu (`shift+alt+s`)**: Draw a box anywhere across multiple monitors and pick an action from a customizable Quick Menu (**OCR and Translate**, **Overlay (Lens)**, **Grab Result**, **OCR Only**, **Copy Image**, **Save Image…**, **Reselect**, or **Cancel**).
  <details open>
  <summary>Example — Capture &amp; Translate</summary>
  <p align="center">
    <img src="user_manual/2_2_capture_example.gif" width="700" alt="Capture and Translate Demo">
  </p>
  </details>
- **Area Translate Overlay / Google Lens Mode (`shift+alt+t`) &amp; Capture Window (`shift+alt+c`)**:
  - **Lens Mode**: Detects text blocks in a snipped region or inside the Capture Window and draws translated text directly over the image with matched background colors, original/translated toggle, and word dictionary lookup.
  - **Capture Window**: Frameless, transparent, draggable, and resizable box (or **Virtual Overlay**) for continuous subtitles, games, and visual novels — with on-demand **Live Monitoring** (press `Translate` after arming Live mode), adjustable sensitivity presets, and optional Windows capture exclusion.
  <details open>
  <summary>Example — Lens Overlay &amp; Capture Window</summary>
  <p align="center">
    <img src="user_manual/2_2_lens_capture_with_capture_window.gif" width="700" alt="Lens Overlay and Capture Window Demo">
  </p>
  </details>
- **Floating Query, Result &amp; Mask Windows**: Detachable frameless **Query** and **Result** windows that float above the Capture Window with edge/corner resizing, custom font, color, border, background opacity, and hover toolbar — plus a **Mask Window** to cover original subtitles/text.
  <details open>
  <summary>Preview — Floating Query &amp; Result Windows</summary>
  <p align="center">
    <img src="user_manual/2_3_separate_capture_result.png" width="700" alt="Separate Floating Query and Result Windows">
  </p>
  </details>
- **Quick Translate Selected Text (`shift+alt+q`)**: Highlight text in any app and press `shift+alt+q` to pop up a floating translation box right next to your cursor (reuses cached results automatically when triggered again on the same selection), or send selected text to the main window (`shift+alt+w`).
  <details open>
  <summary>Example — Quick Translate Selected Text</summary>
  <p align="center">
    <img src="user_manual/2_4_send_selected_text.png" width="700" alt="Quick Translate Selected Text">
  </p>
  </details>
- **Interactive Dictionary Lookup**: Click-and-hold (or highlight any custom phrase and click-and-hold) in the main window, floating windows, Quick Translate popup, or Lens overlay to view meanings, parts of speech, and Japanese readings/furigana. Supports native-language Wiktionary (`{lang}.wiktionary.org`) and an on-demand definition translation toggle with target language chooser (**Settings → Dictionary**).
  <details open>
  <summary>Preview — Word Lookup &amp; Definition Translation</summary>
  <p align="center">
    <img src="user_manual/2_5_dictionary_for_each_words.png" width="700" alt="Native Dictionary Lookup"><br>
    <img src="user_manual/2_6_dictionary_2.png" width="700" alt="Translated Dictionary Definition">
  </p>
  </details>
- **Customizable Hotkeys, Custom Tasks &amp; IPC CLI**: Edit shortcuts, add capture delays, build custom task workflows, and bind `screen-translate --action ...` commands for Wayland compositors or scripts.
  <details open>
  <summary>Preview — Settings, Hotkeys &amp; Custom Tasks</summary>
  <p align="center">
    <img src="user_manual/3_1_setting.png" width="700" alt="Settings Page"><br>
    <img src="user_manual/3_2_setting_hotkeys.png" width="700" alt="Hotkeys Settings"><br>
    <img src="user_manual/3_3_customizable_task.png" width="700" alt="Customizable Tasks">
  </p>
  </details>
- **System Tray, History &amp; Backup**: Minimize to tray with quick capture/view shortcuts, searchable history, saved OCR images for troubleshooting, live log viewer, and selective **Backup & Import**.
  <details open>
  <summary>Preview — System Tray Menu</summary>
  <p align="center">
    <img src="user_manual/4_tray_app.png" width="420" alt="System Tray Menu">
  </p>
  </details>
- **PDF &amp; EPUB Reader** — Read the original and translation side by side. If a sentence sounds off, edit it yourself or translate it again without changing the rest of the chapter.
  <details open>
  <summary>Preview — Bilingual reading and sentence editing</summary>
  <p align="center">
    <img src="user_manual/5_1_reader_hub.png" width="700" alt="Reader hub preview"><br>
    <img src="user_manual/5_2_side_by_side.png" width="700" alt="Reading mtl translation side by side with original text"><br>
    <img src="user_manual/5_3_refine_translation.png" width="700" alt="Refine translation with one sentence selected for manual editing or re-translation">
    <img src="user_manual/5_4_batch_process.png" width="700" alt="Preview menu for batch processing multiple PDFs or EPUBs with OCR and translation tasks">
  </p>
  </details>
- **Anki Flashcards** — Save vocabulary with example sentences, organize cards into local decks, and study offline or connect to Anki Desktop.
  <details open>
  <summary>Preview — Anki Collection and Study</summary>
  <p align="center">
    <img src="user_manual/6_1_anki_collection.png" width="700" alt="Anki Collection listing Spanish vocabulary, English meanings, decks, and tags"><br>
    <img src="user_manual/6_2_anki_study.png" width="700" alt="Study card for el faro with a Spanish example sentence, the answer lighthouse, and Again and Good buttons">
  </p>
  </details>
- **Cross-Platform**: Designed to work on **Windows**, **macOS**, and **Linux** (*extensively tested on Windows. Tested some on Linux Wayland/X11. MacOS usage not tested personally, you can let me know if any issues arise by creating an issue on GitHub*).

---

# How the App Works

Screen Translate is built around a few simple workflows depending on what you are translating:

1. **Main Window (Type, Paste, or Manage Everything)**
   - Use the **Translate** page to type or paste text, pick your **OCR engine**, **Translation provider**, and **From / To** languages, or toggle **Dictionary hover mode** and **No translation**.
   - The sidebar gives quick access to **Tools** (manage floating Query/Result/Capture/Mask windows), **History**, **OCR Images** (inspect what was captured), **Log**, **About**, and **Settings** (including dedicated **Dictionary** settings; all changes save automatically).
   - Closing the main window minimizes it to the **system tray** so your hotkeys keep running in the background.

2. **Snip & Translate (`shift+alt+s`)**
   - Press `shift+alt+s` (or click the **Snip** button) to freeze/capture your screens and drag a rectangle over the text you want.
   - A **Quick Menu** appears next to your selection so you can choose what to do right away (e.g., translate to the main/floating window, open a **Lens** overlay, copy the translation, or copy OCR text only). You can customize which buttons appear — or skip the menu and run a default action — in **Settings → Quick Menu** and **Settings → Capture**.

3. **Area Translate Overlay / Lens Mode (`shift+alt+t`)**
   - Press `shift+alt+t` and select an area on screen.
   - Screen Translate detects each text block, translates it, samples the surrounding background colors, and draws the translated text right over the image in a floating overlay window. You can toggle between original and translated text, click words for dictionary definitions, or copy/save the result.

4. **Capture Window for Subtitles, Games, & Visual Novels (`shift+alt+c`)**
   - Press `shift+alt+c` (or click **Capture Window** in the tray / sidebar) to open a transparent capture frame. Drag from its body or resize from any edge or corner (down to `32x24` px for small HUD labels), and use the **Lock** toggle when you do not want to bump its position or size.
   - Switch directly between **Lens** and **Capture** mode in the floating toolbar, press **Translate** for a one-shot capture, toggle Original/Translation with the Lens switch icon, or turn on **Live** monitoring. Optionally configure Lens auto-clear timers or clear-on-click-outside in **Settings → Capture**.
   - Customize buttons, order, icons, labels, presets, and rows (`1–7`) with a live preview in **Settings → Capture Toolbar** (or right-click → **Customize Toolbar…**).
   - Save named **Capture Presets** in **Settings → Capture**, Capture Window, or the system tray to store a region, OCR engine, languages, output mode, optional auto-capture, and (on Windows) automatic active-window matching rules — or bind individual presets and **Cycle Next Preset** in **Settings → Hotkeys**.

5. **Quick Translate & Interactive Dictionary (`shift+alt+q`)**
   - Select text anywhere on your desktop and press `shift+alt+q` to open a compact floating translation box near your cursor.
   - In any translated/captured text box, hover and **click-and-hold** on a word (or highlight a custom span first and click-and-hold it) to open the **Dictionary** popup with native Wiktionary definitions and optional one-click translation.

6. **Wayland / Custom Shortcuts (`--action`)**
   - On **Windows**, **macOS** (with Accessibility permission), and **Linux X11**, global shortcuts work out of the box via `pynput`.
   - On **Linux Wayland**, compositors block global hotkey listeners, so you can bind your compositor/DE shortcuts to `screen-translate --action ...` (see [Wayland & Tiling Compositors](#wayland--tiling-compositors)).

7. **Anki Flashcards**
   - Use **Make Anki card…** from **Quick Translate**, **History**, the Dictionary popup, or right-click selected text on **Translate** or in the **Reader**. Reader includes the surrounding sentence and tags the card with the book and page or chapter.
   - In **Anki → Open Deck / Collection…**, open an `.apkg`, `.colpkg`, CSV, TSV, or Anki text export offline, or study cards directly from your local **Collection** and custom decks (inside the Study tab or in a dedicated **Card Window**). Search cards, flip to reveal the answer, rate **Again** / **Good**, or save package cards into your Collection. Text files also import their first two note fields into your Collection, and local decks can be exported as an Anki-compatible TSV.
   - For your live Anki Desktop profile, install [AnkiConnect](https://ankiweb.net/shared/info/2055492159) using add-on code `2055492159`, restart Anki Desktop, then use the **Anki Desktop** tab to connect. **Study in Viewer** loads cards into the in-app viewer. Anki Desktop handles full templates, media, spaced repetition, and native package import and export. Map your deck's fields to send selected local cards to it.

   For example, while playing a Japanese game, make a card for a word you want to remember, such as `焚き火 → bonfire`, and quiz yourself in the Study tab or Card Window. A capture preset saves where the game's dialogue appears so you can return to it after using a different capture region.

8. **PDF & EPUB Reader**
   - Drag one or more PDFs or EPUBs onto **Reader**. Review the title, author, and source language, then mark which documents need OCR or translation.
   - In **Batch Process → Translated Copy**, select a PDF marked for both tasks, leave **Run OCR first for PDFs marked for OCR** checked, choose a target language, and click **Add Selected to Queue**. The searchable copy becomes the reading copy. **Retry** a failed job or **Resume** a cancelled one to reuse completed translation pages. Each successful task clears its mark.
   - Open a book in **Library Hub** and choose **Side by Side** to compare the original with the translation. You can also use **Translate This Page** to try a single page before translating the whole book.
   - Choose **Re-translate…** to review a page, chapter, paragraph, or individual sentences. Check the source text, then choose **Edit manually…** or **Re-translate selection**. To change chapter titles, right-click a chapter in **TOC** and choose **Edit contents…**. Use **Translation history** to compare and restore up to 20 earlier versions of the current page or chapter in that language.
   - Right-click a book in **Library Hub** to find the processed file, **Export copy…**, or **Reprocess document…**. Batch translation protects manually edited paragraphs by default.
   - To create a flashcard, select a word or sentence in either text pane and click **Make Anki card…** in the sidebar. Review the suggested answer and example sentence before saving the card to a deck.
   - Open **Anki cards** on the toolbar. **This book** shows linked cards. New cards link automatically and include a shortcut to their source page or chapter. **Collection** searches all local cards by deck, text, example, or tag. Select text, right-click it, and choose **Find in Anki collection…** to look it up directly.
   - Use **Link to book** for existing cards, including cards created before book links were added. One card can belong to multiple books. Unlinking or removing a book keeps the card in Collection. Deleting a local card removes its book links.
   - In **Side by Side**, hover over a sentence to see its counterpart. Use the **Highlight matching sentences** toolbar button to toggle this. If the sentence counts differ, Reader highlights the matching paragraph. For scanned PDFs, run OCR and switch off **Page View** to work with the text.
   - Right-click selected text and choose **Vocabulary** to mark a word as unknown, learning, or mastered across books in that language. Click **Vocabulary** on the top toolbar to search your list, switch languages, or update a word's status.
   - Drag either sidebar edge to resize it. Use **Glossary** in the toolbar to add preferred translations for this book, edit terms, or exchange them as CSV files.
   - Expand **Reading stats** in the sidebar for a seven-day graph, streak, estimated time left, and mastered word count. Hover over a bar for that day's reading time.
   - Use **Read aloud** to listen to the original or translation. Choose a speed and play the current page or chapter, or right-click a selection to hear just that passage. Playback highlights each sentence.
   - Open **Reader → Settings → Voice settings…** or use **Voice settings…** in the playback bar. **Play only** uses Qt system speech without saving files. Pick a service to select an installed voice and adjust pitch where supported.
   - **Save and reuse sentences locally** stores spoken passages as WAV files in the Reader library's `speech` folder. It uses Windows Speech, macOS Say, or eSpeak NG/eSpeak on Linux. The settings show the folder, file count, and size. **Clear audio** removes saved passages. Switching back to **Play only** leaves existing files intact.

---

# User Requirements

- **OS**: Windows, macOS, or Linux (X11 or Wayland) with Qt desktop support.
- **Python** *(only for `pipx` / `uvx` / source installs)*: **Python 3.14** (`>=3.14,<3.15`). Packaged releases bundle Python for you.
- **One ready OCR engine** *(only needed for screen capture)*:
  - **Tesseract** (lightweight local CPU OCR — easiest starting point), **PaddleOCR**, **EasyOCR**, **Unlimited OCR**, or **LLM vision**.
  - Typing, pasting, or using Quick Translate on selected text works **without** any OCR setup.
- **Internet connection** *(optional)*: Needed for online translation engines, dictionary lookup, or hosted LLM/vision endpoints. For offline use, pair local OCR (**Tesseract / PaddleOCR / EasyOCR**) with **Argos Translate**, a local **LibreTranslate** server, or a local **OpenAI-compatible** LLM server.
- **`uv`** *(optional, for managed neural OCR)*: [uv](https://docs.astral.sh/uv/getting-started/installation/) is used to install isolated **PaddleOCR**, **EasyOCR**, and local **Unlimited OCR** environments. The app can download a private copy of `uv` automatically inside its data folder if you don't already have it.

---

# Downloads & Installation

## GitHub Releases / SourceForge

1. Download the latest release for your OS from [GitHub Releases](https://github.com/Dadangdut33/Screen-Translate/releases) or [SourceForge](https://sourceforge.net/projects/screen-translate/):
   - **Windows**: Run the installer (`screen-translate-Windows-X64-Setup.exe`) or extract the portable `.zip` archive and run `screen-translate.exe`.
   - **macOS**: Open the `.dmg` installer (or extract the `.tar.gz` archive) and move/run `screen-translate.app`.
   - **Linux**: Install the `.deb` package (`sudo apt install ./screen-translate-Linux-*.deb`) or extract the `.tar.gz` archive and run `screen-translate`.
2. Launch Screen Translate and follow the first-launch **OCR setup** window to configure your preferred OCR engine (or skip OCR for text-only translation).

## pipx

Install [pipx](https://pipx.pypa.io/) and Python 3.14, then install directly from GitHub:

```bash
pipx install --python 3.14 git+https://github.com/Dadangdut33/Screen-Translate
screen-translate
```

Or install a specific release wheel (`.whl`) from [GitHub Releases](https://github.com/Dadangdut33/Screen-Translate/releases):

```bash
pipx install --python 3.14 "RELEASE_WHEEL_URL"
```

To upgrade later, run `pipx upgrade screen-translate` (or use **About → Upgrade Now** in the app).

## uvx / uv tool

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) (`uv` can download Python 3.14 automatically).

Run directly without installing:

```bash
uvx --python 3.14 --from git+https://github.com/Dadangdut33/Screen-Translate screen-translate
```

Or install as a persistent command:

```bash
uv tool install --python 3.14 git+https://github.com/Dadangdut33/Screen-Translate
screen-translate
```

You can also pass a `.whl` asset URL from [GitHub Releases](https://github.com/Dadangdut33/Screen-Translate/releases) instead of `git+https://...`. See the [uv tools guide](https://docs.astral.sh/uv/guides/tools/) for tool management and upgrades.

## Silent Startup & Desktop Integration

- **Silent startup (system tray only)**: Append `-s` (or `--silent`) when launching, useful for startup scripts:
  ```bash
  screen-translate -s
  ```
- **Run at OS startup / Start in background**: Toggle these in **Settings → General → System Integration**.
- **Start Menu / Applications shortcut (CLI installs)**: If you installed via `pipx`, `uv tool`, or `pip`, enable **Settings → General → Enable desktop integration** to create a desktop/menu launcher automatically.

---

# Setup

## First-Launch OCR Setup

The first time you open the main window, an **OCR setup** window helps you pick and prepare an engine:

<details open>
<summary>Preview — First-Launch Setup Wizard</summary>
<p align="center">
  <img src="user_manual/2_1_onboarding.png" width="700" alt="First-Launch OCR Onboarding Wizard">
</p>
</details>

| Engine | Best for… | Setup summary |
| --- | --- | --- |
| **Tesseract** | Lightweight, fast local CPU OCR on clean printed text & UI | Click **Install Tesseract** in setup and download language packs, or point to an existing install |
| **PaddleOCR** | Neural OCR for scene text, games, and varied layouts | Click **Install / repair runtime**, then **Download / validate models** |
| **EasyOCR** | Alternative neural OCR for supported scripts & scene text | Click **Install / repair runtime**, then **Download / validate models** |
| **Unlimited OCR** | Dense or long-horizon documents (multi-column, tables) | Connect an SGLang / vLLM server, or install a local CUDA runtime |
| **LLM vision** | Translating screenshots directly with a multimodal model | Enter an image-capable Chat Completions endpoint & run **Test image connection** |

- Click **Finish** once an engine is ready, or **Use text translation only** to finish without OCR.
- You can reopen setup any time via the **gear icon** beside the OCR chooser in the main window, or via **Settings → OCR** / **Settings → General → Redo onboarding…**.
- Only ready engines appear in the main window's **OCR** chooser. If capture buttons are disabled, hover them for tooltips explaining what is missing.

## Translation Providers (Offline & LLM)

Configure providers in **Settings → Translation**:

- **Translators (39 online engines)**: Ready out of the box. You can adjust the `translators` region (`EN`, `CN`, or `Auto`) in **Settings → Translation → Translators**.
- **Argos Translate (Offline Neural)**: In **Settings → Translation → Argos Translate**, install the managed Argos runtime first, then download offline language packs. Argos and its PyTorch dependencies run in a separate app-managed Python environment, not inside the packaged app; the first runtime setup downloads Python packages and requires an internet connection.
- **DeepL (Official API)**: Enter your DeepL API key in the **DeepL** tab.
- **LibreTranslate**: Point to a hosted/self-hosted instance or manage a local LibreTranslate server from the **LibreTranslate** tab.
- **OpenRouter & OpenAI-compatible**:
  1. Open **Settings → Translation → OpenAI-compatible** (or **OpenRouter**).
  2. Enter your **Base URL** (e.g. `http://127.0.0.1:1234/v1` — URLs with no path append `/v1/chat/completions`; full `/chat/completions` URLs are also accepted), **Model ID**, and optional **API key**.
  3. Customize timeout and system/user prompt templates using `{{source_language}}`, `{{target_language}}`, and `{{text}}` (clear the system template to omit the system message if needed).
  4. Select **OpenAI-compatible** (or **OpenRouter**) in the main window's translation provider selector.
- **Proxy**: Configure HTTP/HTTPS proxies and `NO_PROXY` bypass hosts (for local servers) in **Settings → Translation → Proxy**.

## Capture Backends & Multi-Monitor

Screen Translate supports multi-monitor setups natively across Qt screens. Capture backend behavior by OS:

- **Windows**: Qt screen capture is used by default — no extra backend setup needed.
- **macOS**: Qt screen capture is used by default. Grant **Screen Recording** (and **Accessibility** for global hotkeys) permission to your terminal or `screen-translate.app` in **System Settings → Privacy & Security**.
- **Linux**:
  - **X11**: Qt screen capture works directly.
  - **Wayland**: `Auto` chooses the best available backend per desktop environment — **Spectacle** on KDE Plasma, **GNOME Shell** on GNOME, or **grim** on wlroots compositors (Sway / Hyprland / niri). You can override this in **Settings → Capture**.

> [!TIP]
> If captures look wrong or cropped unexpectedly on your monitor setup, enable saving captured images, inspect them in the **OCR Images** page, or check **Settings → Monitor Debug** and **Capture window offsets**.

## Wayland & Tiling Compositors

If you prefer XWayland on Linux, you can launch with:

```bash
QT_QPA_PLATFORM=xcb screen-translate
```

When running natively on **Wayland**, there are a few compositor caveats and built-in workarounds:

1. **Global Hotkeys → Use `--action` IPC CLI**:
   Wayland blocks background apps from registering global hotkeys. Bind your compositor or DE shortcuts directly to Screen Translate's IPC CLI (if the app isn't running yet, invoking an action starts it silently in the tray and runs the action automatically):

   ```bash
   screen-translate --action snip             # Open area snip with Quick Menu
   screen-translate --action snip-translate   # Snip and translate directly
   screen-translate --action snip-lens        # Snip and overlay translated text (Lens)
   screen-translate --action snip-ocr         # Snip and copy OCR text only
   screen-translate --action capture          # Trigger Capture Window
   screen-translate --action capture-lens     # Trigger Capture Window with Lens overlay
   screen-translate --action capture-toggle   # Show / hide Capture Window
   screen-translate --action quick-translate  # Translate current selection popup
   screen-translate --action grab-result      # Copy latest translation
   screen-translate --action translate --text "Hello" --target ja
   screen-translate --action show             # Show main window (also: hide, toggle, status, quit)

   # Wayland / script piped selection examples (pass primary selection or clipboard via stdin):
   wl-paste -p | screen-translate --action quick-translate
   wl-paste -p | screen-translate --action send-selection
   wl-paste -p | screen-translate --action send-selection-dict
   wl-paste -p | screen-translate --action translate --target ja
   ```

   You can change the actions name and add custom workflows in **Settings → Hotkeys**.

   Example keybind in `niri`:

   ```kdl
   binds {
     Mod+Shift+T {
       spawn-sh "screen-translate --action snip-translate"
     }
   }
   ```

2. **Window Positioning & Persistent Capture Regions → Use `Virtual Overlay`**:
   Because Wayland restricts apps from reading/setting global window coordinates, set **Settings → Capture → Capture mode for capture window** to **Virtual Overlay** for persistent capture regions.

3. **Tiling / Scrolling Compositors (Overlay Window Rules)**:
   For compositors that tile or scale windows, add window rules to float overlays on each output without blur. Default overlay titles follow:
   - `Capture Region Overlay (Screen {screen_index + 1})`
   - `Snip Overlay (Screen {screen_index + 1})`

   Example `niri` rules:

   ```kdl
   window-rule {
       match title=r#"(?i)overlay \(screen 1\)"#
       open-on-output "ASUSTek COMPUTER INC ASUS VG249 0x0002DD87"
       open-fullscreen false
       open-floating true
       default-floating-position x=0 y=-24 relative-to="top"
       default-column-width { fixed 1920; }
       default-window-height { fixed 1080; }
       background-effect {
           blur false
           xray false
       }
   }
   ```

## Network Notes

> [!NOTE]
> Screen Translate does not collect or send any telemetry. However, online translation engines, dictionary lookups, update checks, and hosted LLM/vision endpoints require network access to third-party services.

- When using the `translators` package, setting region to `Auto` may contact endpoints such as `geolocation.onetrust.com`, `httpbin.org`, or `ip.taobao.com` to detect a server region. Screen Translate defaults `translators_default_region=EN` (configurable in **Settings → Translation → Translators**) and suppresses noisy low-level HTTP/3 probe logs.

---

# How To Uninstall

- **Windows (Installer)**: Run the uninstaller inside the installation folder or uninstall **Screen Translate** from Windows **Settings → Apps** / **Control Panel**.
- **Windows / Linux (Portable archive)**: Delete the extracted folder.
- **macOS**: Delete `screen-translate.app` from your Applications folder.
- **Linux (`.deb`)**: `sudo apt remove screen-translate`
- **`pipx` / `uv tool`**:
  ```bash
  pipx uninstall screen-translate
  # or
  uv tool uninstall screen-translate
  ```
- **App data, settings & downloaded OCR runtimes/models**: You can remove downloaded OCR runtimes/models inside **Settings → OCR**, and check your active settings/images folders in **Settings → General → Storage Locations** (defaults use `platformdirs` under `screen-translate/Dadangdut33`).

---

<h1 align="center">- Development -</h1>

# Development

## Setup Environment

> [!NOTE]
> It is recommended to use `uv` for faster and reproducible dependency management (`pyproject.toml` targets Python `>=3.14,<3.15`).

1. Clone the repository.
2. Sync the virtual environment and dev dependencies (`pytest`, `pyinstaller`, `ruff`, `mypy`):
   ```bash
   uv sync --locked
   ```
   *(Or for a runtime-only environment: `uv sync --locked --no-dev`)*
3. Run the application, tests, linter, and type checker:
   ```bash
   uv run screen-translate
   uv run pytest
   uv run ruff check screen_translate/
   uv run mypy screen_translate/
   ```

Alternatively, with standard `pip` / `pipx`:

```bash
python -m pip install -e .
python -m pip install --group dev
screen-translate
```

Project guidance for coding agents lives in [AGENTS.md](AGENTS.md), with imports for Claude Code and Gemini CLI.

## Building & Packaging

- **Python wheel & source archive**:
  ```bash
  uv build
  ```
- **Standalone PyInstaller bundle (`--onedir`)**:
  Use [`scripts/build_exe.py`](scripts/build_exe.py) to bundle the app locally with the same PyInstaller flags as [`.github/workflows/build.yml`](.github/workflows/build.yml):
  ```bash
  uv run python scripts/build_exe.py               # Build dist/screen-translate/
  uv run python scripts/build_exe.py --clean       # Clean build before bundling
  uv run python scripts/build_exe.py --zip             # Also create portable ZIP in release/
  uv run python scripts/build_exe.py --installer       # Also build Windows Inno Setup installer (requires ISCC.exe)
  uv run python scripts/build_exe.py --installer-only  # Package existing dist/screen-translate/ with Inno Setup only
  uv run python scripts/build_exe.py --all             # Build bundle, ZIP archive, and installer
  ```
- **Platform installers**:
  - **Windows**: [Inno Setup](https://jrsoftware.org/isdl.php) script at [`packaging/windows/screen_translate.iss`](packaging/windows/screen_translate.iss).
  - **macOS / Linux**: `.dmg` and `.deb` packaging steps are defined in [`.github/workflows/build.yml`](.github/workflows/build.yml).
- **Bumping version & changelog**:
  Use [`scripts/bump_version.py`](scripts/bump_version.py) to update `pyproject.toml`, `version.txt`, `packaging/windows/screen_translate.iss`, `screen_translate/assets/Changelog.txt`, and `uv.lock` together:
  ```bash
  uv run python scripts/bump_version.py patch --dry-run          # Preview next patch bump
  uv run python scripts/bump_version.py patch --title "Bug Fixes"
  uv run python scripts/bump_version.py minor --title "New Features" --note "First change" --note "Second change"
  uv run python scripts/bump_version.py 3.2.0 --no-changelog     # Explicit version without editing Changelog.txt
  ```
  By default, changelog bullets are populated from commits since the latest `v*` tag unless `--note` is given. Pass `--no-lock` to skip running `uv lock`.

## Contributing

If you encounter any bugs with the program, please report them by opening an issue on the GitHub repository. You can also request a feature by opening an issue or posting in Discussions.

Also feel free to contribute to the project by submitting a pull request — whether it is a bug fix, a new feature, or an improvement to the documentation.

---

# Attribution

- **Translate Icon** used in the logo is from [Icons8](https://icons8.com/).
- Built with [PyQt6](https://www.riverbankcomputing.com/software/pyqt/), [PyQt6-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets), [Tesseract](https://github.com/tesseract-ocr/tesseract), [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), [EasyOCR](https://github.com/JaidedAI/EasyOCR), [Unlimited-OCR](https://github.com/baidu/Unlimited-OCR), [Translators](https://github.com/UlionTse/translators), [Argos Translate](https://github.com/argosopentech/argos-translate), and [DeepL](https://github.com/DeepLcom/deepl-python).

# Other

- **Changelog**: See [Changelog](screen_translate/assets/Changelog.txt) for version-by-version release notes.
- Check out my other similar project called [Speech Translate](https://github.com/Dadangdut33/Speech-Translate/) — a real-time speech transcription and translation app powered by OpenAI's Whisper model.
