"""Helpers for proxy collection management and per-method proxy resolution."""

from __future__ import annotations

import os
import random
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

PROXY_TARGET_TRANSLATION_DEFAULT = "translation_default"
PROXY_TARGET_TRANSLATION_TRANSLATORS = "translation_translators"
PROXY_TARGET_TRANSLATION_DEEPL = "translation_deepl"
PROXY_TARGET_TRANSLATION_LIBRE = "translation_libre"
PROXY_TARGET_TRANSLATION_OPENROUTER = "translation_openrouter"
PROXY_TARGET_TRANSLATION_OPENAI_COMPATIBLE = "translation_openai_compatible"

PROXY_TARGET_OCR_DEFAULT = "ocr_default"
PROXY_TARGET_OCR_VISION = "ocr_vision"
PROXY_TARGET_OCR_UNLIMITED = "ocr_unlimited"

PROXY_ASSIGN_INHERIT = "inherit"
PROXY_ASSIGN_NONE = "none"

TRANSLATION_PROXY_TARGETS: tuple[str, ...] = (
    PROXY_TARGET_TRANSLATION_DEFAULT,
    PROXY_TARGET_TRANSLATION_TRANSLATORS,
    PROXY_TARGET_TRANSLATION_DEEPL,
    PROXY_TARGET_TRANSLATION_LIBRE,
    PROXY_TARGET_TRANSLATION_OPENROUTER,
    PROXY_TARGET_TRANSLATION_OPENAI_COMPATIBLE,
)

OCR_PROXY_TARGETS: tuple[str, ...] = (
    PROXY_TARGET_OCR_DEFAULT,
    PROXY_TARGET_OCR_VISION,
    PROXY_TARGET_OCR_UNLIMITED,
)

DEFAULT_PROXY_ASSIGNMENTS: dict[str, str] = {
    PROXY_TARGET_TRANSLATION_DEFAULT: "default",
    PROXY_TARGET_TRANSLATION_TRANSLATORS: PROXY_ASSIGN_INHERIT,
    PROXY_TARGET_TRANSLATION_DEEPL: PROXY_ASSIGN_INHERIT,
    PROXY_TARGET_TRANSLATION_LIBRE: PROXY_ASSIGN_INHERIT,
    PROXY_TARGET_TRANSLATION_OPENROUTER: PROXY_ASSIGN_INHERIT,
    PROXY_TARGET_TRANSLATION_OPENAI_COMPATIBLE: PROXY_ASSIGN_INHERIT,
    PROXY_TARGET_OCR_DEFAULT: "default",
    PROXY_TARGET_OCR_VISION: PROXY_ASSIGN_INHERIT,
    PROXY_TARGET_OCR_UNLIMITED: PROXY_ASSIGN_INHERIT,
}


class SettingsLike(Protocol):
    """Minimal settings interface needed for proxy helpers."""

    def get(self, key: str, default: object = None) -> object: ...


def parse_proxy_list(raw: object) -> list[str]:
    """Normalize proxy settings into a clean ordered list of entries."""
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    text = str(raw).replace(",", "\n")
    return [line.strip() for line in text.splitlines() if line.strip()]


def _normalize_multiline_field(raw: object) -> str:
    if isinstance(raw, list):
        return "\n".join(str(item).strip() for item in raw if str(item).strip())
    return str(raw or "")


def get_proxy_collections(settings: SettingsLike) -> list[dict[str, str]]:
    """Return normalized proxy collections, migrating legacy keys when empty."""
    raw = settings.get("proxy_collections", [])
    collections: list[dict[str, str]] = []
    seen_ids: set[str] = set()

    if isinstance(raw, list):
        for idx, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("id", "") or "").strip()
            col_id = raw_id or f"collection_{idx + 1}"
            base_id = col_id
            suffix = 2
            while col_id in seen_ids:
                col_id = f"{base_id}_{suffix}"
                suffix += 1
            seen_ids.add(col_id)

            name = str(item.get("name", "") or "").strip() or "Collection"
            collections.append(
                {
                    "id": col_id,
                    "name": name,
                    "http": _normalize_multiline_field(item.get("http", "")),
                    "https": _normalize_multiline_field(item.get("https", "")),
                    "no_proxy": _normalize_multiline_field(item.get("no_proxy", "")),
                }
            )

    if collections:
        return collections

    return [
        {
            "id": "default",
            "name": "Default",
            "http": _normalize_multiline_field(settings.get("translation_proxy_http", "")),
            "https": _normalize_multiline_field(settings.get("translation_proxy_https", "")),
            "no_proxy": _normalize_multiline_field(settings.get("translation_proxy_no_proxy", "")),
        }
    ]


def get_proxy_assignments(settings: SettingsLike) -> dict[str, str]:
    """Return merged per-method proxy assignments."""
    merged = dict(DEFAULT_PROXY_ASSIGNMENTS)
    raw = settings.get("proxy_assignments", {})
    if isinstance(raw, dict):
        for key, value in raw.items():
            target = str(key or "").strip()
            assigned = str(value or "").strip()
            if target and assigned:
                merged[target] = assigned
    return merged


def resolve_collection_id_for_target(settings: SettingsLike, target: str) -> str:
    """Resolve the effective collection ID (or ``""`` when disabled/none) for *target*."""
    if not bool(settings.get("translation_proxy_enabled", False)):
        return ""

    assignments = get_proxy_assignments(settings)
    assigned = assignments.get(target, PROXY_ASSIGN_INHERIT)
    if assigned == PROXY_ASSIGN_INHERIT:
        if target.startswith("ocr_"):
            assigned = assignments.get(PROXY_TARGET_OCR_DEFAULT, "default")
        else:
            assigned = assignments.get(PROXY_TARGET_TRANSLATION_DEFAULT, "default")

    if not assigned or assigned in {PROXY_ASSIGN_NONE, PROXY_ASSIGN_INHERIT}:
        return ""
    return assigned


def resolve_proxy_spec_for_target(
    settings: SettingsLike, target: str
) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    """Return deterministic ``(http_candidates, https_candidates, no_proxy_csv)`` for *target*."""
    collection_id = resolve_collection_id_for_target(settings, target)
    if not collection_id:
        return ((), (), "")

    collection = next(
        (col for col in get_proxy_collections(settings) if col["id"] == collection_id),
        None,
    )
    if collection is None:
        return ((), (), "")

    http_candidates = tuple(parse_proxy_list(collection.get("http", "")))
    https_candidates = tuple(parse_proxy_list(collection.get("https", "")))
    no_proxy = ",".join(parse_proxy_list(collection.get("no_proxy", "")))
    return (http_candidates, https_candidates, no_proxy)


def resolve_proxy_for_target(
    settings: SettingsLike,
    target: str,
    *,
    deterministic: bool = False,
) -> tuple[dict[str, str], str]:
    """Resolve ``(requests_proxies_dict, no_proxy_csv)`` for *target*."""
    http_candidates, https_candidates, no_proxy = resolve_proxy_spec_for_target(
        settings, target
    )
    proxies: dict[str, str] = {}
    if http_candidates:
        proxies["http"] = (
            http_candidates[0] if deterministic else random.choice(http_candidates)
        )
    if https_candidates:
        proxies["https"] = (
            https_candidates[0] if deterministic else random.choice(https_candidates)
        )
    return proxies, no_proxy


def target_uses_collection(
    settings: SettingsLike, target: str, collection_id: str
) -> bool:
    """Return True when *target* resolves to *collection_id* (even if proxy is toggled off)."""
    assignments = get_proxy_assignments(settings)
    assigned = assignments.get(target, PROXY_ASSIGN_INHERIT)
    if assigned == PROXY_ASSIGN_INHERIT:
        if target.startswith("ocr_"):
            assigned = assignments.get(PROXY_TARGET_OCR_DEFAULT, "default")
        else:
            assigned = assignments.get(PROXY_TARGET_TRANSLATION_DEFAULT, "default")
    return assigned == collection_id


def build_translation_proxies(settings: SettingsLike) -> dict[str, str]:
    """Build a requests-style proxy mapping from default translation proxy settings."""
    proxies, _ = resolve_proxy_for_target(settings, PROXY_TARGET_TRANSLATION_DEFAULT)
    return proxies


def translation_no_proxy(settings: SettingsLike) -> str:
    """Return the configured NO_PROXY value for default translation backends."""
    _, no_proxy = resolve_proxy_for_target(settings, PROXY_TARGET_TRANSLATION_DEFAULT)
    return no_proxy


@contextmanager
def temporary_proxy_env(
    proxies: dict[str, str] | None = None,
    no_proxy: str = "",
) -> Iterator[None]:
    """Temporarily apply proxy environment variables for network libraries."""
    proxies = proxies or {}
    previous = {
        "HTTP_PROXY": os.environ.get("HTTP_PROXY"),
        "HTTPS_PROXY": os.environ.get("HTTPS_PROXY"),
        "NO_PROXY": os.environ.get("NO_PROXY"),
    }

    try:
        if proxies.get("http"):
            os.environ["HTTP_PROXY"] = proxies["http"]
        else:
            os.environ.pop("HTTP_PROXY", None)

        if proxies.get("https"):
            os.environ["HTTPS_PROXY"] = proxies["https"]
        else:
            os.environ.pop("HTTPS_PROXY", None)

        if no_proxy:
            os.environ["NO_PROXY"] = no_proxy
        else:
            os.environ.pop("NO_PROXY", None)

        yield
    finally:
        for key, value in previous.items():
            if value:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)
