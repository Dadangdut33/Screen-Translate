"""In-app Tesseract installation and tessdata language pack management."""

from __future__ import annotations

import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pycountry
import requests

from .base import OCRError
from .catalog import default_ocr_directory
from .process import run_command

Progress = Callable[[str], None]

_TESSDATA_FAST_RAW_URL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main"
_UB_MANNHEIM_RELEASES_API = "https://api.github.com/repos/UB-Mannheim/tesseract/releases/latest"
_VALID_LANG_RE = re.compile(r"^[A-Za-z0-9_]+$")

TESSDATA_LANGUAGE_CODES: tuple[str, ...] = (
    "afr",
    "amh",
    "ara",
    "asm",
    "aze",
    "aze_cyrl",
    "bel",
    "ben",
    "bod",
    "bos",
    "bre",
    "bul",
    "cat",
    "ceb",
    "ces",
    "chi_sim",
    "chi_sim_vert",
    "chi_tra",
    "chi_tra_vert",
    "chr",
    "cos",
    "cym",
    "dan",
    "deu",
    "div",
    "dzo",
    "ell",
    "eng",
    "enm",
    "epo",
    "est",
    "eus",
    "fao",
    "fas",
    "fil",
    "fin",
    "fra",
    "frk",
    "frm",
    "fry",
    "gla",
    "gle",
    "glg",
    "grc",
    "guj",
    "hat",
    "heb",
    "hin",
    "hrv",
    "hun",
    "hye",
    "iku",
    "ind",
    "isl",
    "ita",
    "ita_old",
    "jav",
    "jpn",
    "jpn_vert",
    "kan",
    "kat",
    "kat_old",
    "kaz",
    "khm",
    "kir",
    "kmr",
    "kor",
    "kor_vert",
    "lao",
    "lat",
    "lav",
    "lit",
    "ltz",
    "mal",
    "mar",
    "mkd",
    "mlt",
    "mon",
    "mri",
    "msa",
    "mya",
    "nep",
    "nld",
    "nor",
    "oci",
    "ori",
    "pan",
    "pol",
    "por",
    "pus",
    "que",
    "ron",
    "rus",
    "san",
    "sin",
    "slk",
    "slv",
    "snd",
    "spa",
    "spa_old",
    "sqi",
    "srp",
    "srp_latn",
    "sun",
    "swa",
    "swe",
    "syr",
    "tam",
    "tat",
    "tel",
    "tgk",
    "tha",
    "tir",
    "ton",
    "tur",
    "uig",
    "ukr",
    "urd",
    "uzb",
    "uzb_cyrl",
    "vie",
    "yid",
    "yor",
)

_TESSERACT_LABEL_OVERRIDES: dict[str, str] = {
    "aze_cyrl": "Azerbaijani (Cyrillic)",
    "chi_sim": "Chinese (Simplified)",
    "chi_sim_vert": "Chinese (Simplified, Vertical)",
    "chi_tra": "Chinese (Traditional)",
    "chi_tra_vert": "Chinese (Traditional, Vertical)",
    "frk": "German (Fraktur)",
    "ita_old": "Italian (Old)",
    "jpn_vert": "Japanese (Vertical)",
    "kat_old": "Georgian (Old)",
    "kor_vert": "Korean (Vertical)",
    "spa_old": "Spanish (Old)",
    "srp_latn": "Serbian (Latin)",
    "uzb_cyrl": "Uzbek (Cyrillic)",
}


def default_tessdata_directory(custom_directory: str = "") -> Path:
    """Return the app-managed directory for downloaded Tesseract language packs."""
    cleaned = custom_directory.strip()
    return Path(cleaned).expanduser() if cleaned else default_ocr_directory() / "tessdata"


def _resolve_tessdata_dir(directory: Path | str | None) -> Path:
    if isinstance(directory, Path):
        return directory
    if isinstance(directory, str):
        return default_tessdata_directory(directory)
    return default_tessdata_directory()


def tesseract_language_label(code: str) -> str:
    """Return a human-friendly display name for a Tesseract language code."""
    if code in _TESSERACT_LABEL_OVERRIDES:
        return _TESSERACT_LABEL_OVERRIDES[code]
    base = code[:-5] if code.endswith("_vert") else code
    language = pycountry.languages.get(alpha_3=base) or pycountry.languages.get(bibliographic=base)
    name = str(language.name) if language is not None else code
    return f"{name} (Vertical)" if code.endswith("_vert") else name


def installed_app_tessdata_languages(directory: Path | str | None = None) -> list[str]:
    """Return sorted language codes available in the app-managed tessdata folder."""
    target = _resolve_tessdata_dir(directory)
    if not target.is_dir():
        return []
    codes: list[str] = []
    for entry in target.glob("*.traineddata"):
        if entry.stem == "osd":
            continue
        try:
            if entry.is_file() and entry.stat().st_size > 0:
                codes.append(entry.stem)
        except OSError:
            continue
    return sorted(set(codes))


def has_app_tessdata_cache(directory: Path | str | None = None) -> bool:
    """Return True when the app-managed tessdata marker exists."""
    target = _resolve_tessdata_dir(directory)
    return (target / ".screen-translate-tessdata").is_file()


def download_tessdata_language(
    language: str,
    cancel: threading.Event,
    progress: Progress,
    directory: Path | str | None = None,
) -> Path:
    """Download a single ``.traineddata`` file from ``tessdata_fast``."""
    code = language.strip()
    if code not in TESSDATA_LANGUAGE_CODES or not _VALID_LANG_RE.match(code):
        raise OCRError(f"Unsupported Tesseract language pack: {language}")

    target_dir = _resolve_tessdata_dir(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / ".screen-translate-tessdata").touch()
    destination = target_dir / f"{code}.traineddata"
    temporary = target_dir / f"{code}.traineddata.tmp"
    url = f"{_TESSDATA_FAST_RAW_URL}/{code}.traineddata"

    progress(f"Downloading Tesseract language pack '{code}'…")
    deadline = time.monotonic() + 300
    max_bytes = 128 * 1024 * 1024
    try:
        with requests.get(url, stream=True, timeout=(10, 20)) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            downloaded = 0
            last_report = 0.0
            with temporary.open("wb") as output:
                for chunk in response.iter_content(64 * 1024):
                    if cancel.is_set():
                        raise OCRError("Tesseract language download cancelled.")
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > max_bytes or time.monotonic() > deadline:
                        raise OCRError(f"Download for '{code}' exceeded the size or time limit. Please retry.")
                    output.write(chunk)
                    now = time.monotonic()
                    if now - last_report >= 0.3:
                        if total > 0:
                            progress(
                                f"Downloading '{code}' ({downloaded / 1_048_576:.1f} / {total / 1_048_576:.1f} MB)…"
                            )
                        else:
                            progress(f"Downloading '{code}' ({downloaded / 1_048_576:.1f} MB)…")
                        last_report = now
        if cancel.is_set():
            raise OCRError("Tesseract language download cancelled.")
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise OCRError(f"Downloaded language pack '{code}' is empty. Please retry.")
        temporary.replace(destination)
    except OCRError:
        temporary.unlink(missing_ok=True)
        raise
    except requests.RequestException as exc:
        temporary.unlink(missing_ok=True)
        raise OCRError(f"Could not download Tesseract language pack '{code}': {exc}") from None

    progress(f"Downloaded Tesseract language pack '{code}'.")
    return destination


def download_all_tessdata_languages(
    cancel: threading.Event,
    progress: Progress,
    directory: Path | str | None = None,
) -> int:
    """Download all supported ``tessdata_fast`` language packs that are not yet cached."""
    target_dir = _resolve_tessdata_dir(directory)
    existing = set(installed_app_tessdata_languages(target_dir))
    total = len(TESSDATA_LANGUAGE_CODES)
    downloaded = 0
    for idx, code in enumerate(TESSDATA_LANGUAGE_CODES, start=1):
        if cancel.is_set():
            raise OCRError("Tesseract language download cancelled.")
        if code in existing:
            continue
        progress(f"[{idx}/{total}] Downloading Tesseract language pack '{code}'…")
        download_tessdata_language(code, cancel, progress, target_dir)
        downloaded += 1
    progress(f"Downloaded {downloaded} Tesseract language pack(s).")
    return downloaded


def move_tessdata_files(source: Path, destination: Path) -> int:
    """Move app-managed ``.traineddata`` files and marker from *source* to *destination*."""
    src = source.expanduser().resolve()
    dst = destination.expanduser().resolve()
    if src == dst:
        return 0
    if src in dst.parents:
        raise ValueError("Destination directory cannot be inside the source directory.")
    if dst in src.parents:
        raise ValueError("Source directory cannot be inside the destination directory.")
    if not src.exists():
        dst.mkdir(parents=True, exist_ok=True)
        return 0

    dst.mkdir(parents=True, exist_ok=True)
    moved = 0
    for pattern in ("*.traineddata", ".screen-translate-tessdata"):
        for item in list(src.glob(pattern)):
            if not item.is_file():
                continue
            target = dst / item.name
            if target.exists():
                target.unlink()
            shutil.move(str(item), str(target))
            moved += 1
    try:
        src.rmdir()
    except OSError:
        pass
    return moved


def delete_app_tessdata(directory: Path | str | None = None) -> None:
    """Remove only app-managed tessdata files, never an arbitrary folder or unrelated files."""
    target_dir = _resolve_tessdata_dir(directory).resolve()
    marker = target_dir / ".screen-translate-tessdata"
    if not marker.is_file():
        raise OCRError("This directory is not an app-managed tessdata cache; no files were deleted.")
    if target_dir == Path(target_dir.anchor):
        raise OCRError("Invalid tessdata cache directory; no files were deleted.")
    for pattern in ("*.traineddata", "*.traineddata.tmp"):
        for file_path in target_dir.glob(pattern):
            if file_path.is_file():
                file_path.unlink()
    marker.unlink(missing_ok=True)
    try:
        target_dir.rmdir()
    except OSError:
        pass


def _select_windows_installer_asset(assets: list[dict[str, object]]) -> tuple[str, str]:
    arch = platform.machine().lower()
    prefer = "w32-setup" if arch in {"x86", "i386", "i686"} else "w64-setup"
    candidates: list[tuple[int, str, str]] = []
    for asset in assets:
        name = str(asset.get("name", ""))
        url = str(asset.get("browser_download_url", ""))
        if not name.lower().endswith(".exe") or not url.startswith("https://"):
            continue
        if prefer in name.lower():
            candidates.append((0, name, url))
        elif "setup" in name.lower():
            candidates.append((1, name, url))
    if not candidates:
        raise OCRError("Could not find a Windows Tesseract installer in the latest UB-Mannheim release.")
    candidates.sort(key=lambda item: item[0])
    _, name, url = candidates[0]
    return name, url


def _install_tesseract_windows_direct(
    cancel: threading.Event, progress: Progress, install_dir: str = ""
) -> str:
    from .tesseract import find_tesseract_executable

    progress("Checking latest Windows Tesseract installer…")
    try:
        release = requests.get(
            _UB_MANNHEIM_RELEASES_API,
            headers={"Accept": "application/vnd.github+json"},
            timeout=15,
        )
        release.raise_for_status()
        payload = release.json()
    except (requests.RequestException, ValueError) as exc:
        raise OCRError(
            f"Could not query the Windows Tesseract installer release: {exc}. Use Alternative manual setup."
        ) from None

    assets = payload.get("assets", []) if isinstance(payload, dict) else []
    if not isinstance(assets, list):
        raise OCRError("Unexpected release metadata from UB-Mannheim/tesseract. Use Alternative manual setup.")
    asset_name, download_url = _select_windows_installer_asset(assets)

    shell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not shell:
        raise OCRError("PowerShell is required to run the Windows Tesseract installer. Use Alternative manual setup.")

    with tempfile.TemporaryDirectory(prefix="tesseract-setup-") as temporary:
        installer_path = Path(temporary) / asset_name
        progress(f"Downloading {asset_name}…")
        deadline = time.monotonic() + 600
        max_bytes = 250 * 1024 * 1024
        try:
            with requests.get(download_url, stream=True, timeout=(10, 20)) as response:
                response.raise_for_status()
                total = int(response.headers.get("content-length") or 0)
                downloaded = 0
                last_report = 0.0
                with installer_path.open("wb") as output:
                    for chunk in response.iter_content(64 * 1024):
                        if cancel.is_set():
                            raise OCRError("Tesseract installation cancelled.")
                        if not chunk:
                            continue
                        downloaded += len(chunk)
                        if downloaded > max_bytes or time.monotonic() > deadline:
                            raise OCRError("Tesseract installer download exceeded its size or time limit.")
                        output.write(chunk)
                        now = time.monotonic()
                        if now - last_report >= 0.3:
                            if total > 0:
                                progress(
                                    f"Downloading {asset_name} "
                                    f"({downloaded / 1_048_576:.1f} / {total / 1_048_576:.1f} MB)…"
                                )
                            else:
                                progress(f"Downloading {asset_name} ({downloaded / 1_048_576:.1f} MB)…")
                            last_report = now
        except OCRError:
            raise
        except requests.RequestException as exc:
            raise OCRError(f"Could not download Tesseract installer: {exc}") from None

        if cancel.is_set():
            raise OCRError("Tesseract installation cancelled.")

        escaped = str(installer_path).replace("'", "''")
        cleaned_dir = install_dir.strip()
        if cleaned_dir:
            target_dir = str(Path(cleaned_dir).expanduser()).replace("'", "''")
            arg_expr = f"'/S /D={target_dir}'"
        else:
            arg_expr = "'/S'"
        ps_cmd = (
            f"$p = Start-Process -FilePath '{escaped}' -ArgumentList {arg_expr} -Wait -PassThru; "
            "if ($null -eq $p) { exit 1 }; exit $p.ExitCode"
        )
        progress("Running Tesseract installer (accept the Windows prompt if shown)…")
        run_command([shell, "-NoProfile", "-NonInteractive", "-Command", ps_cmd], cancel, progress)

    resolved = find_tesseract_executable(install_dir=install_dir)
    if resolved is None:
        raise OCRError(
            "Tesseract installer finished, but tesseract.exe was not found. "
            "Use Browse… in manual setup if you installed it to a custom folder."
        )
    return resolved


def _install_tesseract_windows(
    cancel: threading.Event, progress: Progress, install_dir: str = ""
) -> str:
    from .tesseract import find_tesseract_executable

    cleaned_dir = install_dir.strip()
    winget = shutil.which("winget")
    if winget:
        progress("Installing Tesseract via winget…")
        cmd = [
            winget,
            "install",
            "--id",
            "UB-Mannheim.TesseractOCR",
            "-e",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ]
        if cleaned_dir:
            cmd.extend(["--location", str(Path(cleaned_dir).expanduser())])
        try:
            run_command(cmd, cancel, progress)
            if resolved := find_tesseract_executable(install_dir=cleaned_dir):
                return resolved
        except OCRError:
            if cancel.is_set():
                raise
            if not cleaned_dir:
                if resolved := find_tesseract_executable():
                    return resolved
            progress("winget setup did not complete; falling back to the official Windows installer…")

    return _install_tesseract_windows_direct(cancel, progress, install_dir=cleaned_dir)


def _install_tesseract_macos(cancel: threading.Event, progress: Progress) -> str:
    from .tesseract import find_tesseract_executable

    brew = shutil.which("brew") or next(
        (candidate for candidate in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if Path(candidate).is_file()),
        None,
    )
    if not brew:
        raise OCRError(
            "Homebrew (brew) was not found. Install Homebrew or use Alternative manual setup to install Tesseract."
        )
    progress("Installing Tesseract and language packs via Homebrew…")
    run_command([brew, "install", "tesseract", "tesseract-lang"], cancel, progress)
    resolved = find_tesseract_executable()
    if resolved is None:
        raise OCRError("Homebrew finished, but the tesseract executable was not found.")
    return resolved


def _linux_install_command() -> list[str]:
    candidates: tuple[tuple[str, list[str]], ...] = (
        ("apt-get", ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "tesseract-ocr", "tesseract-ocr-eng"]),
        ("dnf", ["dnf", "install", "-y", "tesseract", "tesseract-langpack-eng"]),
        ("pacman", ["pacman", "-S", "--noconfirm", "--needed", "tesseract", "tesseract-data-eng"]),
        ("zypper", ["zypper", "--non-interactive", "install", "tesseract-ocr", "tesseract-ocr-traineddata-english"]),
        ("apk", ["apk", "add", "tesseract-ocr", "tesseract-ocr-data-eng"]),
    )
    for binary, command in candidates:
        resolved = shutil.which(binary)
        if not resolved:
            continue
        if command[0] == "env":
            env_bin = shutil.which("env") or "env"
            return [env_bin, command[1], resolved, *command[3:]]
        return [resolved, *command[1:]]
    raise OCRError(
        "No supported Linux package manager (apt-get, dnf, pacman, zypper, apk) was found. "
        "Use Alternative manual setup."
    )


def _install_tesseract_linux(cancel: threading.Event, progress: Progress) -> str:
    from .tesseract import find_tesseract_executable

    command = _linux_install_command()
    if getattr(os, "geteuid", lambda: 1)() != 0:
        pkexec = shutil.which("pkexec")
        if not pkexec:
            raise OCRError(
                "pkexec is required for in-app installation on Linux. "
                "Use Alternative manual setup to install Tesseract in your terminal."
            )
        command = [pkexec, *command]

    progress("Installing Tesseract via your system package manager…")
    run_command(command, cancel, progress)
    resolved = find_tesseract_executable()
    if resolved is None:
        raise OCRError("Tesseract package installation finished, but tesseract was not found on PATH.")
    return resolved


def _linux_uninstall_command() -> list[str]:
    candidates: tuple[tuple[str, list[str]], ...] = (
        ("apt-get", ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "remove", "-y", "tesseract-ocr"]),
        ("dnf", ["dnf", "remove", "-y", "tesseract"]),
        ("pacman", ["pacman", "-Rs", "--noconfirm", "tesseract"]),
        ("zypper", ["zypper", "--non-interactive", "remove", "tesseract-ocr"]),
        ("apk", ["apk", "del", "tesseract-ocr"]),
    )
    for binary, command in candidates:
        resolved = shutil.which(binary)
        if not resolved:
            continue
        if command[0] == "env":
            env_bin = shutil.which("env") or "env"
            return [env_bin, command[1], resolved, *command[3:]]
        return [resolved, *command[1:]]
    raise OCRError(
        "No supported Linux package manager (apt-get, dnf, pacman, zypper, apk) was found to uninstall Tesseract."
    )


def uninstall_tesseract(
    cancel: threading.Event,
    progress: Progress,
    *,
    custom_path: str = "",
    install_dir: str = "",
) -> str:
    """Uninstall the system/installer-managed Tesseract executable."""
    from .tesseract import find_tesseract_executable

    exe = find_tesseract_executable(custom_path, install_dir)
    if exe is None:
        raise OCRError("Tesseract is not installed.")

    if sys.platform == "win32":
        winget = shutil.which("winget")
        if winget:
            progress("Uninstalling Tesseract via winget…")
            try:
                run_command(
                    [winget, "uninstall", "--id", "UB-Mannheim.TesseractOCR", "-e", "--accept-source-agreements"],
                    cancel,
                    progress,
                )
            except OCRError:
                if cancel.is_set():
                    raise
        uninstaller = Path(exe).parent / "uninstall.exe"
        if Path(exe).exists() and uninstaller.is_file():
            shell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
            if not shell:
                raise OCRError("PowerShell is required to run the Tesseract uninstaller.")
            escaped = str(uninstaller).replace("'", "''")
            ps_cmd = (
                f"$p = Start-Process -FilePath '{escaped}' -ArgumentList '/S' -Wait -PassThru; "
                "if ($null -eq $p) { exit 1 }; exit $p.ExitCode"
            )
            progress("Running Tesseract uninstaller…")
            run_command([shell, "-NoProfile", "-NonInteractive", "-Command", ps_cmd], cancel, progress)
    elif sys.platform == "darwin":
        brew = shutil.which("brew") or next(
            (candidate for candidate in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if Path(candidate).is_file()),
            None,
        )
        if not brew:
            raise OCRError("Homebrew (brew) is required to uninstall Tesseract automatically on macOS.")
        progress("Uninstalling Tesseract via Homebrew…")
        run_command([brew, "uninstall", "tesseract"], cancel, progress)
    elif sys.platform.startswith("linux"):
        command = _linux_uninstall_command()
        if getattr(os, "geteuid", lambda: 1)() != 0:
            pkexec = shutil.which("pkexec")
            if not pkexec:
                raise OCRError("pkexec is required to uninstall Tesseract automatically on Linux.")
            command = [pkexec, *command]
        progress("Uninstalling Tesseract via your system package manager…")
        run_command(command, cancel, progress)
    else:
        raise OCRError("Automatic Tesseract uninstallation is supported on Windows, macOS, and Linux.")

    if Path(exe).exists():
        raise OCRError("Tesseract executable is still present. Remove the manual installation or clear Tesseract path.")

    progress("Tesseract uninstalled.")
    return exe


def install_tesseract(
    cancel: threading.Event,
    progress: Progress,
    *,
    install_dir: str = "",
    tessdata_dir: str = "",
) -> str:
    """Install Tesseract for the active desktop OS and ensure at least one language pack exists."""
    from .tesseract import TesseractOCRBackend

    if sys.platform == "win32":
        resolved = _install_tesseract_windows(cancel, progress, install_dir=install_dir)
    elif sys.platform == "darwin":
        resolved = _install_tesseract_macos(cancel, progress)
    elif sys.platform.startswith("linux"):
        resolved = _install_tesseract_linux(cancel, progress)
    else:
        raise OCRError(
            "Automatic Tesseract installation is supported on Windows, macOS, and Linux. "
            "Use Alternative manual setup."
        )

    if cancel.is_set():
        raise OCRError("Tesseract installation cancelled.")

    backend = TesseractOCRBackend(tesseract_path=resolved, install_dir=install_dir, tessdata_dir=tessdata_dir)
    if not backend.detect_languages():
        progress("No Tesseract language packs detected; downloading English (eng)…")
        download_tessdata_language("eng", cancel, progress, tessdata_dir)

    progress("Tesseract is ready.")
    return resolved
