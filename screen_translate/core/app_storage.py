"""App-wide disk usage scanner and safe cleanup helpers for Settings → Storage."""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from platformdirs import user_data_dir

from screen_translate.config.database import resolve_database_path
from screen_translate.config.settings import (
    active_settings_path,
    resolve_log_directory,
    resolve_saved_images_directory,
    resolve_settings_directory,
)
from screen_translate.core.ocr.catalog import default_ocr_directory
from screen_translate.core.ocr.tesseract_setup import default_tessdata_directory
from screen_translate.core.ocr.uv_runtime import (
    default_model_base_directory,
    default_runtime_base_directory,
    uv_directory,
)
from screen_translate.core.ocr_images import (
    OCR_IMAGE_MANIFEST_PATH,
    clear_all_captured_images,
)
from screen_translate.core.pronunciation import pronunciation_cache_dir
from screen_translate.core.reader.documents import resolve_reader_root
from screen_translate.core.reader.speech import audio_usage
from screen_translate.core.reader.storage import StorageCategoryUsage, format_bytes
from screen_translate.core.translation.argos_backend import (
    default_argos_package_dir,
)
from screen_translate.core.translation.libretranslate_local import (
    default_local_libretranslate_dir,
)
from screen_translate.core.tts.catalog import default_tts_directory
from screen_translate.core.tts.runtime import (
    default_tts_model_base,
    default_tts_runtime_base,
)
from screen_translate.ui.update_check import (
    clear_update_cache,
    update_cache_directory,
    update_cache_stats,
)

if TYPE_CHECKING:
    from screen_translate.config.settings import SettingsManager

logger = logging.getLogger(__name__)

_OCR_METADATA_CACHE_FILES: tuple[str, ...] = (
    "ocr_languages_cache.json",
    "ocr_versions_cache.json",
    "ocr_models_cache.json",
)


@dataclass(frozen=True)
class CleanupTarget:
    """One cleanable storage bucket displayed on the Settings → Storage page."""

    key: str
    label: str
    description: str
    size_bytes: int
    file_count: int
    primary_path: Path | None
    safe_auto: bool = True
    confirm_message: str = ""

    def count_text(self) -> str:
        noun = "file" if self.file_count == 1 else "files"
        return f"{self.file_count:,} {noun}"


@dataclass(frozen=True)
class AppStorageSummary:
    """Aggregated disk usage breakdown and cleanup targets across Screen Translate."""

    total_bytes: int
    categories: tuple[StorageCategoryUsage, ...]
    cleanup_targets: tuple[CleanupTarget, ...]

    @property
    def safe_reclaimable_bytes(self) -> int:
        return sum(t.size_bytes for t in self.cleanup_targets if t.safe_auto)

    @property
    def total_reclaimable_bytes(self) -> int:
        return sum(t.size_bytes for t in self.cleanup_targets)


def _norm_key(path: Path | str) -> str:
    """Return a normalized canonical path key for directory-level deduplication."""
    try:
        resolved = os.path.realpath(str(path))
    except OSError:
        resolved = os.path.abspath(str(path))
    return os.path.normcase(resolved)


def _scandir_stats(
    root: Path,
    seen_dirs: set[str],
    seen_files: set[str],
    *,
    skip_keys: set[str] | None = None,
) -> tuple[int, int]:
    """Fast directory/file size scanner using ``os.scandir`` with directory-level deduplication.

    Avoids per-file ``Path.resolve()`` and extra ``stat()`` syscalls (huge speedup on Windows
    when scanning Python virtual environments with tens of thousands of files).
    """
    try:
        st = os.lstat(root)
    except OSError:
        return (0, 0)
    if os.path.islink(root):
        return (0, 0)

    root_key = _norm_key(root)
    if skip_keys and root_key in skip_keys:
        return (0, 0)

    if not os.path.isdir(root):
        if root_key in seen_files:
            return (0, 0)
        seen_files.add(root_key)
        return (int(st.st_size), 1)

    if root_key in seen_dirs:
        return (0, 0)
    seen_dirs.add(root_key)

    total_bytes = 0
    file_count = 0
    stack: list[str] = [str(root)]
    has_skips = bool(skip_keys)

    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            dkey = os.path.normcase(entry.path)
                            if (has_skips and skip_keys and dkey in skip_keys) or dkey in seen_dirs:
                                continue
                            seen_dirs.add(dkey)
                            stack.append(entry.path)
                        else:
                            if has_skips and skip_keys and os.path.normcase(entry.path) in skip_keys:
                                continue
                            # On Windows, DirEntry.stat(follow_symlinks=False) reads cached
                            # WIN32_FIND_DATA with zero extra syscalls.
                            total_bytes += int(entry.stat(follow_symlinks=False).st_size)
                            file_count += 1
                    except OSError:
                        continue
        except OSError:
            continue

    return (total_bytes, file_count)


def _sum_paths(
    paths: list[Path],
    seen_dirs: set[str],
    seen_files: set[str],
    *,
    skip_keys: set[str] | None = None,
) -> tuple[int, int]:
    total_b = 0
    total_c = 0
    # Scan deeper/more-specific paths first or deduplicate roots cleanly via seen_dirs
    for p in paths:
        b, c = _scandir_stats(p, seen_dirs, seen_files, skip_keys=skip_keys)
        total_b += b
        total_c += c
    return (total_b, total_c)


def _metadata_cache_files() -> list[Path]:
    ocr_dir = default_ocr_directory()
    tts_cache = default_tts_directory() / "cache"
    files: list[Path] = [ocr_dir / name for name in _OCR_METADATA_CACHE_FILES]
    if tts_cache.is_dir():
        try:
            for entry in tts_cache.iterdir():
                if entry.is_file() and not entry.is_symlink() and entry.suffix.lower() == ".json":
                    files.append(entry)
        except OSError:
            pass
    return files


def _tts_runtime_and_model_paths() -> list[Path]:
    paths: list[Path] = [default_tts_directory()]
    rt_base = default_tts_runtime_base()
    if rt_base.is_dir():
        try:
            for entry in rt_base.iterdir():
                if entry.is_dir() and entry.name.lower().startswith(("kokoro", "piper")):
                    paths.append(entry)
        except OSError:
            pass
    m_base = default_tts_model_base()
    if m_base.is_dir():
        try:
            for entry in m_base.iterdir():
                if entry.is_dir() and entry.name.lower().startswith(("kokoro", "piper")):
                    paths.append(entry)
        except OSError:
            pass
    return paths


def _translation_paths() -> list[Path]:
    paths: list[Path] = [
        default_argos_package_dir(),
        Path(user_data_dir("argos-translate")) / "packages",
        default_local_libretranslate_dir(),
    ]
    rt_base = default_runtime_base_directory()
    if rt_base.is_dir():
        try:
            for entry in rt_base.iterdir():
                if entry.is_dir() and entry.name.lower().startswith("argos-translate"):
                    paths.append(entry)
        except OSError:
            pass
    return paths


def _ocr_paths(settings: SettingsManager) -> list[Path]:
    custom_uv = str(settings.get("uv_directory", "") or "").strip() or None
    paths: list[Path] = [
        default_ocr_directory(),
        uv_directory(custom_uv),
        default_runtime_base_directory(),
        default_model_base_directory(),
        default_tessdata_directory(),
    ]
    custom_tess = str(settings.get("tesseract_tessdata_dir", "") or "").strip()
    if custom_tess:
        paths.append(Path(custom_tess))
    ocr_models_cfg = settings.get("ocr_models_by_engine", {})
    if isinstance(ocr_models_cfg, dict):
        for entry in ocr_models_cfg.values():
            if isinstance(entry, dict):
                mdir = str(entry.get("model_directory", "") or "").strip()
                if mdir:
                    paths.append(Path(mdir))
    return paths


def scan_app_storage(settings: SettingsManager) -> AppStorageSummary:
    """Scan all Screen Translate data, runtime, model, and cache directories."""
    seen_dirs: set[str] = set()
    seen_files: set[str] = set()
    settings_dir = resolve_settings_directory()
    reader_root = resolve_reader_root(settings)
    reader_speech_dir = reader_root / "speech"
    log_dir = resolve_log_directory()
    pron_dir = pronunciation_cache_dir()
    captured_dir = resolve_saved_images_directory()
    legacy_captured_dir = Path(user_data_dir("screen-translate", "Dadangdut33")) / "captured"
    backups_dir = settings_dir / "backups"
    metadata_files = _metadata_cache_files()
    tts_cache_dir = default_tts_directory() / "cache"

    # Measure specific cleanable/cache buckets first so shared parent folders never double-count them.
    upd_bytes, upd_count = update_cache_stats()
    upd_root = update_cache_directory()
    if upd_root.exists():
        seen_dirs.add(_norm_key(upd_root))

    meta_bytes, meta_count = _sum_paths(metadata_files, seen_dirs, seen_files)
    log_bytes, log_count = _scandir_stats(log_dir, seen_dirs, seen_files)
    pron_bytes, pron_count = _scandir_stats(pron_dir, seen_dirs, seen_files)
    speech_bytes, speech_count = _scandir_stats(reader_speech_dir, seen_dirs, seen_files)
    audio_cache_bytes = pron_bytes + speech_bytes
    audio_cache_count = pron_count + speech_count
    caches_bytes = log_bytes + audio_cache_bytes + meta_bytes
    caches_count = log_count + audio_cache_count + meta_count

    cap_paths = [captured_dir]
    if _norm_key(legacy_captured_dir) != _norm_key(captured_dir):
        cap_paths.append(legacy_captured_dir)
    cap_bytes, cap_count = _sum_paths(cap_paths, seen_dirs, seen_files)

    # Reader library & books (excluding speech cache already counted)
    reader_paths = [reader_root, settings_dir / "reader.db"]
    reader_bytes, reader_count = _sum_paths(
        reader_paths,
        seen_dirs,
        seen_files,
        skip_keys={_norm_key(reader_speech_dir)},
    )

    # Translation runtimes & models (counted before OCR so shared uv runtime/model bases split accurately)
    trans_bytes, trans_count = _sum_paths(_translation_paths(), seen_dirs, seen_files)

    # TTS runtimes & models (excluding cache/ already counted)
    tts_bytes, tts_count = _sum_paths(
        _tts_runtime_and_model_paths(),
        seen_dirs,
        seen_files,
        skip_keys={_norm_key(tts_cache_dir)},
    )

    # OCR runtimes, uv, models, tessdata
    ocr_skip = {_norm_key(p) for p in metadata_files}
    ocr_bytes, ocr_count = _sum_paths(_ocr_paths(settings), seen_dirs, seen_files, skip_keys=ocr_skip)

    # App data, SQLite DB, settings, backups, legacy manifests
    settings_file = active_settings_path()
    db_path = resolve_database_path(settings_file)
    backup_bytes, backup_count = _scandir_stats(backups_dir, seen_dirs, seen_files)
    app_data_paths = [
        db_path,
        db_path.with_name(db_path.name + "-wal"),
        db_path.with_name(db_path.name + "-shm"),
        settings_file,
        Path(user_data_dir("screen-translate", "Dadangdut33")) / "history.json",
        OCR_IMAGE_MANIFEST_PATH,
    ]
    core_data_bytes, core_data_count = _sum_paths(app_data_paths, seen_dirs, seen_files)
    app_data_bytes = core_data_bytes + backup_bytes
    app_data_count = core_data_count + backup_count

    categories = (
        StorageCategoryUsage(
            key="ocr",
            label="OCR Runtimes & Models",
            color="#2563EB",
            size_bytes=ocr_bytes,
            item_count=ocr_count,
            unit_label="file",
        ),
        StorageCategoryUsage(
            key="translation",
            label="Translation Runtimes & Models",
            color="#7C3AED",
            size_bytes=trans_bytes,
            item_count=trans_count,
            unit_label="file",
        ),
        StorageCategoryUsage(
            key="reader",
            label="Reader Library & Books",
            color="#16A34A",
            size_bytes=reader_bytes,
            item_count=reader_count,
            unit_label="file",
        ),
        StorageCategoryUsage(
            key="tts",
            label="TTS Runtimes & Models",
            color="#0D9488",
            size_bytes=tts_bytes,
            item_count=tts_count,
            unit_label="file",
        ),
        StorageCategoryUsage(
            key="captured_images",
            label="Captured OCR Images",
            color="#D97706",
            size_bytes=cap_bytes,
            item_count=cap_count,
            unit_label="file",
        ),
        StorageCategoryUsage(
            key="app_data",
            label="App Database & Backups",
            color="#64748B",
            size_bytes=app_data_bytes,
            item_count=app_data_count,
            unit_label="file",
        ),
        StorageCategoryUsage(
            key="update_cache",
            label="Update Download Cache",
            color="#EC4899",
            size_bytes=upd_bytes,
            item_count=upd_count,
            unit_label="file",
        ),
        StorageCategoryUsage(
            key="caches",
            label="Logs & Temp Caches",
            color="#EA580C",
            size_bytes=caches_bytes,
            item_count=caches_count,
            unit_label="file",
        ),
    )

    cleanup_targets = (
        CleanupTarget(
            key="update_cache",
            label="Update Download Cache",
            description="Cached installers and archives from in-app updates (re-downloaded if needed).",
            size_bytes=upd_bytes,
            file_count=upd_count,
            primary_path=update_cache_directory(),
            safe_auto=True,
        ),
        CleanupTarget(
            key="audio_cache",
            label="Audio & Speech Caches",
            description="Pronunciation audio clips and Reader read-aloud WAV cache (regenerated on demand).",
            size_bytes=audio_cache_bytes,
            file_count=audio_cache_count,
            primary_path=pron_dir if pron_dir.exists() else reader_speech_dir,
            safe_auto=True,
        ),
        CleanupTarget(
            key="metadata_cache",
            label="Catalog Metadata Caches",
            description="Cached OCR & TTS language/version JSON catalogs (refreshed automatically).",
            size_bytes=meta_bytes,
            file_count=meta_count,
            primary_path=default_ocr_directory(),
            safe_auto=True,
        ),
        CleanupTarget(
            key="logs",
            label="Application Logs",
            description="Rotating app log files and crash dumps (active log file is kept if locked).",
            size_bytes=log_bytes,
            file_count=log_count,
            primary_path=log_dir,
            safe_auto=True,
        ),
        CleanupTarget(
            key="captured_images",
            label="Captured OCR Images",
            description="Saved screenshots from OCR captures and gallery records.",
            size_bytes=cap_bytes,
            file_count=cap_count,
            primary_path=captured_dir,
            safe_auto=False,
            confirm_message=(
                "Delete all saved OCR capture screenshots and clear the OCR Images gallery?\n\n"
                "This cannot be undone."
            ),
        ),
        CleanupTarget(
            key="migration_backups",
            label="Migration Safety Backups",
            description="Automatic pre-SQLite migration snapshots kept under the backups folder.",
            size_bytes=backup_bytes,
            file_count=backup_count,
            primary_path=backups_dir,
            safe_auto=False,
            confirm_message=(
                "Delete all pre-SQLite migration backup files?\n\n"
                "Only delete these if your current database is working normally."
            ),
        ),
    )

    total_bytes = sum(cat.size_bytes for cat in categories)
    return AppStorageSummary(
        total_bytes=total_bytes,
        categories=categories,
        cleanup_targets=cleanup_targets,
    )


def _delete_dir_files(directory: Path) -> tuple[int, int]:
    """Delete files inside *directory* (best-effort; skips locked files on Windows)."""
    if not directory.is_dir():
        return (0, 0)
    removed = 0
    freed = 0
    for child in list(directory.iterdir()):
        if child.is_symlink():
            continue
        if child.is_file():
            try:
                size = int(child.stat().st_size)
                child.unlink()
                removed += 1
                freed += size
            except OSError:
                continue
        elif child.is_dir():
            b, c = _scandir_stats(child, set(), set())
            try:
                shutil.rmtree(child)
                removed += c
                freed += b
            except OSError:
                continue
    return (removed, freed)


def clean_storage_target(target_key: str, settings: SettingsManager) -> tuple[int, int]:
    """Clean one storage target by key. Returns ``(removed_files, freed_bytes)``."""
    if target_key == "update_cache":
        return clear_update_cache()

    if target_key == "audio_cache":
        removed, freed = _delete_dir_files(pronunciation_cache_dir())
        speech_dir = resolve_reader_root(settings) / "speech"
        if speech_dir.is_dir():
            s_files, s_bytes = audio_usage(speech_dir, clear=True)
            removed += s_files
            freed += s_bytes
        return (removed, freed)

    if target_key == "metadata_cache":
        removed = 0
        freed = 0
        for fp in _metadata_cache_files():
            if fp.is_file() and not fp.is_symlink():
                try:
                    size = int(fp.stat().st_size)
                    fp.unlink()
                    removed += 1
                    freed += size
                except OSError:
                    continue
        return (removed, freed)

    if target_key == "logs":
        return _delete_dir_files(resolve_log_directory())

    if target_key == "captured_images":
        captured_dir = resolve_saved_images_directory()
        legacy_captured_dir = Path(user_data_dir("screen-translate", "Dadangdut33")) / "captured"
        before_paths = [captured_dir]
        if _norm_key(legacy_captured_dir) != _norm_key(captured_dir):
            before_paths.append(legacy_captured_dir)
        before_bytes, before_count = _sum_paths(before_paths, set(), set())
        clear_all_captured_images()
        # Also clean any stray files remaining in captured dirs
        for p in before_paths:
            _delete_dir_files(p)
        after_bytes, after_count = _sum_paths(before_paths, set(), set())
        return (max(0, before_count - after_count), max(0, before_bytes - after_bytes))

    if target_key == "migration_backups":
        backups_dir = resolve_settings_directory() / "backups"
        return _delete_dir_files(backups_dir)

    raise ValueError(f"Unknown storage cleanup target: {target_key}")


def clean_safe_caches(settings: SettingsManager) -> tuple[int, int]:
    """Clean all safe regenerable caches (updates, audio/speech, metadata, logs)."""
    total_removed = 0
    total_freed = 0
    for key in ("update_cache", "audio_cache", "metadata_cache", "logs"):
        r, f = clean_storage_target(key, settings)
        total_removed += r
        total_freed += f
    return (total_removed, total_freed)


__all__ = [
    "AppStorageSummary",
    "CleanupTarget",
    "clean_safe_caches",
    "clean_storage_target",
    "format_bytes",
    "scan_app_storage",
]
