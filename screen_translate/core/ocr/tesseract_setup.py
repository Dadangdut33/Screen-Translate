"""In-app Tesseract installation and tessdata language pack management."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pycountry
import requests

from .base import OCRError
from .catalog import (
    TESSDATA_CONTENTS_API_URL,
    default_ocr_directory,
    read_cached_languages,
    write_cached_languages,
    write_cached_versions,
)
from .download_progress import DownloadProgress, DownloadReporter
from .process import run_command

Progress = Callable[[str], None]
logger = logging.getLogger(__name__)

_TESSDATA_FAST_RAW_URL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main"
_UB_MANNHEIM_RELEASES_API = "https://api.github.com/repos/UB-Mannheim/tesseract/releases/latest"
_UB_MANNHEIM_RELEASES_LIST_API = "https://api.github.com/repos/UB-Mannheim/tesseract/releases?per_page=20"
_UB_MANNHEIM_RELEASE_TAG_API = "https://api.github.com/repos/UB-Mannheim/tesseract/releases/tags"
_HOMEBREW_TESSERACT_API = "https://formulae.brew.sh/api/formula/tesseract.json"
_VALID_LANG_RE = re.compile(r"^[A-Za-z0-9_]+$")
_TESSERACT_VERSION_NUM_RE = re.compile(r"\d+(?:\.\d+)+")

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


def available_tessdata_languages() -> list[str]:
    """Return cached dynamic ``tessdata_fast`` language codes when present, else offline seed."""
    cached, _groups, _fresh = read_cached_languages("Tesseract", max_age_seconds=None)
    return sorted(cached) if cached else list(TESSDATA_LANGUAGE_CODES)


def parse_tessdata_github_contents(items: object) -> list[str]:
    """Extract sorted ``*.traineddata`` stems from a GitHub repository contents payload."""
    if not isinstance(items, list):
        return []
    codes: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).strip()
        if not name.endswith(".traineddata") or name == "osd.traineddata":
            continue
        stem = name[: -len(".traineddata")]
        if _VALID_LANG_RE.match(stem):
            codes.add(stem)
    return sorted(codes)


def fetch_available_tessdata_languages(cancel: threading.Event | None = None) -> list[str]:
    """Fetch available ``.traineddata`` packs from ``tessdata_fast`` on GitHub and cache them."""
    if cancel is not None and cancel.is_set():
        raise OCRError("Tesseract language refresh cancelled.")
    try:
        response = requests.get(
            TESSDATA_CONTENTS_API_URL,
            timeout=10,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "Screen-Translate",
            },
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise OCRError(f"Could not fetch Tesseract language packs from GitHub: {exc}") from None
    if cancel is not None and cancel.is_set():
        raise OCRError("Tesseract language refresh cancelled.")
    codes = parse_tessdata_github_contents(payload)
    if not codes:
        raise OCRError("No Tesseract language packs found in upstream tessdata_fast repository.")
    write_cached_languages("Tesseract", codes)
    logger.debug("Fetched %d Tesseract language packs from tessdata_fast", len(codes))
    return codes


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
    *,
    report: DownloadReporter | None = None,
) -> Path:
    """Download a single ``.traineddata`` file from ``tessdata_fast``."""
    code = language.strip()
    if not code or not _VALID_LANG_RE.match(code):
        raise OCRError(f"Unsupported Tesseract language pack: {language}")

    target_dir = _resolve_tessdata_dir(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / ".screen-translate-tessdata").touch()
    destination = target_dir / f"{code}.traineddata"
    temporary = target_dir / f"{code}.traineddata.tmp"
    url = f"{_TESSDATA_FAST_RAW_URL}/{code}.traineddata"
    logger.debug("Downloading Tesseract tessdata '%s' from %s to %s", code, url, destination)

    progress(f"Downloading Tesseract language pack '{code}'…")
    deadline = time.monotonic() + 300
    max_bytes = 128 * 1024 * 1024
    try:
        with requests.get(url, stream=True, timeout=(10, 20)) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            downloaded = 0
            last_report = 0.0
            started = time.monotonic()
            if report is not None:
                report(DownloadProgress(f"Language pack '{code}'", 0, total))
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
                        if report is not None:
                            speed = downloaded / max(now - started, 0.001)
                            report(DownloadProgress(f"Language pack '{code}'", downloaded, total, speed_bps=speed))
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
    if report is not None:
        report(DownloadProgress(f"Language pack '{code}'", downloaded, total))
    return destination


def download_all_tessdata_languages(
    cancel: threading.Event,
    progress: Progress,
    directory: Path | str | None = None,
    *,
    report: DownloadReporter | None = None,
) -> int:
    """Download all supported ``tessdata_fast`` language packs that are not yet cached."""
    target_dir = _resolve_tessdata_dir(directory)
    existing = set(installed_app_tessdata_languages(target_dir))
    available = available_tessdata_languages()
    total = len(available)
    downloaded = 0
    for idx, code in enumerate(available, start=1):
        if cancel.is_set():
            raise OCRError("Tesseract language download cancelled.")
        if code in existing:
            continue
        progress(f"[{idx}/{total}] Downloading Tesseract language pack '{code}'…")
        if report is None:
            download_tessdata_language(code, cancel, progress, target_dir)
        else:
            download_tessdata_language(code, cancel, progress, target_dir, report=report)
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


def delete_app_tessdata_language(language: str, directory: Path | str | None = None) -> None:
    """Delete one language pack only from a marked app-managed tessdata directory."""
    code = language.strip()
    if not code or not _VALID_LANG_RE.match(code):
        raise OCRError(f"Unsupported Tesseract language pack: {language}")
    target_dir = _resolve_tessdata_dir(directory).resolve()
    marker = target_dir / ".screen-translate-tessdata"
    if not marker.is_file() or target_dir == Path(target_dir.anchor):
        raise OCRError("This directory is not an app-managed tessdata cache; no files were deleted.")
    pack = target_dir / f"{code}.traineddata"
    if not pack.is_file():
        raise OCRError(f"The app-managed Tesseract language pack '{code}' was not found.")
    logger.info("Deleted Tesseract language pack '%s' at %s", code, pack)
    pack.unlink()
    (target_dir / f"{code}.traineddata.tmp").unlink(missing_ok=True)
    if not any(target_dir.glob("*.traineddata")):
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


def _find_windows_uninstaller(directory: Path) -> Path | None:
    for name in ("tesseract-uninstall.exe", "uninstall.exe"):
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def _windows_start_menu_tesseract_dir() -> Path | None:
    app_data = os.environ.get("APPDATA", "")
    if not app_data:
        return None
    return Path(app_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Tesseract-OCR"


def _relocate_windows_start_menu_shortcuts(
    shell: str, staging_dir: Path, target_dir: Path, cancel: threading.Event, progress: Progress
) -> None:
    sm_dir = _windows_start_menu_tesseract_dir()
    if sm_dir is None or not sm_dir.is_dir():
        return
    sm_escaped = str(sm_dir).replace("'", "''")
    src_escaped = str(staging_dir).rstrip("\\/").replace("'", "''")
    dst_escaped = str(target_dir).rstrip("\\/").replace("'", "''")
    ps_cmd = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sm = '{sm_escaped}'; $src = '{src_escaped}'; $dst = '{dst_escaped}'; "
        "Get-ChildItem -LiteralPath $sm -Filter '*.lnk' -ErrorAction SilentlyContinue | ForEach-Object { "
        "$s = $ws.CreateShortcut($_.FullName); "
        "$tp = [string]$s.TargetPath; $wd = [string]$s.WorkingDirectory; $ic = [string]$s.IconLocation; "
        "$matchesSrc = ($tp.StartsWith($src, [System.StringComparison]::OrdinalIgnoreCase) -or "
        "$wd.StartsWith($src, [System.StringComparison]::OrdinalIgnoreCase)); "
        "if ($matchesSrc) { "
        "if ($_.Name -ieq 'Uninstall.lnk' -or $tp -match 'uninstall\\.exe$') { "
        "Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue "
        "} else { "
        "if ($tp.StartsWith($src, [System.StringComparison]::OrdinalIgnoreCase)) { $s.TargetPath = $dst + $tp.Substring($src.Length) }; "
        "if ($wd.StartsWith($src, [System.StringComparison]::OrdinalIgnoreCase)) { $s.WorkingDirectory = $dst + $wd.Substring($src.Length) }; "
        "if ($ic.StartsWith($src, [System.StringComparison]::OrdinalIgnoreCase)) { $s.IconLocation = $dst + $ic.Substring($src.Length) }; "
        "$s.Save() } } }"
    )
    try:
        run_command([shell, "-NoProfile", "-NonInteractive", "-Command", ps_cmd], cancel, progress)
    except OCRError:
        pass


def _cleanup_windows_start_menu_shortcuts(
    shell: str, install_parent: Path, cancel: threading.Event, progress: Progress
) -> None:
    sm_dir = _windows_start_menu_tesseract_dir()
    if sm_dir is None or not sm_dir.is_dir():
        return
    sm_escaped = str(sm_dir).replace("'", "''")
    parent_escaped = str(install_parent).rstrip("\\/").replace("'", "''")
    ps_cmd = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sm = '{sm_escaped}'; $dir = '{parent_escaped}'; "
        "$links = @(Get-ChildItem -LiteralPath $sm -Filter '*.lnk' -ErrorAction SilentlyContinue); "
        "$belongs = $false; "
        "foreach ($l in $links) { "
        "$s = $ws.CreateShortcut($l.FullName); "
        "$tp = [string]$s.TargetPath; $wd = [string]$s.WorkingDirectory; "
        "if ($tp.StartsWith($dir, [System.StringComparison]::OrdinalIgnoreCase) -or "
        "$wd.StartsWith($dir, [System.StringComparison]::OrdinalIgnoreCase)) { $belongs = $true; break } "
        "}; "
        "if ($belongs) { Remove-Item -LiteralPath $sm -Recurse -Force -ErrorAction SilentlyContinue }"
    )
    try:
        run_command([shell, "-NoProfile", "-NonInteractive", "-Command", ps_cmd], cancel, progress)
    except OCRError:
        pass


def _run_windows_uninstaller(
    shell: str, uninstaller: Path, cancel: threading.Event, progress: Progress
) -> None:
    install_parent = uninstaller.parent
    escaped = str(uninstaller).replace("'", "''")
    parent_escaped = str(install_parent).replace("'", "''")
    ps_cmd = (
        f"$p = Start-Process -FilePath '{escaped}' -ArgumentList '/S _?={parent_escaped}' -Wait -PassThru; "
        "if ($null -eq $p) { exit 1 }; exit $p.ExitCode"
    )
    progress("Running Tesseract uninstaller…")
    run_command([shell, "-NoProfile", "-NonInteractive", "-Command", ps_cmd], cancel, progress)
    if uninstaller.exists():
        try:
            uninstaller.unlink()
        except OSError:
            pass
    try:
        install_parent.rmdir()
    except OSError:
        pass
    _cleanup_windows_start_menu_shortcuts(shell, install_parent, cancel, progress)


def _windows_staging_candidates() -> list[Path]:
    candidates: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Tesseract-OCR")
    candidates.extend(
        [
            Path(r"C:\Program Files\Tesseract-OCR"),
            Path(r"C:\Program Files (x86)\Tesseract-OCR"),
            Path.home() / "AppData" / "Local" / "Programs" / "Tesseract-OCR",
        ]
    )
    return candidates


def _copy_portable_tesseract(source_dir: Path, target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for child in source_dir.iterdir():
        if child.name.lower() in {"tesseract-uninstall.exe", "uninstall.exe"}:
            continue
        dest = target_dir / child.name
        if child.is_dir():
            shutil.copytree(child, dest, dirs_exist_ok=True)
            copied.append(child.name)
        elif child.is_file():
            shutil.copy2(child, dest)
            copied.append(child.name)
    (target_dir / ".screen-translate-tesseract").write_text(json.dumps(copied), encoding="utf-8")


def _remove_portable_tesseract(install_parent: Path) -> None:
    marker = install_parent / ".screen-translate-tesseract"
    try:
        entries = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        entries = []
    if isinstance(entries, list) and entries:
        for name in entries:
            if not isinstance(name, str) or not name or Path(name).name != name:
                continue
            target = install_parent / name
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.is_file():
                target.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        try:
            install_parent.rmdir()
        except OSError:
            pass
    elif install_parent != Path(install_parent.anchor):
        shutil.rmtree(install_parent)


def _normalize_version_tuple(version: str) -> tuple[int, ...]:
    cleaned = version.strip().lstrip("vV")
    match = _TESSERACT_VERSION_NUM_RE.search(cleaned)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(0).split("."))


def _compare_tesseract_versions(left: str, right: str) -> int:
    lt = _normalize_version_tuple(left)
    rt = _normalize_version_tuple(right)
    if not lt or not rt:
        return 0 if left.strip().lstrip("vV") == right.strip().lstrip("vV") else -1
    max_len = max(len(lt), len(rt))
    lt_pad = lt + (0,) * (max_len - len(lt))
    rt_pad = rt + (0,) * (max_len - len(rt))
    return -1 if lt_pad < rt_pad else (1 if lt_pad > rt_pad else 0)


def installed_tesseract_version(custom_path: str = "", install_dir: str = "") -> str:
    """Return the installed Tesseract version string, or empty if unavailable."""
    from .tesseract import find_tesseract_executable

    exe = find_tesseract_executable(custom_path, install_dir)
    if exe is None:
        return ""
    try:
        result = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    output = (result.stdout or result.stderr or "").strip()
    if not output:
        return ""
    first_line = output.splitlines()[0].strip()
    parts = first_line.split()
    return parts[1] if len(parts) >= 2 and parts[0].lower() == "tesseract" else first_line


def _linux_candidate_version() -> str:
    queries: tuple[tuple[str, list[str], str], ...] = (
        ("apt-cache", ["apt-cache", "policy", "tesseract-ocr"], r"Candidate:\s*(\S+)"),
        ("dnf", ["dnf", "info", "tesseract"], r"Version\s*:\s*(\S+)"),
        ("pacman", ["pacman", "-Si", "tesseract"], r"Version\s*:\s*(\S+)"),
        ("zypper", ["zypper", "info", "tesseract-ocr"], r"Version\s*:\s*(\S+)"),
        ("apk", ["apk", "policy", "tesseract-ocr"], r"(\d+(?:\.\d+)+[^\s]*)"),
    )
    for binary, command, pattern in queries:
        resolved = shutil.which(binary)
        if not resolved:
            continue
        try:
            res = subprocess.run(
                [resolved, *command[1:]],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            match = re.search(pattern, res.stdout or "")
            if match and match.group(1) != "(none)":
                return match.group(1)
        except (OSError, subprocess.SubprocessError):
            continue
    return ""


def fetch_available_tesseract_versions(cancel: threading.Event | None = None) -> list[str]:
    """Fetch available Tesseract versions for the active OS."""
    if cancel is not None and cancel.is_set():
        raise OCRError("OCR operation cancelled.")

    if sys.platform == "win32":
        try:
            response = requests.get(
                _UB_MANNHEIM_RELEASES_LIST_API,
                headers={"Accept": "application/vnd.github+json"},
                timeout=15,
            )
            response.raise_for_status()
            releases = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise OCRError(f"Could not check Tesseract releases on GitHub: {exc}") from None
        if cancel is not None and cancel.is_set():
            raise OCRError("OCR operation cancelled.")
        tags: list[str] = []
        if isinstance(releases, list):
            for release in releases:
                if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
                    continue
                tag = str(release.get("tag_name", "")).strip()
                assets = release.get("assets", [])
                if not tag or not isinstance(assets, list):
                    continue
                if any(
                    isinstance(a, dict)
                    and str(a.get("name", "")).lower().endswith(".exe")
                    and "setup" in str(a.get("name", "")).lower()
                    for a in assets
                ):
                    tags.append(tag)
        if tags:
            write_cached_versions("Tesseract", tags, tags[0])
        return tags

    if sys.platform == "darwin":
        try:
            response = requests.get(_HOMEBREW_TESSERACT_API, timeout=10)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise OCRError(f"Could not check Homebrew Tesseract formula: {exc}") from None
        stable = str(payload.get("versions", {}).get("stable", "")).strip() if isinstance(payload, dict) else ""
        if stable:
            write_cached_versions("Tesseract", [stable], stable)
            return [stable]
        return []

    if sys.platform.startswith("linux"):
        candidate = _linux_candidate_version()
        if candidate:
            write_cached_versions("Tesseract", [candidate], candidate)
            return [candidate]
        return []

    return []


def check_tesseract_update(
    cancel: threading.Event,
    progress: Progress,
    *,
    custom_path: str = "",
    install_dir: str = "",
    target_version: str = "latest",
) -> dict[str, object]:
    """Check available Tesseract versions and compare against the installed executable."""
    progress("Checking available Tesseract versions…")
    installed = installed_tesseract_version(custom_path, install_dir)
    versions = fetch_available_tesseract_versions(cancel)
    latest = versions[0] if versions else ""
    requested = target_version.strip() or "latest"
    target = latest if requested == "latest" else requested
    if not installed or not target:
        update_available = False
    elif requested == "latest":
        update_available = _compare_tesseract_versions(installed, latest) < 0
    else:
        update_available = _compare_tesseract_versions(installed, target) != 0
    progress(f"Tesseract: installed {installed or 'none'}, latest {latest or 'unknown'}.")
    return {
        "installed_version": installed,
        "latest_version": latest,
        "target_version": target,
        "available_versions": versions,
        "update_available": update_available,
    }


def _install_tesseract_windows_direct(
    cancel: threading.Event,
    progress: Progress,
    install_dir: str = "",
    *,
    version: str = "latest",
) -> str:
    from .tesseract import find_tesseract_executable

    requested = version.strip() or "latest"
    api_url = (
        _UB_MANNHEIM_RELEASES_API
        if requested == "latest"
        else f"{_UB_MANNHEIM_RELEASE_TAG_API}/{requested}"
    )
    progress(
        "Checking latest Windows Tesseract installer…"
        if requested == "latest"
        else f"Checking Windows Tesseract installer for {requested}…"
    )
    try:
        release = requests.get(
            api_url,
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

    cleaned_dir = install_dir.strip()
    resolved_target = Path(cleaned_dir).expanduser().resolve() if cleaned_dir else None
    preexisting_staging = {p.resolve() for p in _windows_staging_candidates() if (p / "tesseract.exe").is_file()}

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
        # UB-Mannheim's NSIS MultiUser macro ignores /D= in silent mode; for custom folders we
        # stage via /CurrentUser /S, copy the portable runtime, then clean up the staged install.
        arg_expr = "'/CurrentUser /S'" if resolved_target is not None else "'/S'"
        ps_cmd = (
            f"$p = Start-Process -FilePath '{escaped}' -ArgumentList {arg_expr} -Wait -PassThru; "
            "if ($null -eq $p) { exit 1 }; exit $p.ExitCode"
        )
        progress("Running Tesseract installer (accept the Windows prompt if shown)…")
        run_command([shell, "-NoProfile", "-NonInteractive", "-Command", ps_cmd], cancel, progress)

    if resolved_target is not None:
        expected_exe = resolved_target / "tesseract.exe"
        if not expected_exe.is_file():
            staging_dir = next(
                (p for p in _windows_staging_candidates() if p.resolve() not in preexisting_staging and (p / "tesseract.exe").is_file()),
                None,
            ) or next((p for p in _windows_staging_candidates() if (p / "tesseract.exe").is_file()), None)
            if staging_dir is None:
                raise OCRError(
                    f"Tesseract installer finished, but tesseract.exe was not found to copy into '{resolved_target}'."
                )
            progress(f"Installing portable Tesseract runtime to {resolved_target}…")
            _copy_portable_tesseract(staging_dir, resolved_target)
            if staging_dir.resolve() not in preexisting_staging:
                _relocate_windows_start_menu_shortcuts(shell, staging_dir, resolved_target, cancel, progress)
                if uninstaller := _find_windows_uninstaller(staging_dir):
                    try:
                        _run_windows_uninstaller(shell, uninstaller, cancel, progress)
                    except OCRError:
                        pass
        if not expected_exe.is_file():
            raise OCRError(
                f"Tesseract installer finished, but tesseract.exe was not found in '{resolved_target}'. "
                "Use Browse… in manual setup if you installed it to another folder."
            )
        return str(expected_exe)

    resolved = find_tesseract_executable()
    if resolved is None:
        raise OCRError(
            "Tesseract installer finished, but tesseract.exe was not found. "
            "Use Browse… in manual setup if you installed it to a custom folder."
        )
    return resolved


def _install_tesseract_windows(
    cancel: threading.Event,
    progress: Progress,
    install_dir: str = "",
    *,
    version: str = "latest",
) -> str:
    from .tesseract import find_tesseract_executable

    cleaned_dir = install_dir.strip()
    requested = version.strip() or "latest"
    if cleaned_dir or requested != "latest":
        # winget ignores --location and specific release tags for UB-Mannheim.TesseractOCR;
        # use the official UB-Mannheim installer directly.
        return _install_tesseract_windows_direct(cancel, progress, install_dir=cleaned_dir, version=requested)

    winget = shutil.which("winget")
    if winget:
        already_installed = find_tesseract_executable() is not None
        progress("Updating Tesseract via winget…" if already_installed else "Installing Tesseract via winget…")
        verb = "upgrade" if already_installed else "install"
        cmd = [
            winget,
            verb,
            "--id",
            "UB-Mannheim.TesseractOCR",
            "-e",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ]
        try:
            run_command(cmd, cancel, progress)
            if resolved := find_tesseract_executable():
                return resolved
        except OCRError:
            if cancel.is_set():
                raise
            if not already_installed:
                if resolved := find_tesseract_executable():
                    return resolved
            progress("winget setup did not complete; falling back to the official Windows installer…")

    return _install_tesseract_windows_direct(cancel, progress, install_dir="", version="latest")


def _install_tesseract_macos(cancel: threading.Event, progress: Progress, *, version: str = "latest") -> str:
    from .tesseract import find_tesseract_executable

    requested = version.strip() or "latest"
    if requested != "latest":
        raise OCRError("Homebrew only supports installing the latest Tesseract formula. Select 'Latest'.")

    brew = shutil.which("brew") or next(
        (candidate for candidate in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if Path(candidate).is_file()),
        None,
    )
    if not brew:
        raise OCRError(
            "Homebrew (brew) was not found. Install Homebrew or use Alternative manual setup to install Tesseract."
        )
    already_installed = find_tesseract_executable() is not None
    if already_installed:
        progress("Updating Tesseract via Homebrew…")
        try:
            run_command([brew, "upgrade", "tesseract", "tesseract-lang"], cancel, progress)
        except OCRError:
            if cancel.is_set():
                raise
            # `brew upgrade` exits cleanly or warns if already latest; ensure install if partial.
            run_command([brew, "install", "tesseract", "tesseract-lang"], cancel, progress)
    else:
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
        ("apk", ["apk", "add", "--upgrade", "tesseract-ocr", "tesseract-ocr-data-eng"]),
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


def _install_tesseract_linux(cancel: threading.Event, progress: Progress, *, version: str = "latest") -> str:
    from .tesseract import find_tesseract_executable

    requested = version.strip() or "latest"
    if requested != "latest":
        raise OCRError("Linux package managers install the repository's latest Tesseract package. Select 'Latest'.")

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
    logger.info("Uninstalling Tesseract from %s", exe)

    if sys.platform == "win32":
        exe_path = Path(exe)
        install_parent = exe_path.parent
        marker = install_parent / ".screen-translate-tesseract"
        if marker.is_file() and install_parent != Path(install_parent.anchor):
            progress("Removing portable Tesseract runtime…")
            _remove_portable_tesseract(install_parent)
            if shell := (shutil.which("powershell.exe") or shutil.which("pwsh.exe")):
                _cleanup_windows_start_menu_shortcuts(shell, install_parent, cancel, progress)
        else:
            uninstaller = _find_windows_uninstaller(install_parent)
            use_direct_uninstaller = bool((custom_path.strip() or install_dir.strip()) and uninstaller is not None)
            winget = None if use_direct_uninstaller else shutil.which("winget")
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
            if exe_path.exists() and uninstaller is not None:
                shell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
                if not shell:
                    raise OCRError("PowerShell is required to run the Tesseract uninstaller.")
                _run_windows_uninstaller(shell, uninstaller, cancel, progress)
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
    version: str = "latest",
) -> str:
    """Install Tesseract for the active desktop OS and ensure at least one language pack exists."""
    from .tesseract import TesseractOCRBackend

    logger.info("Starting Tesseract installation (platform=%s version=%s)", sys.platform, version)

    if sys.platform == "win32":
        resolved = _install_tesseract_windows(cancel, progress, install_dir=install_dir, version=version)
    elif sys.platform == "darwin":
        resolved = _install_tesseract_macos(cancel, progress, version=version)
    elif sys.platform.startswith("linux"):
        resolved = _install_tesseract_linux(cancel, progress, version=version)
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
