"""Official DeepL translation backend (requires DEEPL_API_KEY)."""

from __future__ import annotations

import logging
import os
from typing import Any

from .base import TranslationBackend, TranslationError
from .proxy import temporary_proxy_env

logger = logging.getLogger(__name__)

_FALLBACK_SOURCE_LANGUAGES: tuple[str, ...] = (
    "AR",
    "BG",
    "CS",
    "DA",
    "DE",
    "EL",
    "EN",
    "ES",
    "ET",
    "FI",
    "FR",
    "HU",
    "ID",
    "IT",
    "JA",
    "KO",
    "LT",
    "LV",
    "NB",
    "NL",
    "PL",
    "PT",
    "RO",
    "RU",
    "SK",
    "SL",
    "SV",
    "TR",
    "UK",
    "ZH",
)

_FALLBACK_TARGET_LANGUAGES: tuple[str, ...] = (
    "AR",
    "BG",
    "CS",
    "DA",
    "DE",
    "EL",
    "EN-GB",
    "EN-US",
    "ES",
    "ET",
    "FI",
    "FR",
    "HU",
    "ID",
    "IT",
    "JA",
    "KO",
    "LT",
    "LV",
    "NB",
    "NL",
    "PL",
    "PT-BR",
    "PT-PT",
    "RO",
    "RU",
    "SK",
    "SL",
    "SV",
    "TR",
    "UK",
    "ZH-HANS",
    "ZH-HANT",
)


def _exception_tuple(deepl_module: object, *names: str) -> tuple[type[BaseException], ...]:
    """Return available exception subclasses on *deepl_module* for safe catching."""
    classes: list[type[BaseException]] = []
    for name in names:
        candidate = getattr(deepl_module, name, None)
        if isinstance(candidate, type) and issubclass(candidate, BaseException):
            classes.append(candidate)
    return tuple(classes)


class DeepLOfficialBackend(TranslationBackend):
    """Official DeepL API backend via the ``deepl-python`` package."""

    @property
    def requires_api_key(self) -> bool:
        """Return True - DeepL official always needs an API key."""
        return True

    def __init__(
        self,
        api_key: str = "",
        proxies: dict[str, str] | None = None,
        no_proxy: str = "",
    ) -> None:
        """Initialise the backend without performing blocking network requests."""
        try:
            import deepl  # noqa: F401
        except ImportError as exc:
            raise TranslationError("deepl package is not installed.") from exc

        self._api_key = (api_key or os.environ.get("DEEPL_API_KEY", "")).strip()
        self._source_langs: list[str] = []
        self._target_langs: list[str] = []
        self._language_names: dict[str, str] = {}
        self._fetched_from_api = False
        self._proxies = proxies or {}
        self._no_proxy = no_proxy

    def _create_client(self, deepl_module: object) -> Any:
        """Create a DeepL client supporting both deepl>=2.0 (DeepLClient) and 1.x (Translator)."""
        client_cls = getattr(deepl_module, "DeepLClient", None) or getattr(
            deepl_module, "Translator", None
        )
        if client_cls is None:
            raise TranslationError("Installed deepl package does not provide DeepLClient or Translator.")
        return client_cls(self._api_key)

    def _apply_api_languages(self, sources: object, targets: object) -> None:
        """Normalize and cache source and target language codes returned by DeepL."""
        source_codes: set[str] = set()
        target_codes: set[str] = set()
        names: dict[str, str] = {}

        for bucket, items in ((source_codes, sources), (target_codes, targets)):
            if not isinstance(items, (list, tuple, set)):
                continue
            for lang in items:
                raw_code = getattr(lang, "code", None)
                if not isinstance(raw_code, str) or not raw_code.strip():
                    continue
                code = raw_code.strip()
                bucket.add(code)
                raw_name = getattr(lang, "name", None)
                if isinstance(raw_name, str) and raw_name.strip():
                    names[code.upper()] = raw_name.strip()

        self._source_langs = sorted(source_codes) or list(_FALLBACK_SOURCE_LANGUAGES)
        self._target_langs = sorted(target_codes) or list(_FALLBACK_TARGET_LANGUAGES)
        self._language_names = names
        self._fetched_from_api = bool(source_codes and target_codes)

    def _fetch_langs(self) -> None:
        if self._fetched_from_api:
            return
        if not self._api_key:
            self._source_langs = list(_FALLBACK_SOURCE_LANGUAGES)
            self._target_langs = list(_FALLBACK_TARGET_LANGUAGES)
            return

        try:
            import deepl

            with temporary_proxy_env(self._proxies, self._no_proxy):
                client = self._create_client(deepl)
                sources = client.get_source_languages()
                targets = client.get_target_languages()
            self._apply_api_languages(sources, targets)
        except Exception as exc:
            logger.warning("DeepL language fetch failed; using fallback list: %s", type(exc).__name__)
            logger.debug("DeepL language fetch details: %s", exc)
            self._source_langs = list(_FALLBACK_SOURCE_LANGUAGES)
            self._target_langs = list(_FALLBACK_TARGET_LANGUAGES)

    @property
    def name(self) -> str:
        """Return backend name."""
        return "DeepL (official)"

    def language_display_name(self, code: str) -> str:
        """Return a human-friendly language name when known from DeepL metadata."""
        cleaned = code.strip()
        if cleaned.lower() == "auto":
            return "Auto Detect"
        return self._language_names.get(cleaned.upper(), "")

    def available_languages(self) -> list[str]:
        """Return source language codes supported by DeepL."""
        self._fetch_langs()
        return ["auto", *self._source_langs]

    def available_target_languages(self, source_lang: str) -> list[str]:
        """Return target language codes supported by DeepL."""
        del source_lang
        self._fetch_langs()
        return list(self._target_langs)

    def test_connection(self) -> dict[str, Any]:
        """Verify the configured API key, fetch usage, and refresh supported languages."""
        if not self._api_key:
            raise TranslationError("DeepL API key is required.")

        import deepl

        auth_errors = _exception_tuple(deepl, "AuthorizationException")
        quota_errors = _exception_tuple(deepl, "QuotaExceededException")

        try:
            with temporary_proxy_env(self._proxies, self._no_proxy):
                client = self._create_client(deepl)
                usage = client.get_usage()
                sources = client.get_source_languages()
                targets = client.get_target_languages()
        except auth_errors as exc:
            raise TranslationError(
                "Invalid DeepL API key (authentication failed). "
                "Verify your key matches your DeepL API plan."
            ) from exc
        except quota_errors as exc:
            raise TranslationError(
                "DeepL API key is valid, but your character quota has been exceeded."
            ) from exc
        except TranslationError:
            raise
        except Exception as exc:
            raise TranslationError(str(exc) or type(exc).__name__) from exc

        self._apply_api_languages(sources, targets)

        free_check = getattr(deepl, "is_free_account_auth_key", None)
        is_free = (
            bool(free_check(self._api_key))
            if callable(free_check)
            else self._api_key.endswith(":fx")
        )
        char_usage = getattr(usage, "character", None)
        character_count = getattr(char_usage, "count", None)
        character_limit = getattr(char_usage, "limit", None)
        limit_reached = bool(getattr(usage, "any_limit_reached", False))

        return {
            "plan": "Free" if is_free else "Pro",
            "source_count": len(self._source_langs),
            "target_count": len(self._target_langs),
            "character_count": character_count,
            "character_limit": character_limit,
            "limit_reached": limit_reached,
        }

    def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        """Translate using the official DeepL API."""
        import deepl

        if not self._api_key:
            raise TranslationError("DeepL API key is required but missing.")

        auth_errors = _exception_tuple(deepl, "AuthorizationException")
        quota_errors = _exception_tuple(deepl, "QuotaExceededException")

        try:
            with temporary_proxy_env(self._proxies, self._no_proxy):
                client = self._create_client(deepl)
                src_raw = source_lang.strip().upper()
                if not src_raw or src_raw == "AUTO":
                    src_code: str | None = None
                else:
                    lang_helper = getattr(deepl, "Language", None)
                    remover = getattr(lang_helper, "remove_regional_variant", None)
                    src_code = (
                        str(remover(src_raw))
                        if callable(remover)
                        else src_raw.split("-", 1)[0]
                    )

                tgt_code = target_lang.strip().upper()
                if tgt_code == "EN":
                    tgt_code = "EN-US"
                elif tgt_code == "PT":
                    tgt_code = "PT-BR"
                elif tgt_code == "ZH":
                    tgt_code = "ZH-HANS"

                result = client.translate_text(
                    text.strip(), source_lang=src_code, target_lang=tgt_code
                )
            return str(getattr(result, "text", result))
        except auth_errors as exc:
            raise TranslationError(
                "Invalid DeepL API key (authentication failed)."
            ) from exc
        except quota_errors as exc:
            raise TranslationError(
                "DeepL character quota exceeded."
            ) from exc
        except TranslationError:
            raise
        except Exception as exc:
            raise TranslationError(str(exc)) from exc


def load_deepl_official_backend(
    api_key: str = "",
    proxies: dict[str, str] | None = None,
    no_proxy: str = "",
) -> DeepLOfficialBackend | None:
    """Return a DeepL official backend if the package is installed."""
    try:
        return DeepLOfficialBackend(
            api_key=api_key,
            proxies=proxies,
            no_proxy=no_proxy,
        )
    except TranslationError as exc:
        logger.debug("DeepL official backend not loaded: %s", exc)
        return None
