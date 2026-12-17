"""Catalog of neural TTS engines, models, voices, and PyPI version metadata."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from screen_translate.config.settings import resolve_settings_directory

KOKORO_ENGINE = "Kokoro-ONNX"
PIPER_ENGINE = "Piper-TTS"
NEURAL_TTS_ENGINES: tuple[str, ...] = (KOKORO_ENGINE, PIPER_ENGINE)

TTS_SERVICE_KEYS: dict[str, str] = {
    KOKORO_ENGINE: "kokoro",
    PIPER_ENGINE: "piper",
}

SERVICE_TO_TTS_ENGINE: dict[str, str] = {v: k for k, v in TTS_SERVICE_KEYS.items()}

TTS_RUNTIME_PACKAGES: dict[str, tuple[str, ...]] = {
    KOKORO_ENGINE: (
        "kokoro-onnx==0.4.9",
        "soundfile",
        "misaki[zh]==0.9.4",
        "fugashi",
        "jaconv",
        "mojimoji",
        "unidic-lite",
    ),
    PIPER_ENGINE: ("piper-tts==1.3.0",),
}

TTS_PRIMARY_PYPI_PACKAGE: dict[str, str] = {
    KOKORO_ENGINE: "kokoro-onnx",
    PIPER_ENGINE: "piper-tts",
}

_VERSION_CACHE_TTL = 21_600.0  # 6 hours
_PIPER_CATALOG_TTL = 86_400.0  # 24 hours
_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)")


@dataclass(frozen=True, slots=True)
class KokoroModelVariant:
    """Downloadable Kokoro ONNX weight file."""

    filename: str
    label: str
    size_hint: str
    description: str
    urls: tuple[str, ...]


KOKORO_VOICES_FILENAME = "voices-v1.0.bin"
KOKORO_VOICES_URLS: tuple[str, ...] = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin",
)

KOKORO_MODEL_VARIANTS: tuple[KokoroModelVariant, ...] = (
    KokoroModelVariant(
        filename="kokoro-v1.0.onnx",
        label="Kokoro v1.0 (FP32 · Full Quality)",
        size_hint="~310 MB",
        description="Full-precision Kokoro-82M v1.0 weights. Best naturalness on CPU or GPU.",
        urls=(
            "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
            "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx",
        ),
    ),
    KokoroModelVariant(
        filename="kokoro-v1.0.fp16.onnx",
        label="Kokoro v1.0 (FP16 · Balanced)",
        size_hint="~169 MB",
        description="Half-precision weights. Nearly identical quality with smaller download.",
        urls=(
            "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.fp16.onnx",
            "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.fp16.onnx",
        ),
    ),
    KokoroModelVariant(
        filename="kokoro-v1.0.int8.onnx",
        label="Kokoro v1.0 (INT8 · Fastest CPU)",
        size_hint="~88 MB",
        description="Quantized 8-bit weights. Smallest download and fastest synthesis on CPU.",
        urls=(
            "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx",
            "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.int8.onnx",
        ),
    ),
)

KOKORO_VARIANT_BY_NAME: dict[str, KokoroModelVariant] = {v.filename: v for v in KOKORO_MODEL_VARIANTS}

KOKORO_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("auto", "Automatic (match text and voice)"),
    ("en-us", "English (US)"),
    ("en-gb", "English (UK)"),
    ("ja", "Japanese"),
    ("cmn", "Chinese (Mandarin)"),
    ("es", "Spanish"),
    ("fr-fr", "French"),
    ("it", "Italian"),
    ("pt-br", "Portuguese (Brazil)"),
    ("hi", "Hindi"),
)

# Default Kokoro v1.0 voices (superseded at runtime by inspecting voices-v1.0.bin when present)
KOKORO_DEFAULT_VOICES: tuple[tuple[str, str, str], ...] = (
    ("af_heart", "Heart (American Female)", "en-us"),
    ("af_bella", "Bella (American Female)", "en-us"),
    ("af_sarah", "Sarah (American Female)", "en-us"),
    ("af_nova", "Nova (American Female)", "en-us"),
    ("af_sky", "Sky (American Female)", "en-us"),
    ("af_nicole", "Nicole (American Female)", "en-us"),
    ("am_adam", "Adam (American Male)", "en-us"),
    ("am_michael", "Michael (American Male)", "en-us"),
    ("am_echo", "Echo (American Male)", "en-us"),
    ("am_onyx", "Onyx (American Male)", "en-us"),
    ("bf_emma", "Emma (British Female)", "en-gb"),
    ("bf_isabella", "Isabella (British Female)", "en-gb"),
    ("bm_george", "George (British Male)", "en-gb"),
    ("bm_lewis", "Lewis (British Male)", "en-gb"),
    ("jf_alpha", "Alpha (Japanese Female)", "ja"),
    ("jf_gongitsune", "Gongitsune (Japanese Female)", "ja"),
    ("jm_kumo", "Kumo (Japanese Male)", "ja"),
    ("zf_xiaobei", "Xiaobei (Mandarin Female)", "cmn"),
    ("zf_xiaoni", "Xiaoni (Mandarin Female)", "cmn"),
    ("zm_yunjian", "Yunjian (Mandarin Male)", "cmn"),
    ("ef_dora", "Dora (Spanish Female)", "es"),
    ("em_alex", "Alex (Spanish Male)", "es"),
    ("ff_siwis", "Siwis (French Female)", "fr-fr"),
    ("if_sara", "Sara (Italian Female)", "it"),
    ("im_nicola", "Nicola (Italian Male)", "it"),
    ("pf_dora", "Dora (Portuguese Female)", "pt-br"),
    ("hf_alpha", "Alpha (Hindi Female)", "hi"),
)

_KOKORO_PREFIX_LANG: dict[str, str] = {
    "a": "en-us",
    "b": "en-gb",
    "j": "ja",
    "z": "cmn",
    "e": "es",
    "f": "fr-fr",
    "i": "it",
    "p": "pt-br",
    "h": "hi",
}


def kokoro_lang_for_voice(voice_id: str, fallback: str = "en-us") -> str:
    """Infer Kokoro phonemizer language code from a voice prefix (e.g. ``af_heart`` -> ``en-us``)."""
    vid = str(voice_id or "").strip().lower()
    if vid:
        return _KOKORO_PREFIX_LANG.get(vid[0], fallback)
    return fallback


def kokoro_lang_from_reader_code(code: str, fallback: str = "en-us") -> str:
    """Map a Reader BCP-47/ISO language code to a Kokoro phonemizer language code."""
    raw = str(code or "").strip().lower().replace("_", "-")
    if not raw or raw == "auto":
        return fallback
    if raw.startswith("en-gb") or raw.startswith("en-uk"):
        return "en-gb"
    if raw.startswith("en"):
        return "en-us"
    if raw.startswith("ja"):
        return "ja"
    if raw.startswith("zh") or raw.startswith("cmn"):
        return "cmn"
    if raw.startswith("es"):
        return "es"
    if raw.startswith("fr"):
        return "fr-fr"
    if raw.startswith("it"):
        return "it"
    if raw.startswith("pt"):
        return "pt-br"
    if raw.startswith("hi"):
        return "hi"
    return fallback


def format_kokoro_voice_label(voice_id: str) -> str:
    """Return a friendly display label for a Kokoro voice ID."""
    for vid, label, _lang in KOKORO_DEFAULT_VOICES:
        if vid == voice_id:
            return f"{label} [{vid}]"
    parts = voice_id.split("_", 1)
    if len(parts) == 2 and len(parts[0]) == 2:
        accent_map = {
            "a": "American",
            "b": "British",
            "j": "Japanese",
            "z": "Mandarin",
            "e": "Spanish",
            "f": "French",
            "i": "Italian",
            "p": "Portuguese",
            "h": "Hindi",
        }
        gender = "Female" if parts[0][1] == "f" else "Male" if parts[0][1] == "m" else ""
        accent = accent_map.get(parts[0][0], "")
        meta = " ".join(x for x in (accent, gender) if x)
        name = parts[1].replace("_", " ").title()
        return f"{name} ({meta}) [{voice_id}]" if meta else voice_id
    return voice_id


@dataclass(frozen=True, slots=True)
class PiperVoiceSpec:
    """Downloadable Piper voice model (.onnx + .onnx.json)."""

    key: str
    name: str
    language_code: str
    language_name: str
    quality: str
    size_mb: float
    onnx_url: str
    config_url: str


_PIPER_HF_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
PIPER_VOICES_JSON_URL = f"{_PIPER_HF_BASE}/voices.json"


def _piper_spec(
    key: str,
    lang_code: str,
    lang_name: str,
    speaker: str,
    quality: str,
    size_mb: float,
) -> PiperVoiceSpec:
    family = lang_code.split("_", 1)[0]
    rel = f"{family}/{lang_code}/{speaker}/{quality}/{key}"
    return PiperVoiceSpec(
        key=key,
        name=speaker.replace("_", " ").title(),
        language_code=lang_code,
        language_name=lang_name,
        quality=quality,
        size_mb=size_mb,
        onnx_url=f"{_PIPER_HF_BASE}/{rel}.onnx",
        config_url=f"{_PIPER_HF_BASE}/{rel}.onnx.json",
    )


CURATED_PIPER_VOICES: tuple[PiperVoiceSpec, ...] = (
    _piper_spec("en_US-lessac-medium", "en_US", "English (US)", "lessac", "medium", 63.2),
    _piper_spec("en_US-amy-medium", "en_US", "English (US)", "amy", "medium", 63.2),
    _piper_spec("en_US-ryan-high", "en_US", "English (US)", "ryan", "high", 121.0),
    _piper_spec("en_US-libritts_r-medium", "en_US", "English (US)", "libritts_r", "medium", 77.0),
    _piper_spec("en_GB-alba-medium", "en_GB", "English (UK)", "alba", "medium", 63.2),
    _piper_spec("en_GB-alan-medium", "en_GB", "English (UK)", "alan", "medium", 63.2),
    _piper_spec("de_DE-thorsten-medium", "de_DE", "German", "thorsten", "medium", 63.2),
    _piper_spec("fr_FR-siwis-medium", "fr_FR", "French", "siwis", "medium", 63.2),
    _piper_spec("es_ES-davefx-medium", "es_ES", "Spanish (Spain)", "davefx", "medium", 63.2),
    _piper_spec("es_MX-ald-medium", "es_MX", "Spanish (Mexico)", "ald", "medium", 63.2),
    _piper_spec("it_IT-paola-medium", "it_IT", "Italian", "paola", "medium", 63.2),
    _piper_spec("pt_BR-faber-medium", "pt_BR", "Portuguese (Brazil)", "faber", "medium", 63.2),
    _piper_spec("ru_RU-dmitri-medium", "ru_RU", "Russian", "dmitri", "medium", 63.2),
    _piper_spec("zh_CN-huayan-medium", "zh_CN", "Chinese (Simplified)", "huayan", "medium", 63.2),
    _piper_spec("nl_NL-mls-medium", "nl_NL", "Dutch", "mls", "medium", 77.0),
    _piper_spec("pl_PL-darkman-medium", "pl_PL", "Polish", "darkman", "medium", 63.2),
    _piper_spec("uk_UA-ukrainian_tts-medium", "uk_UA", "Ukrainian", "ukrainian_tts", "medium", 63.2),
    _piper_spec("vi_VN-vais1000-medium", "vi_VN", "Vietnamese", "vais1000", "medium", 63.2),
    _piper_spec("id_ID-news_tts-medium", "id_ID", "Indonesian", "news_tts", "medium", 63.2),
    _piper_spec("tr_TR-dfki-medium", "tr_TR", "Turkish", "dfki", "medium", 63.2),
)


def tts_engine_key(engine: str) -> str:
    """Return short settings key prefix ('kokoro' or 'piper') for a neural TTS engine."""
    low = str(engine or "").strip().lower()
    if "kokoro" in low:
        return "kokoro"
    if "piper" in low:
        return "piper"
    return re.sub(r"[^a-z0-9]+", "_", low).strip("_") or "tts"


def default_tts_directory() -> Path:
    return resolve_settings_directory() / "tts"


def _version_sort_key(ver: str) -> tuple[int, ...]:
    m = _VERSION_RE.match(ver.strip())
    if not m:
        return (0,)
    return tuple(int(p) for p in m.group(1).split("."))


def _version_cache_path(engine: str) -> Path:
    return default_tts_directory() / "cache" / f"{tts_engine_key(engine)}_versions.json"


def read_cached_tts_versions(engine: str) -> tuple[list[str], str, float]:
    """Return ``(versions, latest, timestamp)`` from local disk cache."""
    path = _version_cache_path(engine)
    try:
        if not path.is_file():
            return [], "", 0.0
        data = json.loads(path.read_text(encoding="utf-8"))
        versions = [str(v) for v in data.get("versions", []) if str(v).strip()]
        latest = str(data.get("latest", "") or "")
        ts = float(data.get("ts", 0.0) or 0.0)
        return versions, latest, ts
    except OSError, ValueError, TypeError:
        return [], "", 0.0


def fetch_available_tts_versions(
    engine: str,
    *,
    force_refresh: bool = False,
    limit: int = 25,
    timeout: float = 8.0,
) -> tuple[list[str], str]:
    """Fetch stable PyPI releases for *engine* with a local 6-hour cache."""
    cached_versions, cached_latest, ts = read_cached_tts_versions(engine)
    if not force_refresh and cached_versions and (time.time() - ts) < _VERSION_CACHE_TTL:
        return cached_versions[:limit], cached_latest

    pkg = TTS_PRIMARY_PYPI_PACKAGE.get(engine)
    if not pkg:
        return cached_versions[:limit], cached_latest

    try:
        resp = requests.get(f"https://pypi.org/pypi/{pkg}/json", timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException, ValueError:
        baseline = TTS_RUNTIME_PACKAGES.get(engine, ("",))[0].split("==")[-1]
        fallback = cached_versions or ([baseline] if baseline else [])
        return fallback[:limit], ""

    releases = payload.get("releases") if isinstance(payload, dict) else {}
    info = payload.get("info") if isinstance(payload, dict) else None
    if not isinstance(info, dict):
        info = {}
    stable: list[str] = []
    if isinstance(releases, dict):
        for ver, files in releases.items():
            if not isinstance(ver, str) or not files:
                continue
            if any(tok in ver.lower() for tok in ("a", "b", "rc", "dev", "post")):
                continue
            if _VERSION_RE.fullmatch(ver):
                stable.append(ver)
    stable.sort(key=_version_sort_key, reverse=True)
    latest = str(info.get("version") or (stable[0] if stable else ""))
    if latest and latest not in stable:
        stable.insert(0, latest)

    result = stable[:limit]
    try:
        cache_path = _version_cache_path(engine)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"versions": result, "latest": latest, "ts": time.time()}, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass
    return result, latest


def _piper_catalog_cache_path() -> Path:
    return default_tts_directory() / "cache" / "piper_voices.json"


def _parse_piper_voices_json(payload: dict[str, Any]) -> list[PiperVoiceSpec]:
    specs: list[PiperVoiceSpec] = []
    for key, entry in payload.items():
        if not isinstance(entry, dict):
            continue
        files = entry.get("files")
        if not isinstance(files, dict):
            continue
        onnx_rel = ""
        cfg_rel = ""
        size_bytes = 0
        for rel, meta in files.items():
            if not isinstance(rel, str):
                continue
            if rel.endswith(".onnx") and not onnx_rel:
                onnx_rel = rel
                if isinstance(meta, dict):
                    size_bytes = int(meta.get("size_bytes", 0) or 0)
            elif rel.endswith(".onnx.json") and not cfg_rel:
                cfg_rel = rel
        if not onnx_rel or not cfg_rel:
            continue
        lang = entry.get("language")
        if not isinstance(lang, dict):
            lang = {}
        lang_code = str(lang.get("code") or key.split("-", 1)[0])
        lang_name = str(lang.get("name_english") or lang_code)
        country = str(lang.get("country_english") or "").strip()
        if country and country.lower() not in lang_name.lower():
            lang_name = f"{lang_name} ({country})"
        speaker = str(entry.get("name") or key)
        quality = str(entry.get("quality") or "medium")
        specs.append(
            PiperVoiceSpec(
                key=str(key),
                name=speaker.replace("_", " ").title(),
                language_code=lang_code,
                language_name=lang_name,
                quality=quality,
                size_mb=round(size_bytes / (1024 * 1024), 1) if size_bytes else 60.0,
                onnx_url=f"{_PIPER_HF_BASE}/{onnx_rel}",
                config_url=f"{_PIPER_HF_BASE}/{cfg_rel}",
            )
        )
    specs.sort(key=lambda s: (s.language_name.lower(), s.name.lower(), s.quality.lower()))
    return specs


def fetch_piper_voice_catalog(*, force_refresh: bool = False, timeout: float = 12.0) -> list[PiperVoiceSpec]:
    """Return Piper voices from Hugging Face ``rhasspy/piper-voices`` (cached locally) or curated fallback."""
    cache_path = _piper_catalog_cache_path()
    if not force_refresh and cache_path.is_file():
        try:
            age = time.time() - cache_path.stat().st_mtime
            if age < _PIPER_CATALOG_TTL:
                data = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data:
                    parsed = _parse_piper_voices_json(data)
                    if parsed:
                        return parsed
        except OSError, ValueError, TypeError:
            pass

    try:
        resp = requests.get(PIPER_VOICES_JSON_URL, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, dict) and payload:
            parsed = _parse_piper_voices_json(payload)
            if parsed:
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_text(json.dumps(payload), encoding="utf-8")
                except OSError:
                    pass
                return parsed
    except requests.RequestException, ValueError:
        pass

    # Fallback to stale cache or curated built-in list
    if cache_path.is_file():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                parsed = _parse_piper_voices_json(data)
                if parsed:
                    return parsed
        except OSError, ValueError, TypeError:
            pass
    return list(CURATED_PIPER_VOICES)
