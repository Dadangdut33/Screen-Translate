"""Engine metadata and language mapping, without importing any ML framework.

Language identifiers follow PaddleOCR 3.7 (PP-OCRv5) and EasyOCR 1.7.2.
See their upstream language catalogs, linked in readme.md.
"""

from __future__ import annotations

import ast
import json
import re
import sys
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from platformdirs import user_data_path

from .catalog_cache import read_catalog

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
EASYOCR_LANGUAGE_GROUPS = {
    "latin": "af az bs cs cy da de en es et fr ga hr hu id is it ku la lt lv mi ms mt nl no oc pi pl pt ro rs_latin sk sl sq sv sw tl tr uz vi".split(),
    "arabic": "ar fa ug ur".split(),
    "bengali": "bn as mni".split(),
    "cyrillic": "ru rs_cyrillic be bg uk mn abq ady kbd ava dar inh che lbe lez tab tjk".split(),
    "devanagari": "hi mr ne bh mai ang bho mah sck new gom sa bgc".split(),
}
_PADDLE_SPECIFIC_LANGUAGES = {"ch", "chinese_cht", "japan", "en", "korean", "th", "el", "te", "ta", "ka"}

PADDLE_V6_DOCS_URL = "https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/algorithm/PP-OCRv6/PP-OCRv6.en.md"
PADDLE_PIPELINE_DOCS_URL = "https://paddlepaddle.github.io/PaddleOCR/main/en/version3.x/pipeline_usage/OCR.html"
PADDLE_HF_MODEL_BASE_URL = "https://huggingface.co/PaddlePaddle/"
PADDLE_HF_API_URL = "https://huggingface.co/api/models?author=PaddlePaddle&search=PP-OCR&limit=200"
EASYOCR_CONFIG_RAW_URL = "https://raw.githubusercontent.com/JaidedAI/EasyOCR/master/easyocr/config.py"
EASYOCR_READER_RAW_URL = "https://raw.githubusercontent.com/JaidedAI/EasyOCR/master/easyocr/easyocr.py"
PADDLE_LANGS_RAW_URL = "https://raw.githubusercontent.com/PaddlePaddle/PaddleOCR/main/paddleocr/_utils/langs.py"
PADDLE_OCR_PIPELINE_RAW_URL = "https://raw.githubusercontent.com/PaddlePaddle/PaddleOCR/main/paddleocr/_pipelines/ocr.py"
TESSDATA_CONTENTS_API_URL = "https://api.github.com/repos/tesseract-ocr/tessdata_fast/contents"


@dataclass(frozen=True)
class PaddleModelSpec:
    """Selectable PaddleOCR model profile with model names and documentation links."""

    id: str
    label: str
    family: str
    version: int
    tier: str
    summary: str
    det_model: str
    rec_model: str
    docs_url: str
    det_docs_url: str
    rec_docs_url: str
    lang_rec_models: tuple[tuple[str, str], ...] = ()
    unified_multilingual: bool = False
    custom: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialize model metadata to a JSON-compatible dictionary."""
        return {
            "id": self.id,
            "label": self.label,
            "family": self.family,
            "version": self.version,
            "tier": self.tier,
            "summary": self.summary,
            "det_model": self.det_model,
            "rec_model": self.rec_model,
            "docs_url": self.docs_url,
            "det_docs_url": self.det_docs_url,
            "rec_docs_url": self.rec_docs_url,
            "lang_rec_models": [[lang, model] for lang, model in self.lang_rec_models],
            "unified_multilingual": self.unified_multilingual,
            "custom": self.custom,
        }

    @classmethod
    def from_dict(cls, data: object) -> PaddleModelSpec | None:
        """Deserialize a cached or custom dictionary into a ``PaddleModelSpec`` if valid."""
        if not isinstance(data, dict):
            return None
        spec_id = str(data.get("id", "")).strip()
        label = str(data.get("label", "")).strip()
        family = str(data.get("family", "")).strip()
        det_model = str(data.get("det_model", "")).strip()
        rec_model = str(data.get("rec_model", "")).strip()
        if not (spec_id and label and family and det_model and rec_model):
            return None
        raw_ver = data.get("version", 5)
        try:
            version = int(raw_ver) if isinstance(raw_ver, (int, float, str)) else 5
        except ValueError:
            return None
        raw_langs = data.get("lang_rec_models", ())
        lang_pairs: list[tuple[str, str]] = []
        if isinstance(raw_langs, (list, tuple)):
            for pair in raw_langs:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    lang_k, model_v = str(pair[0]).strip(), str(pair[1]).strip()
                    if lang_k and model_v:
                        lang_pairs.append((lang_k, model_v))
        docs_url = str(data.get("docs_url", "")).strip() or f"{PADDLE_HF_MODEL_BASE_URL}{rec_model}"
        det_docs_url = str(data.get("det_docs_url", "")).strip() or f"{PADDLE_HF_MODEL_BASE_URL}{det_model}"
        rec_docs_url = str(data.get("rec_docs_url", "")).strip() or f"{PADDLE_HF_MODEL_BASE_URL}{rec_model}"
        return cls(
            id=spec_id,
            label=label,
            family=family,
            version=version,
            tier=str(data.get("tier", "")).strip() or "mobile",
            summary=str(data.get("summary", "")).strip(),
            det_model=det_model,
            rec_model=rec_model,
            docs_url=docs_url,
            det_docs_url=det_docs_url,
            rec_docs_url=rec_docs_url,
            lang_rec_models=tuple(lang_pairs),
            unified_multilingual=bool(data.get("unified_multilingual", False)),
            custom=bool(data.get("custom", False)),
        )


# Minimal offline seed used strictly before the first Hub refresh when no cache exists yet.
_OFFLINE_PADDLE_SEED: tuple[PaddleModelSpec, ...] = (
    PaddleModelSpec(
        id="mobile",
        label="PP-OCRv5 Mobile",
        family="PP-OCRv5",
        version=5,
        tier="mobile",
        summary="",
        det_model="PP-OCRv5_mobile_det",
        rec_model="PP-OCRv5_mobile_rec",
        docs_url=PADDLE_PIPELINE_DOCS_URL,
        det_docs_url=f"{PADDLE_HF_MODEL_BASE_URL}PP-OCRv5_mobile_det",
        rec_docs_url=f"{PADDLE_HF_MODEL_BASE_URL}PP-OCRv5_mobile_rec",
    ),
    PaddleModelSpec(
        id="server",
        label="PP-OCRv5 Server",
        family="PP-OCRv5",
        version=5,
        tier="server",
        summary="",
        det_model="PP-OCRv5_server_det",
        rec_model="PP-OCRv5_server_rec",
        docs_url=PADDLE_PIPELINE_DOCS_URL,
        det_docs_url=f"{PADDLE_HF_MODEL_BASE_URL}PP-OCRv5_server_det",
        rec_docs_url=f"{PADDLE_HF_MODEL_BASE_URL}PP-OCRv5_server_rec",
    ),
)

DEFAULT_PADDLE_OCR_MODELS: tuple[PaddleModelSpec, ...] = _OFFLINE_PADDLE_SEED
PADDLE_OCR_MODELS: tuple[PaddleModelSpec, ...] = _OFFLINE_PADDLE_SEED
_DEFAULT_PADDLE_BY_ID: dict[str, PaddleModelSpec] = {spec.id: spec for spec in _OFFLINE_PADDLE_SEED}
PADDLE_OCR_MODEL_BY_ID: dict[str, PaddleModelSpec] = dict(_DEFAULT_PADDLE_BY_ID)
_PADDLE_DET_RE = re.compile(r"^PP-OCRv(\d+)_([a-z0-9]+)_det$")
_PADDLE_REC_RE = re.compile(r"^PP-OCRv(\d+)_([a-z0-9]+)_rec(?:_([a-z0-9_]+))?$")
_PADDLE_LANG_REC_RE = re.compile(r"^([a-z_]+)_PP-OCRv(\d+)_([a-z0-9]+)_rec$")
_PADDLE_V5_RECOGNIZERS = {
    key: f"{key}_PP-OCRv5_mobile_rec"
    for key in ("en", "latin", "eslav", "arabic", "cyrillic", "devanagari", "korean", "th", "el", "te", "ta")
}
_PADDLE_V3_RECOGNIZERS = {
    key: f"{key}_PP-OCRv3_mobile_rec"
    for key in ("en", "latin", "arabic", "cyrillic", "devanagari", "chinese_cht", "japan", "korean", "ka", "te", "ta")
}
DEFAULT_VERSION_CACHE_TTL_SECONDS = 24 * 60 * 60
_TIER_SORT_ORDER = {"small": 0, "mobile": 0, "medium": 1, "server": 1, "tiny": 2}
_PADDLE_MODELS_CACHE_LOCK = threading.Lock()
_PADDLE_CUSTOM_MODELS_LOCK = threading.Lock()
_LANGUAGES_CACHE_LOCK = threading.Lock()
_CUSTOM_PROFILE_LANGS_LOCK = threading.Lock()
_VALID_LANGUAGE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")


@dataclass(frozen=True)
class CustomProfileLanguage:
    """User-added manual language entry scoped to a specific OCR engine profile."""

    key: str
    name: str
    recognizer: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "key": self.key,
            "name": self.name,
            "recognizer": self.recognizer,
        }

    @classmethod
    def from_dict(cls, data: object) -> CustomProfileLanguage | None:
        if not isinstance(data, dict):
            return None
        key = str(data.get("key", "")).strip()
        name = str(data.get("name", "")).strip()
        recognizer = str(data.get("recognizer", "")).strip()
        if not (key and name and is_valid_language_key(key)):
            return None
        return cls(key=key, name=name, recognizer=recognizer)


def is_valid_language_key(key: str) -> bool:
    """Return True when *key* is a safe OCR language identifier."""
    return bool(_VALID_LANGUAGE_KEY_RE.fullmatch(str(key or "").strip()))


def profile_custom_languages_path() -> Path:
    """Return the JSON file path storing user-added manual languages per OCR model profile."""
    return default_ocr_directory() / "ocr_profile_custom_languages.json"


def _parse_custom_profile_languages(
    payload: object, engine: str
) -> dict[str, tuple[CustomProfileLanguage, ...]]:
    engine_entry = payload.get(engine) if isinstance(payload, dict) else None
    if not isinstance(engine_entry, dict):
        return {}
    result: dict[str, tuple[CustomProfileLanguage, ...]] = {}
    for variant, raw_items in engine_entry.items():
        if not isinstance(variant, str) or not variant.strip() or not isinstance(raw_items, list):
            continue
        parsed: list[CustomProfileLanguage] = []
        seen: set[str] = set()
        for item in raw_items:
            entry = CustomProfileLanguage.from_dict(item)
            if entry is not None and entry.key not in seen:
                seen.add(entry.key)
                parsed.append(entry)
        if parsed:
            result[variant.strip()] = tuple(parsed)
    return result


def read_all_custom_profile_languages(engine: str) -> dict[str, list[CustomProfileLanguage]]:
    """Load all user-added manual languages for *engine* keyed by model profile ID."""
    with _CUSTOM_PROFILE_LANGS_LOCK:
        parsed = read_catalog(profile_custom_languages_path(), _parse_custom_profile_languages, engine) or {}
    return {variant: list(entries) for variant, entries in parsed.items()}


def read_custom_profile_languages(engine: str, variant: str) -> list[CustomProfileLanguage]:
    """Load user-added manual languages for a specific *(engine, variant)* profile."""
    cleaned = str(variant or "").strip()
    if not cleaned:
        return []
    return read_all_custom_profile_languages(engine).get(cleaned, [])


def custom_profile_language_map(engine: str, variant: str) -> dict[str, CustomProfileLanguage]:
    """Return ``{key: CustomProfileLanguage}`` for *(engine, variant)*."""
    return {entry.key: entry for entry in read_custom_profile_languages(engine, variant)}


def write_custom_profile_languages(
    engine: str,
    variant: str,
    entries: Iterable[CustomProfileLanguage],
) -> list[CustomProfileLanguage]:
    """Persist user-added manual languages for *(engine, variant)* atomically."""
    cleaned_variant = str(variant or "").strip()
    if not cleaned_variant:
        return []
    normalized: list[CustomProfileLanguage] = []
    seen: set[str] = set()
    for entry in entries:
        key = entry.key.strip()
        name = entry.name.strip()
        recognizer = entry.recognizer.strip()
        if not (key and name and is_valid_language_key(key)) or key in seen:
            continue
        seen.add(key)
        normalized.append(CustomProfileLanguage(key=key, name=name, recognizer=recognizer))
    path = profile_custom_languages_path()
    with _CUSTOM_PROFILE_LANGS_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                payload = {}
        except (OSError, ValueError):
            payload = {}
        engine_map = payload.get(engine)
        engine_dict = dict(engine_map) if isinstance(engine_map, dict) else {}
        if normalized:
            engine_dict[cleaned_variant] = [entry.to_dict() for entry in normalized]
        else:
            engine_dict.pop(cleaned_variant, None)
        if engine_dict:
            payload[engine] = engine_dict
        else:
            payload.pop(engine, None)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    return normalized


def upsert_custom_profile_language(
    engine: str,
    variant: str,
    entry: CustomProfileLanguage,
    *,
    previous_key: str = "",
) -> list[CustomProfileLanguage]:
    """Add or update a manual language entry on *(engine, variant)*."""
    key = entry.key.strip()
    name = entry.name.strip()
    if not key or not is_valid_language_key(key):
        raise ValueError("Enter a valid language key (letters, numbers, '-' or '_').")
    if not name:
        raise ValueError("Enter a display name for the language.")
    cleaned_prev = previous_key.strip()
    existing = [
        item
        for item in read_custom_profile_languages(engine, variant)
        if item.key not in {key, cleaned_prev}
    ]
    existing.append(CustomProfileLanguage(key=key, name=name, recognizer=entry.recognizer.strip()))
    return write_custom_profile_languages(engine, variant, existing)


def delete_custom_profile_language(engine: str, variant: str, key: str) -> list[CustomProfileLanguage]:
    """Remove a manual language entry from *(engine, variant)*."""
    cleaned_key = key.strip()
    remaining = [item for item in read_custom_profile_languages(engine, variant) if item.key != cleaned_key]
    return write_custom_profile_languages(engine, variant, remaining)


def profile_language_codes(engine: str, variant: str) -> list[str]:
    """Return engine language codes combined with any manual languages added to *variant*."""
    base_codes = set(language_codes(engine))
    for entry in read_custom_profile_languages(engine, variant):
        base_codes.add(entry.key)
    return sorted(base_codes)


def parse_paddle_hf_models(repo_ids: Iterable[str]) -> list[PaddleModelSpec]:
    """Parse PaddlePaddle Hugging Face repository IDs into ordered ``PaddleModelSpec`` items."""
    det_by_key: dict[tuple[int, str], str] = {}
    rec_by_key: dict[tuple[int, str], list[tuple[str, str]]] = {}
    lang_recs_by_ver: dict[int, dict[str, str]] = {}

    for raw_id in repo_ids:
        name = raw_id.strip().split("/", 1)[-1]
        if not name or name.endswith(("_onnx", "_safetensors", "_seal_det")):
            continue
        if m_det := _PADDLE_DET_RE.match(name):
            det_by_key[(int(m_det.group(1)), m_det.group(2))] = name
        elif m_rec := _PADDLE_REC_RE.match(name):
            ver, tier = int(m_rec.group(1)), m_rec.group(2)
            suffix = m_rec.group(3) or ""
            rec_by_key.setdefault((ver, tier), []).append((suffix, name))
        elif m_lang := _PADDLE_LANG_REC_RE.match(name):
            lang_key, ver = m_lang.group(1), int(m_lang.group(2))
            recognizers = lang_recs_by_ver.setdefault(ver, {})
            # Keep alternatives from different tiers independent of the Hub's result order.
            recognizers[f"{lang_key}:{m_lang.group(3)}"] = name

    discovered: dict[str, PaddleModelSpec] = {}
    for (ver, tier), det_name in det_by_key.items():
        rec_candidates = sorted(rec_by_key.get((ver, tier), []))
        if not rec_candidates:
            fallback_rec = next(
                (rname for (rver, _rtier), recs in rec_by_key.items() if rver == ver for rsuf, rname in recs if not rsuf),
                "",
            )
            if not fallback_rec:
                continue
            rec_candidates = [("", fallback_rec)]

        lang_tuple = tuple(sorted(lang_recs_by_ver.get(ver, {}).items()))

        for suffix, rec_name in rec_candidates:
            if ver == 5 and tier in {"mobile", "server"} and not suffix:
                spec_id = tier
            else:
                spec_id = f"ppocrv{ver}_{tier}" + (f"_{suffix}" if suffix else "")
            suffix_label = f" ({suffix.replace('_', ' ').title()})" if suffix else ""
            if ver == 6:
                docs_url = PADDLE_V6_DOCS_URL
            elif ver in {3, 4, 5}:
                docs_url = PADDLE_PIPELINE_DOCS_URL
            else:
                docs_url = f"{PADDLE_HF_MODEL_BASE_URL}{rec_name}"
            discovered[spec_id] = PaddleModelSpec(
                id=spec_id,
                label=f"PP-OCRv{ver} {tier.title()}{suffix_label}",
                family=f"PP-OCRv{ver}",
                version=ver,
                tier=f"{tier}_{suffix}" if suffix else tier,
                summary="",
                det_model=det_name,
                rec_model=rec_name,
                docs_url=docs_url,
                det_docs_url=f"{PADDLE_HF_MODEL_BASE_URL}{det_name}",
                rec_docs_url=f"{PADDLE_HF_MODEL_BASE_URL}{rec_name}",
                lang_rec_models=lang_tuple,
                unified_multilingual=ver >= 6,
            )

    return sorted(
        discovered.values(),
        key=lambda spec: (
            -spec.version,
            _TIER_SORT_ORDER.get(spec.tier, 4),
            spec.id,
        ),
    )


def paddle_models_cache_path() -> Path:
    """Return the JSON file path caching fetched PaddleOCR model profiles."""
    return default_ocr_directory() / "paddle_models_cache.json"


def paddle_custom_models_path() -> Path:
    """Return the JSON file path storing user-added custom PaddleOCR models."""
    return default_ocr_directory() / "paddle_models_custom.json"


def _parse_paddle_model_cache(payload: object, _engine: str) -> tuple[tuple[PaddleModelSpec, ...], float]:
    if not isinstance(payload, dict):
        return (), 0.0
    raw_models = payload.get("models", [])
    models = (
        tuple(spec for item in raw_models if (spec := PaddleModelSpec.from_dict(item)) is not None)
        if isinstance(raw_models, list)
        else ()
    )
    fetched_at_raw = payload.get("fetched_at", 0.0)
    fetched_at = float(fetched_at_raw) if isinstance(fetched_at_raw, (int, float)) else 0.0
    return models, fetched_at


def read_cached_paddle_models(
    *,
    max_age_seconds: float | None = DEFAULT_VERSION_CACHE_TTL_SECONDS,
) -> tuple[list[PaddleModelSpec], bool, float]:
    """Return ``(models, is_fresh, fetched_at)`` from the local PaddleOCR model cache."""
    with _PADDLE_MODELS_CACHE_LOCK:
        models, fetched_at = read_catalog(paddle_models_cache_path(), _parse_paddle_model_cache) or ((), 0.0)
    is_fresh = bool(models) and fetched_at > 0.0 and (
        max_age_seconds is None or (time.time() - fetched_at) < max_age_seconds
    )
    return list(models), is_fresh, fetched_at


def write_cached_paddle_models(models: list[PaddleModelSpec]) -> None:
    """Persist fetched PaddleOCR model profiles atomically to the local cache file."""
    path = paddle_models_cache_path()
    with _PADDLE_MODELS_CACHE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "fetched_at": time.time(),
            "models": [spec.to_dict() for spec in models if not spec.custom],
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)


def _parse_custom_paddle_models(payload: object, engine: str) -> tuple[PaddleModelSpec, ...]:
    models, _ = _parse_paddle_model_cache(payload, engine)
    return tuple(spec if spec.custom else replace(spec, custom=True) for spec in models)


def read_custom_paddle_models() -> list[PaddleModelSpec]:
    """Load user-added custom PaddleOCR models from disk."""
    with _PADDLE_CUSTOM_MODELS_LOCK:
        return list(read_catalog(paddle_custom_models_path(), _parse_custom_paddle_models) or ())


def write_custom_paddle_models(models: list[PaddleModelSpec]) -> None:
    """Persist user-added custom PaddleOCR models atomically to disk."""
    path = paddle_custom_models_path()
    with _PADDLE_CUSTOM_MODELS_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "models": [{**spec.to_dict(), "custom": True} for spec in models],
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)


def upsert_custom_paddle_model(spec: PaddleModelSpec) -> list[PaddleModelSpec]:
    """Add or update a user custom PaddleOCR model and return the saved custom list."""
    normalized = PaddleModelSpec(
        id=spec.id.strip(),
        label=spec.label.strip(),
        family=spec.family.strip() or "Custom",
        version=spec.version,
        tier=spec.tier.strip() or "custom",
        summary=spec.summary.strip(),
        det_model=spec.det_model.strip(),
        rec_model=spec.rec_model.strip(),
        docs_url=spec.docs_url.strip() or f"{PADDLE_HF_MODEL_BASE_URL}{spec.rec_model.strip()}",
        det_docs_url=spec.det_docs_url.strip() or f"{PADDLE_HF_MODEL_BASE_URL}{spec.det_model.strip()}",
        rec_docs_url=spec.rec_docs_url.strip() or f"{PADDLE_HF_MODEL_BASE_URL}{spec.rec_model.strip()}",
        lang_rec_models=spec.lang_rec_models,
        unified_multilingual=spec.unified_multilingual,
        custom=True,
    )
    existing = [m for m in read_custom_paddle_models() if m.id != normalized.id]
    existing.append(normalized)
    write_custom_paddle_models(existing)
    return existing


def delete_custom_paddle_model(model_id: str) -> list[PaddleModelSpec]:
    """Remove a user custom PaddleOCR model by ID and return the updated custom list."""
    updated = [m for m in read_custom_paddle_models() if m.id != model_id]
    write_custom_paddle_models(updated)
    return updated


def merge_paddle_models(
    hub_models: Iterable[PaddleModelSpec],
    custom_models: Iterable[PaddleModelSpec],
) -> list[PaddleModelSpec]:
    """Combine user custom models with Hub models without letting refreshes overwrite custom entries."""
    custom_list = list(custom_models)
    custom_ids = {m.id for m in custom_list}
    return [*custom_list, *(m for m in hub_models if m.id not in custom_ids)]


def get_paddle_ocr_models() -> tuple[PaddleModelSpec, ...]:
    """Return user custom models merged with cached Hub models (or the minimal offline seed)."""
    cached, _fresh, _fetched_at = read_cached_paddle_models(max_age_seconds=None)
    custom = read_custom_paddle_models()
    base = cached if cached else list(_OFFLINE_PADDLE_SEED)
    return tuple(merge_paddle_models(base, custom))


def paddle_model_spec(variant: str) -> PaddleModelSpec:
    """Return metadata and documentation links for a PaddleOCR model profile."""
    models = get_paddle_ocr_models()
    for spec in models:
        if spec.id == variant:
            return spec
    fallback_spec = _DEFAULT_PADDLE_BY_ID.get(variant)
    if fallback_spec is None:
        supported = ", ".join(s.id for s in models)
        raise ValueError(f"Unsupported PaddleOCR model '{variant}'. Choose one of: {supported}.")
    return fallback_spec


def paddle_language_groups() -> dict[str, list[str]]:
    """Return cached upstream PaddleOCR script groups, or offline fallback groups."""
    _langs, cached_groups, _fresh = read_cached_languages("PaddleOCR", max_age_seconds=None)
    return cached_groups if cached_groups else {k: list(v) for k, v in PADDLE_LANGUAGE_GROUPS.items()}


def language_codes(engine: str) -> list[str]:
    """Return supported model language keys (dynamic upstream cache when present, else offline seed)."""
    if engine == "EasyOCR":
        cached, _groups, _fresh = read_cached_languages("EasyOCR", max_age_seconds=None)
        return sorted(cached) if cached else sorted(EASYOCR_LANGUAGES)
    if engine == "PaddleOCR":
        cached, _groups, _fresh = read_cached_languages("PaddleOCR", max_age_seconds=None)
        if cached:
            return sorted(cached)
        return sorted(
            _PADDLE_SPECIFIC_LANGUAGES.union(
                *(set(codes) for codes in PADDLE_LANGUAGE_GROUPS.values())
            )
        )
    return []


def paddle_model_names(language: str, variant: str = "mobile", orientation: bool = False) -> dict[str, str]:
    """Choose explicit PaddleOCR model names for the selected profile so offline inference never downloads."""
    spec = paddle_model_spec(variant)
    recognition = paddle_recognition_models([language], spec).get(language)
    if recognition is None:
        raise ValueError(f"No PaddleOCR recognition model is available for '{language}'.")
    models = {
        "text_detection": spec.det_model,
        "text_recognition": recognition,
    }
    if orientation:
        models["textline_orientation"] = "PP-LCNet_x1_0_textline_ori"
    return models


def paddle_recognition_models(languages: Iterable[str], spec: PaddleModelSpec) -> dict[str, str]:
    """Resolve the selected profile first, then search published recognition checkpoints."""
    groups = paddle_language_groups()
    version_langs, _recognizers, _fresh = read_cached_language_mappings("PaddleOCR", max_age_seconds=None)
    custom_langs = custom_profile_language_map("PaddleOCR", spec.id)
    cached, _, _ = read_cached_paddle_models(max_age_seconds=None)
    checkpoints = {*_PADDLE_V3_RECOGNIZERS.values(), *_PADDLE_V5_RECOGNIZERS.values()}
    profiles = [*_OFFLINE_PADDLE_SEED, *cached, spec]
    for profile in profiles:
        if not profile.custom or profile == spec:
            checkpoints.update(model for _, model in profile.lang_rec_models)
    by_key: dict[str, list[tuple[int, str, str]]] = {}
    for model in checkpoints:
        if match := _PADDLE_LANG_REC_RE.fullmatch(model):
            key, version, tier = match.groups()
            by_key.setdefault(key, []).append((int(version), tier, model))

    dynamic_ver_langs = set(version_langs.get(str(spec.version), ()))

    def resolve(language: str) -> str | None:
        if custom_entry := custom_langs.get(language):
            return custom_entry.recognizer or spec.rec_model
        group = next((key for key, codes in groups.items() if language in codes), language)
        if language in groups.get("eslav", PADDLE_LANGUAGE_GROUPS["eslav"]):
            group = "eslav"
        elif language == "ku":
            group = "latin"
        if spec.custom and spec.unified_multilingual:
            return spec.rec_model
        if spec.unified_multilingual:
            if dynamic_ver_langs:
                if language in dynamic_ver_langs and not (language == "japan" and spec.tier == "tiny"):
                    return spec.rec_model
            else:
                if language in {"ch", "chinese_cht", "en"} or (group == "latin" and language != "pi"):
                    return spec.rec_model
                if language == "japan" and spec.tier != "tiny":
                    return spec.rec_model
        elif language == "ch" or (spec.version == 5 and language in {"chinese_cht", "japan"}):
            return spec.rec_model
        elif spec.id == "ppocrv4_server_doc" and language == "en":
            return spec.rec_model

        keys = tuple(dict.fromkeys((language, group, "cyrillic") if group == "eslav" else (language, group)))
        candidates = [
            (version, tier, model, priority)
            for priority, key in enumerate(keys)
            for version, tier, model in by_key.get(key, ())
        ]
        if language in {"chinese_cht", "japan"}:
            candidates.extend(
                (5, profile.tier, profile.rec_model, 0)
                for profile in _OFFLINE_PADDLE_SEED
            )

        def rank(candidate: tuple[int, str, str, int]) -> tuple[bool, int, bool, int, bool, str]:
            version, tier, model, priority = candidate
            # Prefer the selected generation and tier, then the nearest earlier generation.
            return (
                version > spec.version, abs(spec.version - version),
                tier != spec.tier, priority, tier != "mobile", model,
            )

        if candidates:
            return min(candidates, key=rank)[2]
        return None

    return {language: recognizer for language in languages if (recognizer := resolve(language)) is not None}


def is_native_paddle_model(rec: str, spec: PaddleModelSpec) -> bool:
    """Match the profile's recognizer or a language checkpoint from the same version and tier."""
    if rec == spec.rec_model:
        return True
    if spec.custom or spec.unified_multilingual:
        return False
    return rec.endswith(f"_PP-OCRv{spec.version}_{spec.tier}_rec")


def resolve_neural_language(
    engine: str, selected: str, default: str, overrides: dict[str, str], *, supported: list[str] | None = None
) -> str | None:
    """Resolve overrides before aliases, preserving script distinctions."""
    if supported is None:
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


def _extract_string_collection(node: ast.AST) -> list[str]:
    """Extract literal strings from an AST list, set, tuple, or ``frozenset(...)`` call."""
    target = node
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "frozenset"
        and len(node.args) == 1
    ):
        target = node.args[0]
    if not isinstance(target, (ast.List, ast.Set, ast.Tuple)):
        return []
    values: list[str] = []
    for elt in target.elts:
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and elt.value.strip():
            values.append(elt.value.strip())
    return values


def parse_easyocr_language_groups(source: str) -> dict[str, list[str]]:
    """Parse language groups from EasyOCR's upstream configuration."""
    tree = ast.parse(source)
    groups: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (
                isinstance(target, ast.Name)
                and target.id.endswith("_lang_list")
                and target.id != "all_lang_list"
            ):
                groups[target.id.removesuffix("_lang_list")] = _extract_string_collection(node.value)
    return groups


def parse_easyocr_config_languages(source: str) -> list[str]:
    """Return the language codes declared in EasyOCR's upstream configuration."""
    return sorted({code for codes in parse_easyocr_language_groups(source).values() for code in codes})


def _eval_string_set_expr(node: ast.AST, env: dict[str, set[str]]) -> set[str] | None:
    """Safely evaluate AST set literals and set operations (|, -, &) against *env*."""
    if isinstance(node, ast.Name):
        return set(env[node.id]) if node.id in env else None
    extracted = _extract_string_collection(node)
    if extracted or (
        isinstance(node, (ast.List, ast.Set, ast.Tuple))
        or (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "frozenset"
        )
    ):
        return set(extracted)
    if isinstance(node, ast.BinOp):
        left = _eval_string_set_expr(node.left, env)
        right = _eval_string_set_expr(node.right, env)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.BitOr):
            return left | right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.BitAnd):
            return left & right
    return None


def _extract_easyocr_model_key(body: list[ast.stmt]) -> str:
    """Extract ``'<model>'`` from ``model = recognition_models['genX']['<model>']``."""
    for stmt in body:
        if not isinstance(stmt, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "model" for t in stmt.targets):
            continue
        val = stmt.value
        if (
            isinstance(val, ast.Subscript)
            and isinstance(val.slice, ast.Constant)
            and isinstance(val.slice.value, str)
            and isinstance(val.value, ast.Subscript)
            and isinstance(val.value.value, ast.Name)
            and val.value.value.id == "recognition_models"
        ):
            return val.slice.value.strip()
    return ""


def parse_easyocr_standard_recognizers(
    reader_source: str,
    groups: dict[str, list[str]],
) -> dict[str, str]:
    """Parse EasyOCR's upstream ``Reader.__init__`` standard language-to-recognizer dispatch."""
    tree = ast.parse(reader_source)
    all_codes = sorted({code for codes in groups.values() for code in codes})
    if not all_codes:
        return {}
    group_by_var = {f"{name}_lang_list": list(codes) for name, codes in groups.items()}
    mapping: dict[str, str] = {}
    fallback_model = ""

    def _walk_if_chain(node: ast.If) -> None:
        nonlocal fallback_model
        model_name = _extract_easyocr_model_key(node.body)
        if model_name:
            test = node.test
            if (
                isinstance(test, ast.Compare)
                and len(test.ops) == 1
                and len(test.comparators) == 1
            ):
                op = test.ops[0]
                left, right = test.left, test.comparators[0]
                if (
                    isinstance(op, ast.Eq)
                    and isinstance(left, ast.Name)
                    and left.id == "lang_list"
                ):
                    for code in _extract_string_collection(right):
                        mapping.setdefault(code, model_name)
                elif (
                    isinstance(op, ast.In)
                    and isinstance(left, ast.Constant)
                    and isinstance(left.value, str)
                    and isinstance(right, ast.Name)
                    and right.id == "lang_list"
                ):
                    mapping.setdefault(left.value.strip(), model_name)
            elif isinstance(test, ast.BinOp) and isinstance(test.op, ast.BitAnd):
                for side in (test.left, test.right):
                    if (
                        isinstance(side, ast.Call)
                        and isinstance(side.func, ast.Name)
                        and side.func.id == "set"
                        and len(side.args) == 1
                        and isinstance(side.args[0], ast.Name)
                        and side.args[0].id in group_by_var
                    ):
                        for code in group_by_var[side.args[0].id]:
                            mapping.setdefault(code, model_name)
        if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
            _walk_if_chain(node.orelse[0])
        elif node.orelse:
            else_model = _extract_easyocr_model_key(node.orelse)
            if else_model:
                fallback_model = else_model

    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _extract_easyocr_model_key(node.body):
            if (
                isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Name)
                and node.test.left.id == "lang_list"
            ):
                _walk_if_chain(node)
                if mapping:
                    break

    if not mapping and not fallback_model:
        return {}
    default_rec = fallback_model or "latin_g2"
    return {code: mapping.get(code, default_rec) for code in all_codes}


def parse_paddle_upstream_catalog(
    langs_source: str,
    ocr_pipeline_source: str = "",
) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    """Parse PaddleOCR upstream ``langs.py`` and ``ocr.py`` into languages, groups, and per-version sets."""
    raw_sets: dict[str, list[str]] = {}
    tree = ast.parse(langs_source)
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in {
                "ESLAV_LANGS",
                "ARABIC_LANGS",
                "CYRILLIC_LANGS",
                "DEVANAGARI_LANGS",
                "LATIN_LANGS",
            }:
                raw_sets[target.id] = _extract_string_collection(node.value)

    redundant_aliases = {"french", "german"}
    has_short_latin = "fr" in raw_sets.get("LATIN_LANGS", []) or "de" in raw_sets.get("LATIN_LANGS", [])
    env: dict[str, set[str]] = {name: set(values) for name, values in raw_sets.items()}
    specific_langs = _PADDLE_SPECIFIC_LANGUAGES.copy()
    version_langs: dict[str, list[str]] = {}
    version_var_re = re.compile(r"^_PPOCRV(\d+)_LANGS$")

    if ocr_pipeline_source.strip():
        pipe_tree = ast.parse(ocr_pipeline_source)
        for stmt in pipe_tree.body:
            if not isinstance(stmt, ast.Assign):
                continue
            evaluated = _eval_string_set_expr(stmt.value, env)
            if evaluated is None:
                continue
            for pipe_target in stmt.targets:
                if not isinstance(pipe_target, ast.Name):
                    continue
                env[pipe_target.id] = evaluated
                if match := version_var_re.fullmatch(pipe_target.id):
                    cleaned_ver = sorted(
                        code for code in evaluated if not (has_short_latin and code in redundant_aliases)
                    )
                    if cleaned_ver:
                        version_langs[match.group(1)] = cleaned_ver
        for pipe_node in ast.walk(pipe_tree):
            if not isinstance(pipe_node, ast.Assign):
                continue
            for pipe_target in pipe_node.targets:
                if isinstance(pipe_target, ast.Name) and pipe_target.id == "SPECIFIC_LANGS":
                    extracted = _extract_string_collection(pipe_node.value)
                    if extracted:
                        specific_langs.update(extracted)

    # Match PaddleOCR's precedence for languages in more than one group.
    raw_group_order = (
        ("latin", raw_sets.get("LATIN_LANGS", [])),
        ("eslav", raw_sets.get("ESLAV_LANGS", [])),
        ("arabic", raw_sets.get("ARABIC_LANGS", [])),
        ("cyrillic", raw_sets.get("CYRILLIC_LANGS", [])),
        ("devanagari", raw_sets.get("DEVANAGARI_LANGS", [])),
    )
    groups: dict[str, list[str]] = {}
    seen_grouped: set[str] = set()
    # Skip redundant full-name aliases ('french', 'german') when short ISO codes ('fr', 'de') exist.
    for group_name, raw_codes in raw_group_order:
        filtered: list[str] = []
        for code in sorted(set(raw_codes)):
            if code in redundant_aliases and ("fr" in raw_codes or "de" in raw_codes):
                continue
            if code in seen_grouped:
                continue
            seen_grouped.add(code)
            filtered.append(code)
        if filtered:
            groups[group_name] = filtered

    all_languages = sorted(
        specific_langs.union(
            *(set(v) for v in groups.values()),
            *(set(v) for v in version_langs.values()),
        )
    )
    return all_languages, groups, version_langs


def parse_paddle_upstream_languages(
    langs_source: str,
    ocr_pipeline_source: str = "",
) -> tuple[list[str], dict[str, list[str]]]:
    """Parse PaddleOCR upstream ``langs.py`` and ``SPECIFIC_LANGS`` into languages and ordered groups."""
    all_languages, groups, _version_langs = parse_paddle_upstream_catalog(langs_source, ocr_pipeline_source)
    return all_languages, groups


def languages_cache_path() -> Path:
    """Return the JSON file path caching fetched upstream OCR language catalogs."""
    return default_ocr_directory() / "ocr_languages_cache.json"


def _parse_language_cache(
    payload: object, engine: str
) -> tuple[
    tuple[str, ...],
    dict[str, tuple[str, ...]],
    dict[str, tuple[str, ...]],
    dict[str, str],
    float | None,
]:
    entry = payload.get(engine) if isinstance(payload, dict) else None
    if not isinstance(entry, dict):
        return (), {}, {}, {}, None
    raw_langs = entry.get("languages", [])
    languages = (
        tuple(v.strip() for v in raw_langs if isinstance(v, str) and v.strip())
        if isinstance(raw_langs, list)
        else ()
    )
    raw_groups = entry.get("groups", {})
    groups: dict[str, tuple[str, ...]] = {}
    if isinstance(raw_groups, dict):
        for gk, gv in raw_groups.items():
            if isinstance(gk, str) and isinstance(gv, list):
                cleaned_gv = tuple(c.strip() for c in gv if isinstance(c, str) and c.strip())
                if cleaned_gv:
                    groups[gk] = cleaned_gv
    raw_ver_langs = entry.get("version_langs", {})
    version_langs: dict[str, tuple[str, ...]] = {}
    if isinstance(raw_ver_langs, dict):
        for vk, vv in raw_ver_langs.items():
            if isinstance(vk, str) and isinstance(vv, list):
                cleaned_vv = tuple(c.strip() for c in vv if isinstance(c, str) and c.strip())
                if cleaned_vv:
                    version_langs[vk.strip()] = cleaned_vv
    raw_recs = entry.get("recognizers", {})
    recognizers: dict[str, str] = {}
    if isinstance(raw_recs, dict):
        for rk, rv in raw_recs.items():
            if isinstance(rk, str) and isinstance(rv, str) and rk.strip() and rv.strip():
                recognizers[rk.strip()] = rv.strip()
    fetched_at = entry.get("fetched_at")
    return (
        languages,
        groups,
        version_langs,
        recognizers,
        float(fetched_at) if isinstance(fetched_at, (int, float)) else None,
    )


def read_cached_languages(
    engine: str,
    *,
    max_age_seconds: float | None = DEFAULT_VERSION_CACHE_TTL_SECONDS,
) -> tuple[list[str], dict[str, list[str]], bool]:
    """Return ``(languages, groups, is_fresh)`` from the local language catalog cache."""
    with _LANGUAGES_CACHE_LOCK:
        snapshot = read_catalog(languages_cache_path(), _parse_language_cache, engine)
    if snapshot is None:
        return [], {}, False
    languages, groups, _version_langs, _recognizers, fetched_at = snapshot
    is_fresh = bool(languages) and fetched_at is not None and (
        max_age_seconds is None or (time.time() - fetched_at) < max_age_seconds
    )
    return list(languages), {key: list(codes) for key, codes in groups.items()}, is_fresh


def read_cached_language_mappings(
    engine: str,
    *,
    max_age_seconds: float | None = DEFAULT_VERSION_CACHE_TTL_SECONDS,
) -> tuple[dict[str, list[str]], dict[str, str], bool]:
    """Return ``(version_langs, recognizers, is_fresh)`` from the local language catalog cache."""
    with _LANGUAGES_CACHE_LOCK:
        snapshot = read_catalog(languages_cache_path(), _parse_language_cache, engine)
    if snapshot is None:
        return {}, {}, False
    languages, _groups, version_langs, recognizers, fetched_at = snapshot
    is_fresh = bool(languages) and fetched_at is not None and (
        max_age_seconds is None or (time.time() - fetched_at) < max_age_seconds
    )
    return (
        {key: list(codes) for key, codes in version_langs.items()},
        dict(recognizers),
        is_fresh,
    )


def write_cached_languages(
    engine: str,
    languages: list[str],
    groups: dict[str, list[str]] | None = None,
    *,
    version_langs: dict[str, list[str]] | None = None,
    recognizers: dict[str, str] | None = None,
) -> None:
    """Persist fetched OCR language catalogs atomically to the local cache file."""
    cleaned = sorted({str(v).strip() for v in languages if isinstance(v, str) and v.strip()})
    path = languages_cache_path()
    with _LANGUAGES_CACHE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                payload = {}
        except (OSError, ValueError):
            payload = {}
        entry: dict[str, object] = {
            "fetched_at": time.time(),
            "languages": cleaned,
        }
        if groups:
            entry["groups"] = {k: sorted(set(v)) for k, v in groups.items() if v}
        if version_langs:
            entry["version_langs"] = {str(k): sorted(set(v)) for k, v in version_langs.items() if v}
        if recognizers:
            entry["recognizers"] = {str(k): str(v) for k, v in sorted(recognizers.items()) if k and v}
        payload[engine] = entry
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)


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
    resize_large_images: bool = True
    confidence: float = 0.3
    variant: str = "mobile"
    orientation: bool = False
    timeout: int = 120
    runtime_directory: str = ""
    allow_other_recognizers: bool = False

    @property
    def runtime_root(self) -> Path:
        from screen_translate.core.ocr.neural import runtime_directory

        return runtime_directory(self.engine, self.runtime_directory, self.device)

    @property
    def model_root(self) -> Path:
        from screen_translate.core.ocr.uv_runtime import default_model_base_directory

        base = Path(self.model_directory).expanduser() if self.model_directory else default_model_base_directory()
        return base / engine_key(self.engine)

    def supported_languages(self) -> list[str]:
        if self.engine == "EasyOCR" and not self.allow_other_recognizers:
            from screen_translate.core.ocr.model_catalog import easyocr_model_languages

            return easyocr_model_languages(self.variant)
        languages = profile_language_codes(self.engine, self.variant)
        if self.engine == "PaddleOCR":
            try:
                spec = paddle_model_spec(self.variant)
            except ValueError:
                return []
            custom_keys = set(custom_profile_language_map("PaddleOCR", spec.id))
            return [
                language for language, recognizer in paddle_recognition_models(languages, spec).items()
                if self.allow_other_recognizers
                or language in custom_keys
                or is_native_paddle_model(recognizer, spec)
            ]
        return languages

    def other_paddle_recognizer(self, language: str) -> str | None:
        """Return the recognizer from another profile family, if required for this language."""
        if self.engine != "PaddleOCR" or language not in profile_language_codes(self.engine, self.variant):
            return None
        if language in custom_profile_language_map("PaddleOCR", self.variant):
            return None
        try:
            spec = paddle_model_spec(self.variant)
        except ValueError:
            return None
        model = paddle_recognition_models([language], spec).get(language)
        return model if model and not is_native_paddle_model(model, spec) else None

    def alternate_recognizer(self, language: str) -> str | None:
        if self.engine == "EasyOCR":
            from screen_translate.core.ocr.model_catalog import easyocr_model_languages, easyocr_standard_recognizers

            if (
                language in profile_language_codes(self.engine, self.variant)
                and language not in easyocr_model_languages(self.variant)
            ):
                return easyocr_standard_recognizers().get(language)
            return None
        return self.other_paddle_recognizer(language)

    def model_id(self, language: str) -> str:
        if language not in profile_language_codes(self.engine, self.variant):
            raise ValueError(f"Unsupported {self.engine} language: {language}")
        if self.engine == "PaddleOCR":
            suffix = f"-{self.variant}-{'rotated' if self.orientation else 'plain'}"
        elif self.engine == "EasyOCR" and self.variant not in {"", "mobile", "craft_standard"}:
            suffix = f"-{self.variant}"
        else:
            suffix = ""
        # Device changes require a successful load on the new device before capture.
        device = self.device.replace(":", "_")
        if device not in {"cpu", "cuda", "mps", "gpu_0"}:
            raise ValueError(f"Unsupported OCR device: {self.device}")
        return f"{language}{suffix}-{device}"


_MULTI_MODEL_OCR_ENGINES: tuple[str, ...] = (*NEURAL_ENGINES, UNLIMITED_OCR_ENGINE)


def device_bucket(device: str) -> str:
    """Normalize an OCR compute device string to ``'cpu'``, ``'gpu'``, or ``''``."""
    cleaned = str(device or "").strip().lower()
    if not cleaned:
        return ""
    if cleaned.startswith("gpu") or cleaned in {"cuda", "mps"}:
        return "gpu"
    return "cpu"


def default_gpu_device(engine: str) -> str:
    """Return the platform-appropriate GPU device key for *engine*."""
    if engine == "PaddleOCR":
        return "gpu:0"
    if engine == "EasyOCR" and sys.platform == "darwin":
        return "mps"
    return "cuda"


def device_display_tag(device: str) -> str:
    """Return ``'CPU'`` or ``'GPU'`` for dropdown display, or ``''`` when unspecified."""
    bucket = device_bucket(device)
    if bucket == "gpu":
        return "GPU"
    if bucket == "cpu":
        return "CPU"
    return ""


def format_ocr_model_entry(engine: str, model_label: str, device: str = "") -> str:
    """Format an installed OCR model entry for dropdowns (``[Engine · GPU] Model`` or ``[Engine] Model``)."""
    cleaned_engine = str(engine or "").strip()
    cleaned_model = str(model_label or "").strip()
    if not cleaned_model:
        return cleaned_engine
    tag = device_display_tag(device)
    prefix = f"[{cleaned_engine} · {tag}]" if tag else f"[{cleaned_engine}]"
    return f"{prefix} {cleaned_model}"


def parse_ocr_model_selection(entry: str) -> tuple[str, str | None, str | None]:
    """Parse ``[Engine · GPU] Model`` or ``[Engine] Model`` into ``(base, model, device_bucket)``."""
    cleaned = str(entry or "").strip()
    for base in _MULTI_MODEL_OCR_ENGINES:
        for tag_fmt, bucket in (
            (" · GPU", "gpu"),
            (" · CPU", "cpu"),
            (" (GPU)", "gpu"),
            (" (CPU)", "cpu"),
        ):
            prefix = f"[{base}{tag_fmt}] "
            if cleaned.startswith(prefix):
                model_part = cleaned[len(prefix) :].strip()
                return base, (model_part or None), bucket
        plain_prefix = f"[{base}] "
        if cleaned.startswith(plain_prefix):
            model_part = cleaned[len(plain_prefix) :].strip()
            return base, (model_part or None), None
    return cleaned, None, None


def parse_ocr_model_entry(entry: str) -> tuple[str, str | None]:
    """Parse ``[Engine · GPU] Model`` or ``[Engine] Model`` into ``(base_engine, model_or_label)``."""
    base, model_part, _bucket = parse_ocr_model_selection(entry)
    return base, model_part


def ocr_model_display_label(engine: str, variant_or_model: str) -> str:
    """Return a clean human-readable display label for an OCR model variant/ID."""
    cleaned = str(variant_or_model or "").strip()
    if not cleaned:
        return ""
    if engine == "PaddleOCR":
        for p_spec in get_paddle_ocr_models():
            if p_spec.id == cleaned:
                return p_spec.label or cleaned
        return cleaned
    if engine in {"EasyOCR", UNLIMITED_OCR_ENGINE}:
        from .model_catalog import get_engine_models

        for e_spec in get_engine_models(engine):
            if e_spec.id == cleaned:
                return e_spec.label or cleaned
        return cleaned
    return cleaned


def resolve_ocr_variant_id(engine: str, model_or_label: str) -> str:
    """Resolve a display label or model ID back to the canonical variant ID for *engine*."""
    cleaned = str(model_or_label or "").strip()
    if not cleaned:
        return ""
    if engine == "PaddleOCR":
        for p_spec in get_paddle_ocr_models():
            if cleaned in {p_spec.id, p_spec.label}:
                return p_spec.id
        return cleaned
    if engine in {"EasyOCR", UNLIMITED_OCR_ENGINE}:
        from .model_catalog import get_engine_models

        for e_spec in get_engine_models(engine):
            if cleaned in {e_spec.id, e_spec.label}:
                return e_spec.id
        return cleaned
    return cleaned
