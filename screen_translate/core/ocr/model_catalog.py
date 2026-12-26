"""Unified dynamic/cached OCR model catalog and URL/ID metadata resolver."""

from __future__ import annotations

import ast
import json
import logging
import re
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

import requests

from screen_translate.core.ocr.base import OCRError
from screen_translate.core.ocr.catalog import (
    DEFAULT_VERSION_CACHE_TTL_SECONDS,
    EASYOCR_LANGUAGE_GROUPS,
    PADDLE_HF_MODEL_BASE_URL,
    PADDLE_PIPELINE_DOCS_URL,
    PADDLE_V6_DOCS_URL,
    UNLIMITED_OCR_ENGINE,
    PaddleModelSpec,
    custom_profile_language_map,
    default_ocr_directory,
    get_paddle_ocr_models,
    language_codes,
    profile_language_codes,
    read_cached_language_mappings,
    read_cached_languages,
)
from screen_translate.core.ocr.catalog_cache import read_catalog

EASYOCR_DOCS_URL = "https://www.jaided.ai/easyocr/modelhub/"
EASYOCR_REPO_URL = "https://github.com/JaidedAI/EasyOCR"
UNLIMITED_OCR_DOCS_URL = "https://github.com/baidu/Unlimited-OCR"
UNLIMITED_OCR_HF_URL = "https://huggingface.co/baidu/Unlimited-OCR-2"
HF_MODEL_BASE_URL = "https://huggingface.co/"
HF_API_MODEL_BASE_URL = "https://huggingface.co/api/models/"
logger = logging.getLogger(__name__)

_ENGINE_MODELS_CACHE_LOCK = threading.Lock()
_ENGINE_CUSTOM_MODELS_LOCK = threading.Lock()


@dataclass(frozen=True)
class OCRModelSpec:
    """Engine-agnostic model profile supporting PaddleOCR, EasyOCR, and Unlimited OCR."""

    engine: str
    id: str
    label: str
    family: str
    primary_model: str
    secondary_model: str = ""
    docs_url: str = ""
    primary_url: str = ""
    secondary_url: str = ""
    summary: str = ""
    custom: bool = False
    unified_multilingual: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialize this model spec to a JSON-compatible dictionary."""
        return {
            "engine": self.engine,
            "id": self.id,
            "label": self.label,
            "family": self.family,
            "primary_model": self.primary_model,
            "secondary_model": self.secondary_model,
            "docs_url": self.docs_url,
            "primary_url": self.primary_url,
            "secondary_url": self.secondary_url,
            "summary": self.summary,
            "custom": self.custom,
            "unified_multilingual": self.unified_multilingual,
        }

    @classmethod
    def from_dict(cls, engine: str, data: object) -> OCRModelSpec | None:
        """Deserialize a JSON dict for *engine* into an ``OCRModelSpec`` if valid."""
        if not isinstance(data, dict):
            return None
        spec_id = str(data.get("id", "")).strip()
        label = str(data.get("label", "")).strip()
        primary = str(data.get("primary_model", "")).strip()
        if not (spec_id and label and primary):
            return None
        return cls(
            engine=str(data.get("engine", "")).strip() or engine,
            id=spec_id,
            label=label,
            family=str(data.get("family", "")).strip() or engine,
            primary_model=primary,
            secondary_model=str(data.get("secondary_model", "")).strip(),
            docs_url=str(data.get("docs_url", "")).strip(),
            primary_url=str(data.get("primary_url", "")).strip(),
            secondary_url=str(data.get("secondary_url", "")).strip(),
            summary=str(data.get("summary", "")).strip(),
            custom=bool(data.get("custom", False)),
            unified_multilingual=bool(data.get("unified_multilingual", False)),
        )


def paddle_spec_to_ocr_spec(spec: PaddleModelSpec) -> OCRModelSpec:
    """Adapt a ``PaddleModelSpec`` into an ``OCRModelSpec`` for the shared selector UI."""
    return OCRModelSpec(
        engine="PaddleOCR",
        id=spec.id,
        label=spec.label,
        family=spec.family,
        primary_model=spec.det_model,
        secondary_model=spec.rec_model,
        docs_url=spec.docs_url,
        primary_url=spec.det_docs_url,
        secondary_url=spec.rec_docs_url,
        summary=spec.summary,
        custom=spec.custom,
        unified_multilingual=spec.unified_multilingual,
    )


def ocr_spec_to_paddle_spec(spec: OCRModelSpec) -> PaddleModelSpec:
    """Convert an ``OCRModelSpec`` back into a ``PaddleModelSpec`` for storage."""
    det = spec.primary_model.strip()
    rec = spec.secondary_model.strip() or det
    return PaddleModelSpec(
        id=spec.id.strip(),
        label=spec.label.strip(),
        family=spec.family.strip() or ("Custom" if spec.custom else "PaddleOCR"),
        version=99 if spec.custom else 5,
        tier="custom" if spec.custom else "mobile",
        summary=spec.summary.strip(),
        det_model=det,
        rec_model=rec,
        docs_url=spec.docs_url.strip() or f"{PADDLE_HF_MODEL_BASE_URL}{rec}",
        det_docs_url=spec.primary_url.strip() or f"{PADDLE_HF_MODEL_BASE_URL}{det}",
        rec_docs_url=spec.secondary_url.strip() or f"{PADDLE_HF_MODEL_BASE_URL}{rec}",
        unified_multilingual=spec.unified_multilingual,
        custom=spec.custom,
    )


# Minimal offline seeds used only before the first upstream refresh when offline.
_EASYOCR_OFFLINE_SEED: tuple[OCRModelSpec, ...] = (
    OCRModelSpec(
        engine="EasyOCR",
        id="craft_standard",
        label="CRAFT + Standard",
        family="EasyOCR",
        primary_model="craft",
        secondary_model="standard",
        docs_url=EASYOCR_DOCS_URL,
        primary_url=EASYOCR_DOCS_URL,
        secondary_url=EASYOCR_DOCS_URL,
    ),
    OCRModelSpec(
        engine="EasyOCR",
        id="dbnet18_standard",
        label="DBNet18 + Standard",
        family="EasyOCR",
        primary_model="dbnet18",
        secondary_model="standard",
        docs_url=EASYOCR_DOCS_URL,
        primary_url=EASYOCR_DOCS_URL,
        secondary_url=EASYOCR_DOCS_URL,
    ),
)

_UNLIMITED_OFFLINE_SEED: tuple[OCRModelSpec, ...] = (
    OCRModelSpec(
        engine=UNLIMITED_OCR_ENGINE,
        id="baidu/Unlimited-OCR-2",
        label="baidu/Unlimited-OCR-2",
        family="Baidu",
        primary_model="baidu/Unlimited-OCR-2",
        docs_url=UNLIMITED_OCR_HF_URL,
        primary_url=UNLIMITED_OCR_HF_URL,
    ),
    OCRModelSpec(
        engine=UNLIMITED_OCR_ENGINE,
        id="baidu/Unlimited-OCR",
        label="baidu/Unlimited-OCR",
        family="Baidu",
        primary_model="baidu/Unlimited-OCR",
        docs_url=UNLIMITED_OCR_DOCS_URL,
        primary_url=f"{HF_MODEL_BASE_URL}baidu/Unlimited-OCR",
    ),
)


def _offline_seed_for_engine(engine: str) -> tuple[OCRModelSpec, ...]:
    if engine == "EasyOCR":
        return _EASYOCR_OFFLINE_SEED
    if engine == UNLIMITED_OCR_ENGINE:
        return _UNLIMITED_OFFLINE_SEED
    return ()


def _ast_dict_str_value(node: ast.AST, key_name: str) -> str:
    if not isinstance(node, ast.Dict):
        return ""
    for k_node, v_node in zip(node.keys, node.values, strict=False):
        if isinstance(k_node, ast.Constant) and k_node.value == key_name and isinstance(v_node, ast.Constant):
            if isinstance(v_node.value, str):
                return v_node.value.strip()
    return ""


def parse_easyocr_config_models(source: str) -> list[OCRModelSpec]:
    """Parse ``detection_models`` and ``recognition_models`` from upstream EasyOCR ``config.py``."""
    tree = ast.parse(source)
    det_urls: dict[str, str] = {}
    rec_models_by_gen: list[tuple[str, str, str]] = []

    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if not isinstance(target, ast.Name) or not isinstance(node.value, ast.Dict):
                continue
            if target.id == "detection_models":
                for k_node, v_node in zip(node.value.keys, node.value.values, strict=False):
                    if isinstance(k_node, ast.Constant) and isinstance(k_node.value, str):
                        det_name = k_node.value.strip()
                        det_urls[det_name] = _ast_dict_str_value(v_node, "url") or EASYOCR_DOCS_URL
            elif target.id == "recognition_models":
                # Keep newer generations (gen2 before gen1) cleanly ordered.
                gen_entries: list[tuple[str, str, str]] = []
                for g_node, g_dict in zip(node.value.keys, node.value.values, strict=False):
                    if not (isinstance(g_node, ast.Constant) and isinstance(g_node.value, str)):
                        continue
                    gen_name = g_node.value.strip()
                    if not isinstance(g_dict, ast.Dict):
                        continue
                    for r_node, r_val in zip(g_dict.keys, g_dict.values, strict=False):
                        if isinstance(r_node, ast.Constant) and isinstance(r_node.value, str):
                            rec_key = r_node.value.strip()
                            rec_url = _ast_dict_str_value(r_val, "url") or EASYOCR_DOCS_URL
                            gen_entries.append((gen_name, rec_key, rec_url))
                gen_entries.sort(key=lambda item: (0 if "2" in item[0] else 1, item[0], item[1]))
                rec_models_by_gen.extend(gen_entries)

    specs: list[OCRModelSpec] = []
    craft_url = det_urls.get("craft", EASYOCR_DOCS_URL)
    for det_name, det_url in det_urls.items():
        det_label = "CRAFT" if det_name == "craft" else det_name.upper()
        specs.append(
            OCRModelSpec(
                engine="EasyOCR",
                id=f"{det_name}_standard",
                label=f"{det_label} + Standard",
                family="Detector",
                primary_model=det_name,
                secondary_model="standard",
                docs_url=EASYOCR_DOCS_URL,
                primary_url=det_url,
                secondary_url=EASYOCR_DOCS_URL,
            )
        )
    for gen_name, rec_key, rec_url in rec_models_by_gen:
        specs.append(
            OCRModelSpec(
                engine="EasyOCR",
                id=f"craft_{rec_key}",
                label=f"CRAFT + {rec_key}",
                family=f"Recognizer ({gen_name})",
                primary_model="craft",
                secondary_model=rec_key,
                docs_url=EASYOCR_DOCS_URL,
                primary_url=craft_url,
                secondary_url=rec_url,
            )
        )
    return specs


def engine_models_cache_path() -> Path:
    """Return the JSON file path caching fetched model lists for EasyOCR and Unlimited OCR."""
    return default_ocr_directory() / "ocr_models_cache.json"


def engine_custom_models_path() -> Path:
    """Return the JSON file path storing user custom models for EasyOCR and Unlimited OCR."""
    return default_ocr_directory() / "ocr_models_custom.json"


def _parse_engine_model_cache(payload: object, engine: str) -> tuple[tuple[OCRModelSpec, ...], float]:
    entry = payload.get(engine) if isinstance(payload, dict) else None
    if not isinstance(entry, dict):
        return (), 0.0
    raw_models = entry.get("models", [])
    models = (
        tuple(spec for item in raw_models if (spec := OCRModelSpec.from_dict(engine, item)) is not None)
        if isinstance(raw_models, list)
        else ()
    )
    fetched_at_raw = entry.get("fetched_at", 0.0)
    fetched_at = float(fetched_at_raw) if isinstance(fetched_at_raw, (int, float)) else 0.0
    return models, fetched_at


def read_cached_engine_models(
    engine: str,
    *,
    max_age_seconds: float | None = DEFAULT_VERSION_CACHE_TTL_SECONDS,
) -> tuple[list[OCRModelSpec], bool, float]:
    """Return ``(models, is_fresh, fetched_at)`` from ``ocr_models_cache.json``."""
    with _ENGINE_MODELS_CACHE_LOCK:
        models, fetched_at = read_catalog(engine_models_cache_path(), _parse_engine_model_cache, engine) or ((), 0.0)
    is_fresh = bool(models) and fetched_at > 0.0 and (
        max_age_seconds is None or (time.time() - fetched_at) < max_age_seconds
    )
    return list(models), is_fresh, fetched_at


def write_cached_engine_models(engine: str, models: list[OCRModelSpec]) -> None:
    """Persist fetched model specs for *engine* atomically to ``ocr_models_cache.json``."""
    path = engine_models_cache_path()
    with _ENGINE_MODELS_CACHE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                payload = {}
        except (OSError, ValueError):
            payload = {}
        stored = [spec.to_dict() for spec in models if not spec.custom]
        payload[engine] = {
            "fetched_at": time.time(),
            "models": stored,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
    logger.debug("Wrote cached engine models: engine=%s count=%d", engine, len(stored))


def _parse_custom_engine_models(payload: object, engine: str) -> tuple[OCRModelSpec, ...]:
    raw_models = payload.get(engine, []) if isinstance(payload, dict) else []
    if not isinstance(raw_models, list):
        return ()
    result: list[OCRModelSpec] = []
    for item in raw_models:
        spec = OCRModelSpec.from_dict(engine, item)
        if spec is None:
            continue
        if not spec.custom or spec.engine != engine:
            spec = replace(spec, engine=engine, custom=True)
        result.append(spec)
    return tuple(result)


def read_custom_engine_models(engine: str) -> list[OCRModelSpec]:
    """Load user-added custom models for *engine* from ``ocr_models_custom.json``."""
    with _ENGINE_CUSTOM_MODELS_LOCK:
        return list(read_catalog(engine_custom_models_path(), _parse_custom_engine_models, engine) or ())


def write_custom_engine_models(engine: str, models: list[OCRModelSpec]) -> None:
    """Persist user-added custom models for *engine* atomically to ``ocr_models_custom.json``."""
    path = engine_custom_models_path()
    with _ENGINE_CUSTOM_MODELS_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                payload = {}
        except (OSError, ValueError):
            payload = {}
        payload[engine] = [{**spec.to_dict(), "engine": engine, "custom": True} for spec in models]
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)


def upsert_custom_engine_model(engine: str, spec: OCRModelSpec) -> list[OCRModelSpec]:
    """Add or replace a user custom model for *engine* and return the saved custom list."""
    normalized = OCRModelSpec(
        engine=engine,
        id=spec.id.strip(),
        label=spec.label.strip(),
        family=spec.family.strip() or "Custom",
        primary_model=spec.primary_model.strip(),
        secondary_model=spec.secondary_model.strip(),
        docs_url=spec.docs_url.strip(),
        primary_url=spec.primary_url.strip(),
        secondary_url=spec.secondary_url.strip(),
        summary=spec.summary.strip(),
        custom=True,
        unified_multilingual=spec.unified_multilingual,
    )
    existing = [m for m in read_custom_engine_models(engine) if m.id != normalized.id]
    existing.append(normalized)
    write_custom_engine_models(engine, existing)
    return existing


def delete_custom_engine_model(engine: str, model_id: str) -> list[OCRModelSpec]:
    """Delete a user custom model for *engine* by ID and return the remaining custom list."""
    updated = [m for m in read_custom_engine_models(engine) if m.id != model_id]
    write_custom_engine_models(engine, updated)
    return updated


def merge_engine_models(
    hub_models: Iterable[OCRModelSpec],
    custom_models: Iterable[OCRModelSpec],
) -> list[OCRModelSpec]:
    """Merge user custom models ahead of Hub/cached models without losing custom entries on refresh."""
    custom_list = list(custom_models)
    custom_ids = {m.id for m in custom_list}
    return [*custom_list, *(m for m in hub_models if m.id not in custom_ids)]


def get_engine_models(engine: str) -> tuple[OCRModelSpec, ...]:
    """Return all active models (custom + cached or offline seed) for *engine*."""
    if engine == "PaddleOCR":
        return tuple(paddle_spec_to_ocr_spec(s) for s in get_paddle_ocr_models())
    cached, _fresh, _fetched_at = read_cached_engine_models(engine, max_age_seconds=None)
    custom = read_custom_engine_models(engine)
    base = cached if cached else list(_offline_seed_for_engine(engine))
    return tuple(merge_engine_models(base, custom))


def engine_model_spec(engine: str, variant: str) -> OCRModelSpec | None:
    """Look up a specific *variant* ID in *engine*'s active catalog."""
    for spec in get_engine_models(engine):
        if spec.id == variant:
            return spec
    return None


def easyocr_model_names(variant: str = "craft_standard") -> dict[str, str]:
    """Resolve EasyOCR ``detect_network`` and ``recog_network`` arguments for *variant*."""
    spec = engine_model_spec("EasyOCR", variant)
    if spec is None:
        return {"detect_network": "craft", "recog_network": "standard"}
    return {
        "detect_network": spec.primary_model or "craft",
        "recog_network": spec.secondary_model or "standard",
    }


def easyocr_model_languages(variant: str) -> list[str]:
    """Return language keys supported natively by the selected EasyOCR recognizer."""
    network = easyocr_model_names(variant)["recog_network"]
    supported = profile_language_codes("EasyOCR", variant)
    custom_keys = set(custom_profile_language_map("EasyOCR", variant))
    script, separator, generation = network.rpartition("_")
    if not separator or generation not in {"g1", "g2"}:
        return supported
    standard = easyocr_standard_recognizers()
    matched_by_rec = {code for code, rec in standard.items() if rec == network}
    aliases = {
        "english": "en", "zh_sim": "ch_sim", "zh_tra": "ch_tra", "japanese": "ja",
        "korean": "ko", "thai": "th", "tamil": "ta", "telugu": "te", "kannada": "kn",
    }
    if matched_by_rec:
        codes = {*matched_by_rec, "en", *custom_keys}
    elif script in aliases:
        codes = {aliases[script], "en", *custom_keys}
    elif script in EASYOCR_LANGUAGE_GROUPS:
        _, groups, _ = read_cached_languages("EasyOCR", max_age_seconds=None)
        codes = {*groups.get(script, EASYOCR_LANGUAGE_GROUPS[script]), "en", *custom_keys}
    else:
        return supported
    return [code for code in supported if code in codes]


def easyocr_standard_recognizers() -> dict[str, str]:
    """Map language keys to the recognizer EasyOCR selects in Standard mode (dynamic cache + fallback)."""
    _, groups, _ = read_cached_languages("EasyOCR", max_age_seconds=None)
    _ver_langs, cached_recs, _fresh = read_cached_language_mappings("EasyOCR", max_age_seconds=None)
    all_langs = language_codes("EasyOCR")
    if cached_recs:
        models = {code: cached_recs.get(code, "latin_g2") for code in all_langs}
        return models
    models = dict.fromkeys(all_langs, "latin_g2")
    for script, network in (
        ("cyrillic", "cyrillic_g2"), ("devanagari", "devanagari_g1"),
        ("arabic", "arabic_g1"), ("bengali", "bengali_g1"),
    ):
        models.update(dict.fromkeys(groups.get(script, EASYOCR_LANGUAGE_GROUPS[script]), network))
    models.update({
        "en": "english_g2", "th": "thai_g1", "ch_tra": "zh_tra_g1", "ch_sim": "zh_sim_g2",
        "ja": "japanese_g2", "ko": "korean_g2", "ta": "tamil_g1", "te": "telugu_g2", "kn": "kannada_g2",
    })
    return models


def easyocr_recognition_models(languages: Iterable[str], variant: str = "craft_standard") -> dict[str, str]:
    """Map each EasyOCR language in *languages* to the recognition model *variant* uses."""
    network = easyocr_model_names(variant)["recog_network"]
    native = set(easyocr_model_languages(variant))
    standard = easyocr_standard_recognizers()
    custom_map = custom_profile_language_map("EasyOCR", variant)
    default_custom_rec = network if network != "standard" else "latin_g2"
    result: dict[str, str] = {}
    for code in languages:
        if custom_entry := custom_map.get(code):
            result[code] = custom_entry.recognizer or default_custom_rec
        elif code in standard:
            result[code] = network if network != "standard" and code in native else standard[code]
    return result


def unlimited_model_specs_from_ids(
    model_ids: Iterable[str],
    *,
    docs_base_url: str = "",
) -> list[OCRModelSpec]:
    """Convert raw Unlimited OCR model ID strings into clean ``OCRModelSpec`` entries."""
    specs: list[OCRModelSpec] = []
    seen: set[str] = set()
    for raw_id in model_ids:
        mid = str(raw_id).strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        if "/" in mid:
            family = mid.split("/", 1)[0]
            model_url = f"{HF_MODEL_BASE_URL}{mid}"
            docs_url = docs_base_url or model_url
        else:
            family = "Server" if docs_base_url else "Unlimited OCR"
            docs_url = docs_base_url or UNLIMITED_OCR_DOCS_URL
            model_url = docs_url
        specs.append(
            OCRModelSpec(
                engine=UNLIMITED_OCR_ENGINE,
                id=mid,
                label=mid,
                family=family,
                primary_model=mid,
                docs_url=docs_url,
                primary_url=model_url,
            )
        )
    return specs


def _parse_hf_repo_from_input(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith(("http://", "https://")):
        parsed = urlparse(cleaned)
        host = parsed.netloc.lower()
        if host in {"huggingface.co", "www.huggingface.co", "hf.co"}:
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2 and parts[0] not in {"models", "datasets", "spaces", "docs", "api"}:
                return f"{parts[0]}/{parts[1]}"
        return ""
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", cleaned):
        return cleaned
    return ""


def _parse_github_repo_from_input(raw: str) -> tuple[str, str]:
    """Return ``(owner/repo, release_asset_stem)`` if *raw* points to GitHub."""
    cleaned = raw.strip()
    if not cleaned.startswith(("http://", "https://")):
        return "", ""
    parsed = urlparse(cleaned)
    if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        return "", ""
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return "", ""
    repo = f"{parts[0]}/{parts[1]}"
    stem = ""
    if len(parts) >= 5 and parts[2] == "releases" and parts[3] == "download":
        filename = parts[-1]
        for suffix in (".zip", ".tar.gz", ".pth", ".pt", ".onnx", ".traineddata"):
            if filename.endswith(suffix):
                stem = filename[: -len(suffix)]
                break
        if not stem:
            stem = filename
    return repo, stem


def _hf_model_summary(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    parts: list[str] = []
    if lib := str(payload.get("library_name", "")).strip():
        parts.append(lib)
    if tag := str(payload.get("pipeline_tag", "")).strip():
        parts.append(tag)
    return " · ".join(parts)


def resolve_model_metadata_from_input(
    engine: str,
    raw_input: str,
    *,
    proxies: dict[str, str] | None = None,
) -> dict[str, str]:
    """Fetch factual model metadata from Hugging Face, GitHub, or bare model IDs (run off GUI thread)."""
    cleaned = raw_input.strip()
    if not cleaned:
        raise OCRError("Enter a Hugging Face URL, GitHub URL, or Model ID first.")

    headers = {"User-Agent": "Screen-Translate"}
    logger.debug("Resolving model metadata: engine=%s input=%r", engine, cleaned)

    # 1. GitHub repo or release asset URL
    gh_repo, asset_stem = _parse_github_repo_from_input(cleaned)
    if gh_repo:
        logger.info("Resolving GitHub model metadata: engine=%s repo=%s", engine, gh_repo)
        description = ""
        html_url = f"https://github.com/{gh_repo}"
        try:
            resp = requests.get(
                f"https://api.github.com/repos/{gh_repo}",
                headers={"Accept": "application/vnd.github+json", **headers},
                timeout=10,
                proxies=proxies,
            )
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict):
                description = str(data.get("description", "") or "").strip()
                html_url = str(data.get("html_url", "") or html_url).strip()
        except (requests.RequestException, ValueError) as exc:
            raise OCRError(f"Could not fetch GitHub metadata for '{gh_repo}': {exc}") from None

        model_name = asset_stem or gh_repo.split("/", 1)[1]
        if engine == UNLIMITED_OCR_ENGINE:
            return {
                "label": model_name,
                "primary_model": gh_repo,
                "secondary_model": "",
                "docs_url": html_url,
                "primary_url": cleaned,
                "secondary_url": "",
                "summary": description,
                "source": "GitHub",
            }
        if engine == "EasyOCR":
            is_det = any(k in model_name.lower() for k in ("craft", "dbnet", "det"))
            return {
                "label": f"{model_name} + Standard" if is_det else f"CRAFT + {model_name}",
                "primary_model": model_name if is_det else "craft",
                "secondary_model": "standard" if is_det else model_name,
                "docs_url": html_url,
                "primary_url": cleaned if is_det else EASYOCR_DOCS_URL,
                "secondary_url": EASYOCR_DOCS_URL if is_det else cleaned,
                "summary": description,
                "source": "GitHub",
            }
        return {
            "label": model_name,
            "primary_model": model_name,
            "secondary_model": model_name,
            "docs_url": html_url,
            "primary_url": cleaned,
            "secondary_url": cleaned,
            "summary": description,
            "source": "GitHub",
        }

    # 2. Hugging Face URL, owner/repo ID, or bare PaddleOCR checkpoint name (PP-OCR...)
    hf_repo = _parse_hf_repo_from_input(cleaned)
    bare_paddle_repo = f"PaddlePaddle/{cleaned}" if (not hf_repo and cleaned.startswith("PP-OCR")) else ""
    target_hf = hf_repo or bare_paddle_repo
    if target_hf:
        logger.info("Resolving Hugging Face model metadata: engine=%s repo=%s", engine, target_hf)
        try:
            resp = requests.get(
                f"{HF_API_MODEL_BASE_URL}{target_hf}",
                headers=headers,
                timeout=10,
                proxies=proxies,
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise OCRError(f"Could not fetch Hugging Face metadata for '{target_hf}': {exc}") from None

        repo_id = str(payload.get("id", target_hf)).strip() if isinstance(payload, dict) else target_hf
        owner, repo_name = repo_id.split("/", 1) if "/" in repo_id else ("", repo_id)
        hf_url = f"{HF_MODEL_BASE_URL}{repo_id}"
        summary = _hf_model_summary(payload)

        if engine == UNLIMITED_OCR_ENGINE:
            return {
                "label": repo_id,
                "primary_model": repo_id,
                "secondary_model": "",
                "docs_url": hf_url,
                "primary_url": hf_url,
                "secondary_url": "",
                "summary": summary,
                "source": "Hugging Face",
            }

        if engine == "PaddleOCR":
            det_name = repo_name
            rec_name = repo_name
            det_url = hf_url
            rec_url = hf_url
            sibling_candidate = ""
            if repo_name.endswith("_det"):
                sibling_candidate = f"{repo_name[:-4]}_rec"
            elif repo_name.endswith("_rec"):
                sibling_candidate = f"{repo_name[:-4]}_det"

            if sibling_candidate and owner:
                sib_id = f"{owner}/{sibling_candidate}"
                try:
                    sib_resp = requests.get(
                        f"{HF_API_MODEL_BASE_URL}{sib_id}",
                        headers=headers,
                        timeout=6,
                        proxies=proxies,
                    )
                    if sib_resp.ok:
                        if repo_name.endswith("_det"):
                            rec_name = sibling_candidate
                            rec_url = f"{HF_MODEL_BASE_URL}{sib_id}"
                        else:
                            det_name = sibling_candidate
                            det_url = f"{HF_MODEL_BASE_URL}{sib_id}"
                except requests.RequestException:
                    pass

            clean_label = det_name[:-4].replace("_", " ") if det_name.endswith("_det") else repo_name.replace("_", " ")
            docs_url = PADDLE_V6_DOCS_URL if "PP-OCRv6" in repo_name else PADDLE_PIPELINE_DOCS_URL
            return {
                "label": clean_label,
                "primary_model": det_name,
                "secondary_model": rec_name,
                "docs_url": docs_url,
                "primary_url": det_url,
                "secondary_url": rec_url,
                "summary": summary,
                "source": "Hugging Face",
            }

        # EasyOCR from Hugging Face repo
        return {
            "label": f"CRAFT + {repo_name}",
            "primary_model": "craft",
            "secondary_model": repo_name,
            "docs_url": hf_url,
            "primary_url": EASYOCR_DOCS_URL,
            "secondary_url": hf_url,
            "summary": summary,
            "source": "Hugging Face",
        }

    # 3. Direct non-HF URL or bare local key
    if cleaned.startswith(("http://", "https://")):
        parsed = urlparse(cleaned)
        name = Path(parsed.path).name or cleaned
        return {
            "label": name,
            "primary_model": cleaned if engine == UNLIMITED_OCR_ENGINE else name,
            "secondary_model": "" if engine == UNLIMITED_OCR_ENGINE else name,
            "docs_url": cleaned,
            "primary_url": cleaned,
            "secondary_url": "" if engine == UNLIMITED_OCR_ENGINE else cleaned,
            "summary": "",
            "source": "URL",
        }

    if engine == "EasyOCR":
        matched = next(
            (
                m
                for m in get_engine_models("EasyOCR")
                if cleaned in {m.id, m.primary_model, m.secondary_model}
            ),
            None,
        )
        if matched is not None:
            return {
                "label": matched.label,
                "primary_model": matched.primary_model,
                "secondary_model": matched.secondary_model,
                "docs_url": matched.docs_url,
                "primary_url": matched.primary_url,
                "secondary_url": matched.secondary_url,
                "summary": matched.summary,
                "source": "EasyOCR catalog",
            }
        is_det = cleaned.lower() in {"craft", "dbnet18", "dbnet50"}
        return {
            "label": f"{cleaned} + Standard" if is_det else f"CRAFT + {cleaned}",
            "primary_model": cleaned if is_det else "craft",
            "secondary_model": "standard" if is_det else cleaned,
            "docs_url": EASYOCR_DOCS_URL,
            "primary_url": EASYOCR_DOCS_URL,
            "secondary_url": EASYOCR_DOCS_URL,
            "summary": "",
            "source": "ID",
        }

    return {
        "label": cleaned,
        "primary_model": cleaned,
        "secondary_model": "" if engine == UNLIMITED_OCR_ENGINE else cleaned,
        "docs_url": UNLIMITED_OCR_DOCS_URL if engine == UNLIMITED_OCR_ENGINE else f"{HF_MODEL_BASE_URL}{cleaned}",
        "primary_url": f"{HF_MODEL_BASE_URL}{cleaned}",
        "secondary_url": "",
        "summary": "",
        "source": "ID",
    }
