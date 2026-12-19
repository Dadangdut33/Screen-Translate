"""Profile normalization and lookup helpers for multi-model LLM providers."""

from __future__ import annotations

import uuid
from typing import Any

RESERVED_OCR_NAMES: set[str] = {
    "Tesseract",
    "PaddleOCR",
    "EasyOCR",
    "Unlimited OCR",
    "LLM vision",
}

RESERVED_TRANSLATION_NAMES: set[str] = {
    "None",
    "Argos Translate",
    "LibreTranslate",
    "DeepL (official)",
    "DeepL (official · Chain)",
    "DeepL (official · Random)",
    "OpenRouter",
    "OpenAI-compatible",
}


def _safe_int(value: Any, default: int, *, minimum: int = 1, maximum: int = 100000) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def unique_profile_name(
    base: str,
    existing: list[dict[str, Any]],
    *,
    reserved: set[str] | None = None,
    exclude_id: str = "",
) -> str:
    """Return a non-empty case-insensitively unique profile name avoiding *reserved*."""
    candidate = str(base or "").strip() or "Profile"
    taken: set[str] = {name.casefold() for name in (reserved or set())}
    for row in existing:
        if exclude_id and str(row.get("id", "")).strip() == exclude_id:
            continue
        existing_name = str(row.get("name", "")).strip()
        if existing_name:
            taken.add(existing_name.casefold())

    if candidate.casefold() not in taken:
        return candidate
    suffix = 2
    while True:
        numbered = f"{candidate} ({suffix})"
        if numbered.casefold() not in taken:
            return numbered
        suffix += 1


def _clean_rows(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def normalize_vision_profiles(raw: Any) -> list[dict[str, Any]]:
    """Normalize saved Vision LLM profiles from QSettings."""
    from screen_translate.config.settings import DEFAULTS

    reserved_cf = {n.casefold() for n in RESERVED_OCR_NAMES}
    seen_names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for row in _clean_rows(raw):
        name = str(row.get("name", "")).strip()
        if not name or name.casefold() in reserved_cf or name.casefold() in seen_names:
            continue
        seen_names.add(name.casefold())
        pid = str(row.get("id", "")).strip() or uuid.uuid4().hex[:12]
        normalized.append(
            {
                "id": pid,
                "name": name,
                "base_url": str(
                    row.get("base_url", DEFAULTS.get("vision_base_url", "http://127.0.0.1:1234/v1"))
                ).strip(),
                "api_key": str(row.get("api_key", "")),
                "model": str(row.get("model", "")).strip(),
                "timeout": _safe_int(row.get("timeout", DEFAULTS.get("vision_timeout", 120)), 120, minimum=10, maximum=900),
                "max_image_size": _safe_int(
                    row.get("max_image_size", DEFAULTS.get("vision_max_image_size", 2048)),
                    2048,
                    minimum=320,
                    maximum=4096,
                ),
                "resize_large_images": bool(
                    row.get("resize_large_images", DEFAULTS.get("vision_resize_large_images", True))
                ),
                "prompt": str(row.get("prompt", "")),
                "verified_config": str(row.get("verified_config", "")),
            }
        )
    return normalized


def normalize_openrouter_profiles(raw: Any) -> list[dict[str, Any]]:
    """Normalize saved OpenRouter translation profiles from QSettings."""
    from screen_translate.config.settings import DEFAULTS

    reserved_cf = {n.casefold() for n in RESERVED_TRANSLATION_NAMES}
    seen_names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    default_sys = str(DEFAULTS.get("openrouter_system_prompt_template", ""))
    default_user = str(DEFAULTS.get("openrouter_user_prompt_template", "{{text}}"))
    default_url = str(DEFAULTS.get("openrouter_base_url", "https://openrouter.ai/api/v1"))
    default_model = str(DEFAULTS.get("openrouter_model", "openrouter/free"))
    for row in _clean_rows(raw):
        name = str(row.get("name", "")).strip()
        if not name or name.casefold() in reserved_cf or name.casefold() in seen_names:
            continue
        seen_names.add(name.casefold())
        pid = str(row.get("id", "")).strip() or uuid.uuid4().hex[:12]
        sys_prompt = row.get("system_prompt_template", default_sys)
        user_prompt = row.get("user_prompt_template", default_user)
        normalized.append(
            {
                "id": pid,
                "name": name,
                "api_key": str(row.get("api_key", "")),
                "base_url": str(row.get("base_url", default_url)).strip() or default_url,
                "model": str(row.get("model", default_model)).strip(),
                "timeout": _safe_int(row.get("timeout", 60), 60, minimum=1, maximum=3600),
                "debug_logging": bool(row.get("debug_logging", False)),
                "system_prompt_template": str(sys_prompt if sys_prompt is not None else default_sys),
                "user_prompt_template": str(user_prompt if user_prompt is not None else default_user),
            }
        )
    return normalized


def normalize_openai_compatible_profiles(raw: Any) -> list[dict[str, Any]]:
    """Normalize saved OpenAI-compatible translation profiles from QSettings."""
    from screen_translate.config.settings import DEFAULTS

    reserved_cf = {n.casefold() for n in RESERVED_TRANSLATION_NAMES}
    seen_names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    default_sys = str(DEFAULTS.get("openai_compatible_system_prompt_template", ""))
    default_user = str(DEFAULTS.get("openai_compatible_user_prompt_template", "{{text}}"))
    default_url = str(DEFAULTS.get("openai_compatible_base_url", "http://127.0.0.1:1234/v1"))
    for row in _clean_rows(raw):
        name = str(row.get("name", "")).strip()
        if not name or name.casefold() in reserved_cf or name.casefold() in seen_names:
            continue
        seen_names.add(name.casefold())
        pid = str(row.get("id", "")).strip() or uuid.uuid4().hex[:12]
        sys_prompt = row.get("system_prompt_template", default_sys)
        user_prompt = row.get("user_prompt_template", default_user)
        normalized.append(
            {
                "id": pid,
                "name": name,
                "base_url": str(row.get("base_url", default_url)).strip() or default_url,
                "api_key": str(row.get("api_key", "")),
                "model": str(row.get("model", "")).strip(),
                "timeout": _safe_int(row.get("timeout", 60), 60, minimum=1, maximum=3600),
                "system_prompt_template": str(sys_prompt if sys_prompt is not None else default_sys),
                "user_prompt_template": str(user_prompt if user_prompt is not None else default_user),
            }
        )
    return normalized


def normalize_argos_profiles(raw: Any) -> list[dict[str, Any]]:
    """Normalize saved Argos Translate profiles from QSettings."""
    reserved_cf = {n.casefold() for n in RESERVED_TRANSLATION_NAMES}
    seen_names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for row in _clean_rows(raw):
        name = str(row.get("name", "")).strip()
        if not name or name.casefold() in reserved_cf or name.casefold() in seen_names:
            continue
        seen_names.add(name.casefold())
        pid = str(row.get("id", "")).strip() or uuid.uuid4().hex[:12]
        normalized.append(
            {
                "id": pid,
                "name": name,
                "package_dir": str(row.get("package_dir", "")).strip(),
                "runtime_directory": str(row.get("runtime_directory", "")).strip(),
            }
        )
    return normalized


def normalize_libre_profiles(raw: Any) -> list[dict[str, Any]]:
    """Normalize saved LibreTranslate profiles from QSettings."""
    from screen_translate.config.settings import DEFAULTS

    reserved_cf = {n.casefold() for n in RESERVED_TRANSLATION_NAMES}
    seen_names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    default_host = str(DEFAULTS.get("libre_host", "translate.argosopentech.com"))
    for row in _clean_rows(raw):
        name = str(row.get("name", "")).strip()
        if not name or name.casefold() in reserved_cf or name.casefold() in seen_names:
            continue
        seen_names.add(name.casefold())
        pid = str(row.get("id", "")).strip() or uuid.uuid4().hex[:12]
        normalized.append(
            {
                "id": pid,
                "name": name,
                "use_local": bool(row.get("use_local", False)),
                "local_port": str(row.get("local_port", DEFAULTS.get("libre_local_port", "5000"))).strip() or "5000",
                "local_dir": str(row.get("local_dir", "")).strip(),
                "local_package_dir": str(row.get("local_package_dir", "")).strip(),
                "host": str(row.get("host", default_host)).strip() or default_host,
                "port": str(row.get("port", "")).strip(),
                "use_https": bool(row.get("use_https", True)),
                "api_key": str(row.get("api_key", "")),
            }
        )
    return normalized


def normalize_deepl_profiles(raw: Any) -> list[dict[str, Any]]:
    """Normalize saved DeepL (official) account profiles from QSettings."""
    reserved_cf = {n.casefold() for n in RESERVED_TRANSLATION_NAMES}
    seen_names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for row in _clean_rows(raw):
        name = str(row.get("name", "")).strip()
        if not name or name.casefold() in reserved_cf or name.casefold() in seen_names:
            continue
        seen_names.add(name.casefold())
        pid = str(row.get("id", "")).strip() or uuid.uuid4().hex[:12]
        normalized.append(
            {
                "id": pid,
                "name": name,
                "api_key": str(row.get("api_key", "")).strip(),
                "enabled": bool(row.get("enabled", True)),
            }
        )
    return normalized


def vision_profiles_from_settings(settings: Any) -> list[dict[str, Any]]:
    """Return normalized Vision profiles from a SettingsManager-like object."""
    if settings is None:
        return []
    raw = settings.get("vision_profiles", []) if hasattr(settings, "get") else []
    return normalize_vision_profiles(raw)


def vision_profile_names(settings: Any) -> list[str]:
    """Return ordered list of saved Vision profile display names."""
    return [str(p["name"]) for p in vision_profiles_from_settings(settings)]


def find_vision_profile(settings: Any, name: str) -> dict[str, Any] | None:
    """Find a saved Vision profile matching *name*."""
    cleaned = str(name or "").strip()
    if not cleaned:
        return None
    for profile in vision_profiles_from_settings(settings):
        if str(profile["name"]).strip() == cleaned:
            return profile
    return None


def is_vision_engine_name(settings: Any, name: str) -> bool:
    """Return True if *name* is ``LLM vision`` or a configured Vision profile."""
    from screen_translate.core.ocr.catalog import VISION_ENGINE

    cleaned = str(name or "").strip()
    if cleaned == VISION_ENGINE:
        return True
    return find_vision_profile(settings, cleaned) is not None
