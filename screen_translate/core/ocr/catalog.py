"""Engine metadata and language mapping, without importing any ML framework.

Language identifiers follow PaddleOCR 3.7 (PP-OCRv5) and EasyOCR 1.7.2.
See their upstream language catalogs, linked in INSTALL.md.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_data_path

LOCAL_OCR_ENGINES = ("Tesseract", "PaddleOCR", "EasyOCR")
UNLIMITED_OCR_ENGINE = "Unlimited OCR"
VISION_ENGINE = "LLM vision"
OCR_ENGINES = (*LOCAL_OCR_ENGINES, UNLIMITED_OCR_ENGINE, VISION_ENGINE)
NEURAL_ENGINES = ("PaddleOCR", "EasyOCR")
RUNTIME_PACKAGES = {
    "PaddleOCR": ("paddleocr==3.7.0", "paddlepaddle==3.3.1"),
    "EasyOCR": ("easyocr==1.7.2",),
}

PADDLE_LANGUAGE_GROUPS = {
    "latin": "af az bs ca cs cy da de es et eu fi fr ga gl hr hu id is it ku la lb lt lv mi ms mt nl no oc pi pl pt qu rm ro rs_latin sk sl sq sv sw tl tr uz vi".split(),
    "arabic": "ar bal fa ps sd ug ur".split(),
    "eslav": "be ru uk".split(),
    "cyrillic": "abq ady ava ba bg bua che cv dar inh kaa kbd kk kv ky lbe lez mhr mk mn mo os rs_cyrillic sah tab tg tt tyv udm xal".split(),
    "devanagari": "ang bgc bh bho gom hi mah mai mr ne new sa sck".split(),
}
EASYOCR_LANGUAGES = "abq ady af ang ar as ava az be bg bgc bh bho bn bs ch_sim ch_tra che cs cy da dar de en es et fa fr ga gom hi hr hu id inh is it ja kbd kn ko ku la lbe lez lt lv mah mai mi mk mn mni mr ms mt ne new nl no oc pi pl pt ro rs_cyrillic rs_latin ru sa sck sk sl sq sv sw ta tab te th tjk tl tr ug uk ur uz vi".split()


def language_codes(engine: str) -> list[str]:
    """Return supported model language keys; installed models are tracked separately."""
    if engine == "EasyOCR":
        return sorted(EASYOCR_LANGUAGES)
    if engine == "PaddleOCR":
        return sorted(
            {"ch", "chinese_cht", "japan", "en", "korean", "th", "el", "te", "ta"}.union(
                *(set(codes) for codes in PADDLE_LANGUAGE_GROUPS.values())
            )
        )
    return []


def paddle_model_names(language: str, variant: str = "mobile", orientation: bool = False) -> dict[str, str]:
    """Choose explicit PP-OCRv5 model names so offline inference never downloads."""
    if variant not in {"mobile", "server"}:
        raise ValueError("PaddleOCR model size must be mobile or server.")
    if language in {"ch", "chinese_cht", "japan"}:
        recognition = f"PP-OCRv5_{variant}_rec"
    elif language == "en":
        recognition = "en_PP-OCRv5_mobile_rec"
    else:
        group = next((key for key, codes in PADDLE_LANGUAGE_GROUPS.items() if language in codes), language)
        recognition = f"{group}_PP-OCRv5_mobile_rec"
    models = {"text_detection": f"PP-OCRv5_{variant}_det", "text_recognition": recognition}
    if orientation:
        models["textline_orientation"] = "PP-LCNet_x1_0_textline_ori"
    return models


def resolve_neural_language(engine: str, selected: str, default: str, overrides: dict[str, str]) -> str | None:
    """Resolve overrides before aliases, preserving script distinctions."""
    supported = language_codes(engine)
    override = overrides.get(selected) or overrides.get(selected.lower())
    if override:
        return override if override in supported else None
    if selected.lower() == "auto":
        return default if default in supported else None
    aliases = {
        "zh": "ch" if engine == "PaddleOCR" else "ch_sim",
        "zh-cn": "ch" if engine == "PaddleOCR" else "ch_sim",
        "zh-hans": "ch" if engine == "PaddleOCR" else "ch_sim",
        "zh-tw": "chinese_cht" if engine == "PaddleOCR" else "ch_tra",
        "zh-hant": "chinese_cht" if engine == "PaddleOCR" else "ch_tra",
        "ja": "japan" if engine == "PaddleOCR" else "ja",
        "ko": "korean" if engine == "PaddleOCR" else "ko",
        "sr": "rs_cyrillic",
        "sr-latn": "rs_latin",
        "sr-cyrl": "rs_cyrillic",
        "fil": "tl",
        "tg": "tg" if engine == "PaddleOCR" else "tjk",
    }
    normalized = selected.replace("_", "-").lower()
    mapped = aliases.get(normalized, selected)
    if mapped in supported:
        return mapped
    base = normalized.split("-", 1)[0]
    # Unknown Chinese script variants should be explicitly overridden, not guessed.
    return base if base != "zh" and base in supported else None


def engine_key(engine: str) -> str:
    if engine not in NEURAL_ENGINES:
        raise ValueError(f"Not a neural OCR engine: {engine}")
    return engine.lower()


def default_ocr_directory() -> Path:
    return user_data_path("screen-translate", "Dadangdut33") / "ocr"


DEFAULT_VERSION_CACHE_TTL_SECONDS = 24 * 60 * 60
_VERSION_CACHE_LOCK = threading.Lock()


def version_cache_path() -> Path:
    """Return the JSON file path caching fetched OCR versions."""
    return default_ocr_directory() / "ocr_versions_cache.json"


def _version_cache_key(engine: str) -> str:
    return f"{engine}:{sys.platform}" if engine == "Tesseract" else engine


def read_cached_versions(
    engine: str,
    *,
    max_age_seconds: float | None = DEFAULT_VERSION_CACHE_TTL_SECONDS,
) -> tuple[list[str], str, bool]:
    """Return ``(versions, latest_version, is_fresh)`` from the local version cache."""
    path = version_cache_path()
    with _VERSION_CACHE_LOCK:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [], "", False
    if not isinstance(payload, dict):
        return [], "", False
    entry = payload.get(_version_cache_key(engine))
    if not isinstance(entry, dict):
        return [], "", False
    raw_versions = entry.get("versions", [])
    versions = (
        [str(v).strip() for v in raw_versions if isinstance(v, str) and v.strip()]
        if isinstance(raw_versions, list)
        else []
    )
    latest = str(entry.get("latest", "")).strip() or (versions[0] if versions else "")
    fetched_at = entry.get("fetched_at")
    if not isinstance(fetched_at, (int, float)):
        return versions, latest, False
    is_fresh = max_age_seconds is None or (time.time() - float(fetched_at)) < max_age_seconds
    return versions, latest, bool(versions) and is_fresh


def write_cached_versions(engine: str, versions: list[str], latest_version: str = "") -> None:
    """Persist fetched OCR engine versions atomically to the local cache file."""
    cleaned = [str(v).strip() for v in versions if isinstance(v, str) and v.strip()]
    latest = latest_version.strip() or (cleaned[0] if cleaned else "")
    path = version_cache_path()
    with _VERSION_CACHE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                payload = {}
        except (OSError, ValueError):
            payload = {}
        payload[_version_cache_key(engine)] = {
            "fetched_at": time.time(),
            "latest": latest,
            "versions": cleaned,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)


@dataclass(frozen=True)
class NeuralOCRConfig:
    engine: str
    model_directory: str = ""
    language: str = "en"
    device: str = "cpu"
    cpu_threads: int = 2
    max_image_size: int = 1600
    confidence: float = 0.3
    variant: str = "mobile"
    orientation: bool = False
    timeout: int = 120
    runtime_directory: str = ""

    @property
    def runtime_root(self) -> Path:
        from screen_translate.core.ocr.uv_runtime import default_runtime_base_directory

        version = RUNTIME_PACKAGES[self.engine][0].split("==")[1]
        base = Path(self.runtime_directory).expanduser() if self.runtime_directory else default_runtime_base_directory()
        return base / f"{engine_key(self.engine)}-{version}"

    @property
    def model_root(self) -> Path:
        from screen_translate.core.ocr.uv_runtime import default_model_base_directory

        base = Path(self.model_directory).expanduser() if self.model_directory else default_model_base_directory()
        return base / engine_key(self.engine)

    def model_id(self, language: str) -> str:
        if language not in language_codes(self.engine):
            raise ValueError(f"Unsupported {self.engine} language: {language}")
        suffix = f"-{self.variant}-{'rotated' if self.orientation else 'plain'}" if self.engine == "PaddleOCR" else ""
        # Device changes require a successful load on the new device before capture.
        device = self.device.replace(":", "_")
        if device not in {"cpu", "cuda", "mps", "gpu_0"}:
            raise ValueError(f"Unsupported OCR device: {self.device}")
        return f"{language}{suffix}-{device}"
