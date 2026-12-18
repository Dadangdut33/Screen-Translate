"""Isolated uv runtime management, model downloads, and warm synthesis workers for Neural TTS."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any

import requests

from screen_translate.core.ocr.base import OCRError
from screen_translate.core.ocr.download_progress import DownloadProgress
from screen_translate.core.ocr.process import (
    ManagedProcess,
    clean_worker_env,
    run_command,
    venv_worker_command,
)
from screen_translate.core.ocr.uv_runtime import (
    configured_uv_directory,
    find_app_uv,
    find_uv,
    install_uv,
    resolve_compatible_python_version,
    uv_directory,
)

from .catalog import (
    KOKORO_ENGINE,
    KOKORO_VARIANT_BY_NAME,
    KOKORO_VOICES_FILENAME,
    KOKORO_VOICES_URLS,
    PIPER_ENGINE,
    TTS_PRIMARY_PYPI_PACKAGE,
    TTS_RUNTIME_PACKAGES,
    PiperVoiceSpec,
    default_tts_directory,
    fetch_available_tts_versions,
    kokoro_lang_for_voice,
    kokoro_lang_from_reader_code,
    tts_engine_key,
)

logger = logging.getLogger(__name__)

_RUNTIME_MARKER = "screen-translate-tts-runtime.json"
_WORKER_FILENAME = "screen_translate_tts_worker.py"
_PROTOCOL_PREFIX = "SCREEN_TRANSLATE_TTS:"


class TTSError(RuntimeError):
    """Raised when neural TTS installation, model download, or synthesis fails."""


def is_tts_gpu_device(device: str | None) -> bool:
    return str(device or "").strip().lower().startswith(("cuda", "gpu"))


def _device_bucket(device: str | None) -> str:
    return "gpu" if is_tts_gpu_device(device) else "cpu"


def default_tts_runtime_base() -> Path:
    return (configured_uv_directory() or default_tts_directory()) / "runtimes"


def default_tts_model_base() -> Path:
    return (configured_uv_directory() or default_tts_directory()) / "models"


def tts_runtime_directory(
    engine: str,
    custom_directory: str = "",
    *,
    device: str = "cpu",
) -> Path:
    """Return the isolated venv directory for *engine* and *device* bucket."""
    key = tts_engine_key(engine)
    bucket = _device_bucket(device)
    base = Path(custom_directory).expanduser() if str(custom_directory or "").strip() else default_tts_runtime_base()
    return base / f"{key}-{bucket}"


def tts_model_directory(engine: str, custom_directory: str = "") -> Path:
    """Return the model storage directory for *engine*."""
    raw = str(custom_directory or "").strip()
    if raw:
        return Path(raw).expanduser()
    return default_tts_model_base() / tts_engine_key(engine)


def tts_venv_python(runtime_dir: Path) -> Path:
    if os.name == "nt":
        return runtime_dir / "Scripts" / "python.exe"
    return runtime_dir / "bin" / "python"


def _read_runtime_marker(runtime_dir: Path) -> dict[str, Any]:
    marker = runtime_dir / _RUNTIME_MARKER
    if not marker.is_file():
        return {}
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except OSError, ValueError:
        return {}


def owns_tts_runtime(engine: str, custom_directory: str = "", *, device: str = "cpu") -> bool:
    directory = tts_runtime_directory(engine, custom_directory, device=device)
    return _read_runtime_marker(directory).get("engine") == tts_engine_key(engine)


def tts_runtime_ready(engine: str, custom_directory: str = "", *, device: str = "cpu") -> bool:
    rdir = tts_runtime_directory(engine, custom_directory, device=device)
    py = tts_venv_python(rdir)
    if not py.is_file() or not (rdir / "pyvenv.cfg").is_file():
        return False
    marker = _read_runtime_marker(rdir)
    return (
        marker.get("engine") == tts_engine_key(engine)
        and bool(marker.get("version"))
        and marker.get("device") == _device_bucket(device)
    )


def installed_tts_runtime_version(engine: str, custom_directory: str = "", *, device: str = "cpu") -> str:
    rdir = tts_runtime_directory(engine, custom_directory, device=device)
    return str(_read_runtime_marker(rdir).get("version") or "")


def installed_tts_runtime_device(engine: str, custom_directory: str = "", *, device: str = "cpu") -> str:
    rdir = tts_runtime_directory(engine, custom_directory, device=device)
    return str(_read_runtime_marker(rdir).get("device") or "")


def installed_tts_runtime_providers(engine: str, custom_directory: str = "", *, device: str = "cpu") -> list[str]:
    rdir = tts_runtime_directory(engine, custom_directory, device=device)
    raw = _read_runtime_marker(rdir).get("providers")
    return [str(p) for p in raw] if isinstance(raw, list) else []


def _read_worker_script_bytes() -> bytes:
    """Load the packaged TTS worker source reliably across source, wheel, and frozen builds."""
    try:
        return resource_files("screen_translate.core.tts").joinpath("runtime_worker.py").read_bytes()
    except Exception:
        pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        frozen_src = Path(str(meipass)) / "screen_translate" / "core" / "tts" / "runtime_worker.py"
        if frozen_src.is_file():
            return frozen_src.read_bytes()
    local_src = Path(__file__).with_name("runtime_worker.py")
    if local_src.is_file():
        return local_src.read_bytes()
    raise FileNotFoundError(f"Packaged TTS worker script not found ({local_src}).")


def _copy_worker_script(runtime_dir: Path) -> Path:
    data = _read_worker_script_bytes()
    dst = runtime_dir / _WORKER_FILENAME
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.is_file() or dst.read_bytes() != data:
        dst.write_bytes(data)
    return dst


def _emit_progress(progress: Callable[[str], None] | None, msg: str) -> None:
    if progress is not None:
        progress(msg)


def _resolve_requested_version(engine: str, requested_version: str) -> str:
    ver = str(requested_version or "latest").strip()
    if not ver or ver.lower() == "latest":
        _, latest = fetch_available_tts_versions(engine)
        if latest:
            return latest
        raise TTSError("Unable to check PyPI. Select a specific package version or retry.")
    return ver


def install_tts_runtime(
    engine: str,
    *,
    custom_directory: str = "",
    version: str = "latest",
    device: str = "cpu",
    allow_uv_install: bool = False,
    uv_mode: str | None = None,
    uv_dir: str | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Create/upgrade the isolated uv venv for *engine* and verify imports."""
    if engine not in TTS_RUNTIME_PACKAGES:
        raise TTSError(f"Unsupported neural TTS engine: {engine}")
    cancel_ev = cancel if cancel is not None else threading.Event()

    progress = progress or (lambda _: None)
    uv_path = find_uv(mode=uv_mode, custom_directory=uv_dir)
    if uv_path is None:
        if uv_mode == "system":
            raise TTSError("System uv was not found on PATH. Check Settings → OCR → uv manager.")
        if not allow_uv_install:
            raise TTSError("uv is not installed. Approve uv installation or install uv first.")
        _emit_progress(progress, "Installing app-managed uv runtime manager…")
        try:
            uv_path = install_uv(cancel=cancel_ev, progress=progress, custom_directory=uv_dir, force_app_only=True)
        except OCRError as exc:
            raise TTSError(str(exc)) from exc

    resolved_ver = _resolve_requested_version(engine, version)
    primary_pkg = TTS_PRIMARY_PYPI_PACKAGE[engine]
    extra_pkgs = list(TTS_RUNTIME_PACKAGES[engine][1:])
    # Newer Japanese Piper voices require the OpenJTalk phonemizer.
    package = f"{primary_pkg}[ja]" if engine == PIPER_ENGINE else primary_pkg
    install_specs = [f"{package}=={resolved_ver}", *extra_pkgs]
    if is_tts_gpu_device(device):
        install_specs.append("onnxruntime-gpu[cuda,cudnn]")

    if uv_dir and not custom_directory.strip():
        custom_directory = str(uv_directory(uv_dir) / "runtimes")
    rdir = tts_runtime_directory(engine, custom_directory, device=device)
    if rdir.exists() and any(rdir.iterdir()) and _read_runtime_marker(rdir).get("engine") != tts_engine_key(engine):
        raise TTSError(f"Choose an empty runtime folder. This directory is already in use: {rdir}")
    rdir.mkdir(parents=True, exist_ok=True)
    py_path = tts_venv_python(rdir)

    _emit_progress(progress, f"Resolving compatible Python version for {primary_pkg}=={resolved_ver}…")
    py_minor, py_reason = resolve_compatible_python_version(
        [(primary_pkg, resolved_ver), ("onnxruntime", None)],
        candidates=("3.13", "3.12", "3.11", "3.10"),
        fallback="3.12",
    )
    _emit_progress(progress, f"Selected Python {py_minor} ({py_reason})")

    if cancel_ev.is_set():
        raise TTSError("Installation cancelled.")
    (rdir / _RUNTIME_MARKER).write_text(json.dumps({"engine": tts_engine_key(engine)}), encoding="utf-8")
    env = clean_worker_env()
    progress(f"Using uv: {uv_path}")
    if uv_path == find_app_uv(uv_dir):
        root = uv_directory(uv_dir)
        env.update(UV_CACHE_DIR=str(root / "cache"), UV_PYTHON_INSTALL_DIR=str(root / "python"), UV_MANAGED_PYTHON="1")
    try:
        if not py_path.is_file():
            _emit_progress(progress, f"Creating isolated uv virtual environment in {rdir}…")
            run_command(
                [str(uv_path), "venv", "--allow-existing", "--python", py_minor, str(rdir)],
                cancel_ev,
                progress=progress,
                env=env,
                watch_dir=rdir,
                label=engine,
            )

        _emit_progress(progress, f"Installing {', '.join(install_specs)} with uv…")
        cmd = [
            str(uv_path),
            "pip",
            "install",
            "--python",
            str(py_path),
            "--upgrade",
            *install_specs,
        ]
        if is_tts_gpu_device(device):
            # CPU and GPU distributions install the same onnxruntime module.
            exclusions = rdir / "exclude-cpu.txt"
            exclusions.write_text("onnxruntime\n", encoding="utf-8")
            cmd.extend(["--excludes", str(exclusions)])
        run_command(cmd, cancel_ev, progress=progress, env=env, watch_dir=rdir, label=engine)
    except OCRError as exc:
        raise TTSError(str(exc)) from exc

    worker_script = _copy_worker_script(rdir)
    _emit_progress(progress, f"Verifying {engine} runtime imports…")
    check_cmd, env = venv_worker_command(py_path, worker_script, "--check", tts_engine_key(engine))
    # Installation output is throttled by run_command. Read the protocol directly
    # so warnings printed immediately before the result cannot hide it.
    check = ManagedProcess(check_cmd, env=env, label=engine)
    verified_info: dict[str, Any] = {}
    try:
        for line in check.receive(cancel_ev, 60):
            line = line.lstrip("\x00")
            if line.startswith(_PROTOCOL_PREFIX):
                verified_info = json.loads(line[len(_PROTOCOL_PREFIX) :])
                break
            progress(line)
    except OCRError as exc:
        raise TTSError(str(exc)) from exc
    finally:
        check.stop()

    if not verified_info.get("ok"):
        raise TTSError(str(verified_info.get("error") or f"{engine} runtime verification failed."))

    actual_ver = str(verified_info.get("version") or resolved_ver)
    providers = verified_info.get("providers") or []
    if is_tts_gpu_device(device) and "CUDAExecutionProvider" not in providers:
        raise TTSError("CUDA provider unavailable. Check the GPU runtime or choose CPU.")
    marker_data = {
        "engine": tts_engine_key(engine),
        "version": actual_ver,
        "requested_version": version,
        "device": _device_bucket(device),
        "python": py_minor,
        "packages": install_specs,
        "providers": providers,
        "installed_at": time.time(),
    }
    (rdir / _RUNTIME_MARKER).write_text(json.dumps(marker_data, indent=2), encoding="utf-8")
    _emit_progress(progress, f"{engine} {actual_ver} runtime ready ({', '.join(providers) or 'CPU'}).")
    return marker_data


def uninstall_tts_runtime(
    engine: str,
    *,
    custom_directory: str = "",
    device: str = "cpu",
    progress: Callable[[str], None] | None = None,
) -> None:
    """Safely remove the isolated venv for *engine* and *device*."""
    rdir = tts_runtime_directory(engine, custom_directory, device=device)
    if not rdir.exists():
        _emit_progress(progress, f"{engine} runtime directory does not exist.")
        return
    if not owns_tts_runtime(engine, custom_directory, device=device):
        raise TTSError(f"Refusing to remove non-runtime directory: {rdir}")
    _emit_progress(progress, f"Removing {rdir}…")
    shutil.rmtree(rdir, ignore_errors=False)
    _emit_progress(progress, f"{engine} runtime removed.")


def check_tts_runtime_update(
    engine: str,
    *,
    custom_directory: str = "",
    device: str = "cpu",
) -> dict[str, Any]:
    """Compare installed package version against latest stable PyPI release."""
    installed = installed_tts_runtime_version(engine, custom_directory, device=device)
    versions, latest = fetch_available_tts_versions(engine, force_refresh=True)
    return {
        "engine": engine,
        "installed": installed,
        "latest": latest,
        "versions": versions,
        "update_available": bool(installed and latest and installed != latest),
    }


def _download_file(
    urls: tuple[str, ...] | list[str],
    dest: Path,
    *,
    label: str,
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
    download_progress: Callable[[DownloadProgress], None] | None = None,
    timeout: float = 30.0,
) -> Path:
    """Stream-download the first reachable URL in *urls* to *dest* atomically."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last_err: Exception | None = None

    for url in urls:
        if cancel is not None and cancel.is_set():
            raise TTSError("Download cancelled.")
        _emit_progress(progress, f"Downloading {label} from {url}…")
        try:
            with requests.get(url, stream=True, timeout=timeout) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length", 0) or 0)
                downloaded = 0
                started = time.monotonic()
                last_emit = 0.0
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=131_072):
                        if cancel is not None and cancel.is_set():
                            raise TTSError("Download cancelled.")
                        if not chunk:
                            continue
                        fh.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if download_progress is not None and (
                            now - last_emit >= 0.15 or (total and downloaded >= total)
                        ):
                            elapsed = max(0.05, now - started)
                            speed = downloaded / elapsed
                            download_progress(
                                DownloadProgress(
                                    detail=dest.name,
                                    completed=downloaded,
                                    total=total,
                                    speed_bps=speed,
                                )
                            )
                            last_emit = now
            if not downloaded or (total and total != downloaded and not resp.headers.get("content-encoding")):
                raise OSError("Incomplete download")
            os.replace(tmp, dest)
            _emit_progress(progress, f"Saved {dest.name} ({downloaded / (1024 * 1024):.1f} MB).")
            return dest
        except TTSError:
            tmp.unlink(missing_ok=True)
            raise
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            last_err = exc
            _emit_progress(progress, f"Mirror failed ({exc}); trying fallback…" if len(urls) > 1 else f"Failed: {exc}")

    raise TTSError(f"Failed to download {label}: {last_err}")


def list_installed_kokoro_models(custom_model_dir: str = "") -> list[str]:
    mdir = tts_model_directory(KOKORO_ENGINE, custom_model_dir)
    if not mdir.is_dir():
        return []
    return sorted(p.name for p in mdir.glob("kokoro-*.onnx") if p.is_file() and p.stat().st_size > 1024)


def kokoro_voices_file(custom_model_dir: str = "") -> Path:
    return tts_model_directory(KOKORO_ENGINE, custom_model_dir) / KOKORO_VOICES_FILENAME


def list_installed_kokoro_voices(custom_model_dir: str = "") -> list[str]:
    """Read real voice IDs directly from ``voices-v1.0.bin`` (NPZ/ZIP archive) without numpy."""
    vpath = kokoro_voices_file(custom_model_dir)
    if not vpath.is_file():
        return []
    try:
        with zipfile.ZipFile(vpath, "r") as zf:
            names = [Path(n).stem for n in zf.namelist() if n.endswith(".npy")]
            return sorted(set(names))
    except OSError, zipfile.BadZipFile:
        return []


def kokoro_model_ready(model_filename: str, custom_model_dir: str = "") -> bool:
    mdir = tts_model_directory(KOKORO_ENGINE, custom_model_dir)
    mfile = mdir / (model_filename or "kokoro-v1.0.onnx")
    vfile = mdir / KOKORO_VOICES_FILENAME
    return mfile.is_file() and mfile.stat().st_size > 1024 and vfile.is_file() and vfile.stat().st_size > 1024


def download_kokoro_model(
    model_filename: str = "kokoro-v1.0.onnx",
    *,
    custom_model_dir: str = "",
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
    download_progress: Callable[[DownloadProgress], None] | None = None,
) -> tuple[Path, Path]:
    """Download the requested Kokoro ONNX weight file and ``voices-v1.0.bin``."""
    variant = KOKORO_VARIANT_BY_NAME.get(model_filename)
    if variant is None:
        raise TTSError(f"Unknown Kokoro model variant: {model_filename}")
    mdir = tts_model_directory(KOKORO_ENGINE, custom_model_dir)
    mdir.mkdir(parents=True, exist_ok=True)
    model_path = mdir / variant.filename
    voices_path = mdir / KOKORO_VOICES_FILENAME
    if not model_path.is_file() or model_path.stat().st_size <= 1024:
        _download_file(
            variant.urls,
            model_path,
            label=variant.label,
            cancel=cancel,
            progress=progress,
            download_progress=download_progress,
        )
    else:
        _emit_progress(progress, f"{variant.filename} is already downloaded.")
    if not list_installed_kokoro_voices(custom_model_dir):
        _download_file(
            KOKORO_VOICES_URLS,
            voices_path,
            label=KOKORO_VOICES_FILENAME,
            cancel=cancel,
            progress=progress,
            download_progress=download_progress,
        )
    else:
        _emit_progress(progress, f"{KOKORO_VOICES_FILENAME} is already downloaded.")
    return model_path, voices_path


def delete_kokoro_model(model_filename: str, *, custom_model_dir: str = "") -> None:
    mdir = tts_model_directory(KOKORO_ENGINE, custom_model_dir)
    if model_filename not in KOKORO_VARIANT_BY_NAME:
        raise TTSError("Unknown Kokoro model.")
    target = mdir / model_filename
    if target.is_file():
        target.unlink()


@dataclass(frozen=True, slots=True)
class InstalledPiperVoice:
    """Metadata read directly from a downloaded Piper voice model."""

    key: str
    model_path: Path
    config_path: Path
    language: str
    num_speakers: int
    sample_rate: int
    size_mb: float


def list_installed_piper_voices(custom_model_dir: str = "") -> list[InstalledPiperVoice]:
    """Scan *custom_model_dir* for real downloaded Piper ``.onnx`` + ``.onnx.json`` pairs."""
    mdir = tts_model_directory(PIPER_ENGINE, custom_model_dir)
    if not mdir.is_dir():
        return []
    found: list[InstalledPiperVoice] = []
    for onnx_path in sorted(mdir.glob("*.onnx")):
        cfg_path = Path(str(onnx_path) + ".json")
        if not onnx_path.is_file() or not cfg_path.is_file():
            continue
        lang = onnx_path.stem.split("-", 1)[0]
        num_speakers = 1
        sample_rate = 22050
        try:
            meta = json.loads(cfg_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict) or not meta or not onnx_path.stat().st_size:
                continue
            lang_info = meta.get("language")
            if isinstance(lang_info, dict) and lang_info.get("code"):
                lang = str(lang_info["code"])
            num_speakers = max(1, int(meta.get("num_speakers", 1) or 1))
            audio_info = meta.get("audio")
            if isinstance(audio_info, dict) and audio_info.get("sample_rate"):
                sample_rate = int(audio_info["sample_rate"])
        except OSError, ValueError, TypeError:
            continue
        found.append(
            InstalledPiperVoice(
                key=onnx_path.stem,
                model_path=onnx_path,
                config_path=cfg_path,
                language=lang,
                num_speakers=num_speakers,
                sample_rate=sample_rate,
                size_mb=round(onnx_path.stat().st_size / (1024 * 1024), 1),
            )
        )
    return found


def download_piper_voice(
    spec: PiperVoiceSpec,
    *,
    custom_model_dir: str = "",
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
    download_progress: Callable[[DownloadProgress], None] | None = None,
) -> tuple[Path, Path]:
    """Download a Piper ``.onnx`` voice model and its ``.onnx.json`` config."""
    mdir = tts_model_directory(PIPER_ENGINE, custom_model_dir)
    mdir.mkdir(parents=True, exist_ok=True)
    if not spec.key or Path(spec.key).name != spec.key or ":" in spec.key:
        raise TTSError("Invalid Piper voice filename.")
    onnx_path = mdir / f"{spec.key}.onnx"
    cfg_path = mdir / f"{spec.key}.onnx.json"
    _download_file(
        (spec.onnx_url,),
        onnx_path,
        label=f"{spec.key}.onnx",
        cancel=cancel,
        progress=progress,
        download_progress=download_progress,
    )
    _download_file(
        (spec.config_url,),
        cfg_path,
        label=f"{spec.key}.onnx.json",
        cancel=cancel,
        progress=progress,
        download_progress=None,
    )
    return onnx_path, cfg_path


def delete_piper_voice(voice_key: str, *, custom_model_dir: str = "") -> None:
    mdir = tts_model_directory(PIPER_ENGINE, custom_model_dir)
    if not voice_key or Path(voice_key).name != voice_key or ":" in voice_key:
        raise TTSError("Invalid Piper voice filename.")
    for suffix in (".onnx", ".onnx.json"):
        p = mdir / f"{voice_key}{suffix}"
        if p.is_file():
            p.unlink()


class NeuralTTSService:
    """Thread-safe manager for warm Kokoro-ONNX and Piper-TTS worker subprocesses."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._temp: tempfile.TemporaryDirectory[str] | None = None
        self._closed = threading.Event()
        self._active_cancel: threading.Event | None = None
        self._procs: dict[tuple[str, str], ManagedProcess] = {}

    def _ensure_worker(self, engine: str, runtime_dir: Path) -> ManagedProcess:
        key = (tts_engine_key(engine), str(runtime_dir))
        proc = self._procs.get(key)
        if proc is not None and proc.process.poll() is None:
            return proc
        if proc is not None:
            proc.stop()
        py = tts_venv_python(runtime_dir)
        if not py.is_file():
            raise TTSError(f"{engine} runtime is not installed. Open Reader → Settings → Text-to-Speech to install it.")
        worker_script = _copy_worker_script(runtime_dir)
        cmd, env = venv_worker_command(py, worker_script)
        proc = ManagedProcess(cmd, env=env, label=engine)
        self._procs[key] = proc
        return proc

    def stop_engine(self, engine: str) -> None:
        eng_key = tts_engine_key(engine)
        with self._lock:
            for k in [k for k in self._procs if k[0] == eng_key]:
                proc = self._procs.pop(k)
                proc.stop()

    def shutdown(self) -> None:
        self._closed.set()
        if self._active_cancel is not None:
            self._active_cancel.set()
        with self._lock:
            if self._temp:
                self._temp.cleanup()
            for proc in self._procs.values():
                proc.stop()
            self._procs.clear()

    def synthesize_to_cache(
        self,
        *,
        engine: str,
        text: str,
        cache_dir: Path,
        settings: Any,
        language_hint: str = "",
        cancel: threading.Event | None = None,
        timeout: float | None = None,
    ) -> Path:
        """Synthesize *text* into a deterministic cached WAV file via the isolated worker."""
        cleaned = " ".join(str(text or "").split())
        if not cleaned:
            raise TTSError("No text to synthesize.")
        eng_key = tts_engine_key(engine)
        use_cache = bool(settings.get("reader_speech_cache_enabled", True))
        req_timeout = float(timeout if timeout is not None else settings.get("reader_speech_timeout", 60))

        if eng_key == "kokoro":
            device = str(settings.get("reader_speech_kokoro_device", "cpu") or "cpu")
            custom_rdir = str(settings.get("reader_speech_kokoro_runtime_directory", "") or "")
            custom_mdir = str(settings.get("reader_speech_kokoro_model_directory", "") or "")
            model_name = str(settings.get("reader_speech_kokoro_model", "kokoro-v1.0.onnx") or "kokoro-v1.0.onnx")
            voice = str(settings.get("reader_speech_kokoro_voice", "af_heart") or "af_heart")
            lang_pref = str(settings.get("reader_speech_kokoro_lang", "auto") or "auto")
            speed = float(settings.get("reader_speech_kokoro_speed", 1.0) or 1.0)
            rdir = tts_runtime_directory(KOKORO_ENGINE, custom_rdir, device=device)
            mdir = tts_model_directory(KOKORO_ENGINE, custom_mdir)
            model_path = mdir / model_name
            voices_path = mdir / KOKORO_VOICES_FILENAME
            if not tts_runtime_ready(KOKORO_ENGINE, custom_rdir, device=device):
                raise TTSError("Kokoro-ONNX runtime is not installed. Set it up in Reader → Settings → Text-to-Speech.")
            if not model_path.is_file() or not voices_path.is_file():
                raise TTSError(
                    f"Kokoro model files missing ({model_name} / {KOKORO_VOICES_FILENAME}). Download them in TTS settings."
                )
            if lang_pref == "auto":
                native = kokoro_lang_for_voice(voice)
                lang = kokoro_lang_from_reader_code(language_hint, fallback=native)
                if re.search(r"[\u3040-\u30ff]", cleaned):
                    lang = "ja"
                elif re.search(r"[\u3400-\u9fff]", cleaned):
                    if lang not in ("ja", "cmn"):
                        lang = native if native in ("ja", "cmn") else "cmn"
                elif lang in ("ja", "cmn") and re.search("[a-zA-Z]", cleaned):
                    lang = "en-us"
            else:
                lang = lang_pref
            payload: dict[str, Any] = {
                "operation": "synthesize",
                "engine": "kokoro",
                "text": cleaned,
                "model_path": str(model_path),
                "voices_path": str(voices_path),
                "voice": voice,
                "lang": lang,
                "speed": round(speed, 2),
                "device": device,
            }
            cache_sig = f"kokoro-v2|{model_name}|{voice}|{lang}|{speed:.2f}|{cleaned}"
        elif eng_key == "piper":
            device = str(settings.get("reader_speech_piper_device", "cpu") or "cpu")
            custom_rdir = str(settings.get("reader_speech_piper_runtime_directory", "") or "")
            custom_mdir = str(settings.get("reader_speech_piper_model_directory", "") or "")
            voice_key = str(settings.get("reader_speech_piper_voice", "") or "").strip()
            rdir = tts_runtime_directory(PIPER_ENGINE, custom_rdir, device=device)
            if not tts_runtime_ready(PIPER_ENGINE, custom_rdir, device=device):
                raise TTSError("Piper-TTS runtime is not installed. Set it up in Reader → Settings → Text-to-Speech.")
            installed = list_installed_piper_voices(custom_mdir)
            chosen = next((v for v in installed if v.key == voice_key), None) or (installed[0] if installed else None)
            if chosen is None:
                raise TTSError(
                    "No Piper voice model is downloaded. Download a voice in Reader → Settings → Text-to-Speech."
                )
            length_scale = float(settings.get("reader_speech_piper_length_scale", 1.0) or 1.0)
            noise_scale = float(settings.get("reader_speech_piper_noise_scale", 0.667))
            noise_w = float(settings.get("reader_speech_piper_noise_w", 0.8))
            sentence_silence = float(settings.get("reader_speech_piper_sentence_silence", 0.2))
            volume = float(settings.get("reader_speech_piper_volume", 1.0) or 1.0)
            speaker_id = int(settings.get("reader_speech_piper_speaker_id", 0) or 0)
            payload = {
                "operation": "synthesize",
                "engine": "piper",
                "text": cleaned,
                "model_path": str(chosen.model_path),
                "device": device,
                "length_scale": round(length_scale, 3),
                "noise_scale": round(noise_scale, 3),
                "noise_w": round(noise_w, 3),
                "sentence_silence": round(sentence_silence, 3),
                "volume": round(volume, 3),
                "speaker_id": speaker_id if chosen.num_speakers > 1 else None,
            }
            cache_sig = (
                f"piper|{chosen.key}|{length_scale:.3f}|{noise_scale:.3f}|{noise_w:.3f}|"
                f"{sentence_silence:.3f}|{volume:.3f}|{speaker_id}|{cleaned}"
            )
        else:
            raise TTSError(f"Unsupported neural TTS engine: {engine}")

        cache_sig += f"|{_read_runtime_marker(rdir).get('version', '')}|{rdir}|{payload['model_path']}|{Path(payload['model_path']).stat().st_mtime_ns}"
        digest = hashlib.sha256(cache_sig.encode("utf-8")).hexdigest()
        if not use_cache:
            with self._lock:
                if self._temp is None:
                    self._temp = tempfile.TemporaryDirectory(prefix="reader-speech-", ignore_cleanup_errors=True)
                cache_dir = Path(self._temp.name)
        out_path = cache_dir / f"{digest}.wav"
        if use_cache and out_path.is_file() and out_path.stat().st_size > 44:
            return out_path
        cache_dir.mkdir(parents=True, exist_ok=True)
        payload["output_path"] = str(out_path)

        cancel_ev = cancel if cancel is not None else self._closed
        with self._lock:
            if self._closed.is_set() or cancel_ev.is_set():
                raise TTSError("Speech cancelled.")
            proc = self._ensure_worker(engine, rdir)
            self._active_cancel = cancel_ev
            try:
                proc.send(json.dumps(payload))
                for line in proc.receive(cancel_ev, max(5.0, req_timeout)):
                    # ONNX writes UTF-16 warnings to merged stderr on Windows. Its
                    # newline can leave a trailing NUL before our UTF-8 reply.
                    line = line.lstrip("\x00")
                    if line.startswith(_PROTOCOL_PREFIX):
                        resp = json.loads(line[len(_PROTOCOL_PREFIX) :])
                        if resp.get("ok"):
                            if provider := resp.get("provider"):
                                logger.debug("%s synthesized audio using %s", engine, provider)
                            return Path(str(resp.get("path") or out_path))
                        raise TTSError(str(resp.get("error") or f"{engine} synthesis failed."))
                raise TTSError(f"{engine} worker exited without returning audio.")
            except OCRError as exc:
                proc.stop()
                raise TTSError(str(exc)) from exc
            except TTSError:
                raise
            except Exception as exc:
                proc.stop()
                raise TTSError(f"{engine} synthesis failed: {exc}") from exc
            finally:
                self._active_cancel = None
