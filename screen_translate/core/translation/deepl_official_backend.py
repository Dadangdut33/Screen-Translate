"""Official DeepL translation backend (requires DEEPL_API_KEY)."""

from __future__ import annotations

import logging
import os
import random
import time
from typing import Any

from .base import TranslationBackend, TranslationError
from .proxy import temporary_proxy_env

logger = logging.getLogger(__name__)
_LANGUAGE_CACHE: dict[
    tuple[str, tuple[tuple[str, str], ...], str],
    tuple[list[str], list[str], dict[str, str]],
] = {}
_USAGE_CACHE: dict[tuple[str, tuple[tuple[str, str], ...], str], dict[str, Any]] = {}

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


def _format_compact_chars(value: int) -> str:
    """Format character counts concisely for status indicators."""
    if value >= 1_000_000:
        formatted = f"{value / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{formatted}M"
    if value >= 1_000:
        formatted = f"{value / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{formatted}k"
    return str(value)


def format_deepl_quota_short(usage: dict[str, Any]) -> tuple[str, str, str]:
    """Return ``(compact_text, detailed_text, severity)`` for a DeepL usage payload."""
    plan = str(usage.get("plan", "")).strip()
    plan_label = f"DeepL {plan}" if plan else "DeepL"
    char_count = usage.get("character_count")
    char_limit = usage.get("character_limit")
    percent_used = usage.get("percent_used")
    remaining = usage.get("remaining")
    limit_reached = bool(usage.get("limit_reached", False))

    if limit_reached or (isinstance(percent_used, (int, float)) and percent_used >= 95.0):
        severity = "error"
    elif isinstance(percent_used, (int, float)) and percent_used >= 80.0:
        severity = "warning"
    else:
        severity = "normal"

    if isinstance(char_count, int) and isinstance(char_limit, int) and char_limit > 0:
        pct = float(percent_used) if isinstance(percent_used, (int, float)) else round((char_count / char_limit) * 100.0, 1)
        rem = int(remaining) if isinstance(remaining, int) else max(0, char_limit - char_count)
        compact = f"{plan_label}: {_format_compact_chars(char_count)} / {_format_compact_chars(char_limit)} ({pct:.1f}%)"
        detailed = f"{plan_label} Quota: {char_count:,} / {char_limit:,} chars ({pct:.1f}% used · {rem:,} remaining)"
        if limit_reached:
            compact += " · Limit reached"
            detailed += " · Limit reached"
    elif isinstance(char_count, int):
        compact = f"{plan_label}: {char_count:,} chars"
        detailed = f"{plan_label} Quota: {char_count:,} chars used"
        if limit_reached:
            compact += " · Limit reached"
            detailed += " · Limit reached"
    else:
        compact = f"{plan_label}: Quota unavailable"
        detailed = f"{plan_label} Quota: Unavailable"

    return compact, detailed, severity


def _usage_exhausted(usage: dict[str, Any] | None, text_len: int = 0) -> bool:
    """Return True when cached DeepL usage indicates no usable quota remains."""
    if not isinstance(usage, dict):
        return False
    if bool(usage.get("limit_reached", False)):
        return True
    remaining = usage.get("remaining")
    if isinstance(remaining, int):
        if remaining <= 0:
            return True
        if text_len > 0 and remaining < text_len:
            return True
    return False


def _is_quota_error(exc: Exception) -> bool:
    """Return True when a TranslationError represents an exhausted DeepL quota."""
    return "quota" in str(exc).lower()


class DeepLOfficialBackend(TranslationBackend):
    """Official DeepL API backend via the ``deepl-python`` package."""

    @property
    def requires_api_key(self) -> bool:
        """Return True - DeepL official always needs an API key."""
        return True

    @property
    def has_api_key(self) -> bool:
        """Return True when this backend has a configured API key."""
        return bool(self._api_key)

    def __init__(
        self,
        api_key: str = "",
        proxies: dict[str, str] | None = None,
        no_proxy: str = "",
        *,
        name: str = "DeepL (official)",
        fallback_accounts: list[tuple[str, str]] | None = None,
        auto_switch_quota: bool = False,
    ) -> None:
        """Initialise the backend without performing blocking network requests."""
        try:
            import deepl  # noqa: F401
        except ImportError as exc:
            raise TranslationError("deepl package is not installed.") from exc

        self._name = str(name or "").strip() or "DeepL (official)"
        self._api_key = (api_key or os.environ.get("DEEPL_API_KEY", "")).strip()
        self._source_langs: list[str] = []
        self._target_langs: list[str] = []
        self._language_names: dict[str, str] = {}
        self._fetched_from_api = False
        self._last_usage: dict[str, Any] | None = None
        self._proxies = proxies or {}
        self._no_proxy = no_proxy
        self._auto_switch_quota = bool(auto_switch_quota)
        self._fallback_accounts: list[tuple[str, str]] = [
            (str(acc_name or "").strip() or "DeepL", str(acc_key).strip())
            for acc_name, acc_key in (fallback_accounts or [])
            if str(acc_key or "").strip() and str(acc_key).strip() != self._api_key
        ]

        cached_langs = _LANGUAGE_CACHE.get(self._cache_key())
        if cached_langs is not None:
            src_langs, tgt_langs, lang_names = cached_langs
            self._source_langs = list(src_langs)
            self._target_langs = list(tgt_langs)
            self._language_names = dict(lang_names)
            self._fetched_from_api = True
        cached_usage = _USAGE_CACHE.get(self._cache_key())
        if cached_usage is not None:
            self._last_usage = dict(cached_usage)

        deepl_logger = logging.getLogger("deepl")
        if deepl_logger.level == logging.NOTSET or deepl_logger.level < logging.WARNING:
            deepl_logger.setLevel(logging.WARNING)

    def _cache_key(self) -> tuple[str, tuple[tuple[str, str], ...], str]:
        return (self._api_key, tuple(sorted(self._proxies.items())), self._no_proxy)

    def has_cached_languages(self) -> bool:
        """Return True when languages are already cached or no API key is set."""
        return bool(self._fetched_from_api or not self._api_key)

    def invalidate_languages_cache(self) -> None:
        """Clear cached supported languages for the active API configuration."""
        _LANGUAGE_CACHE.pop(self._cache_key(), None)
        self._fetched_from_api = False
        self._source_langs = []
        self._target_langs = []
        self._language_names = {}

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
        if self._fetched_from_api:
            _LANGUAGE_CACHE[self._cache_key()] = (
                list(self._source_langs),
                list(self._target_langs),
                dict(self._language_names),
            )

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
        return self._name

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

    def _build_usage_payload(self, deepl_module: object, usage: object) -> dict[str, Any]:
        """Normalize DeepL usage object into a serializable dictionary."""
        free_check = getattr(deepl_module, "is_free_account_auth_key", None)
        is_free = (
            bool(free_check(self._api_key))
            if callable(free_check)
            else self._api_key.endswith(":fx")
        )
        char_usage = getattr(usage, "character", None)
        character_count = getattr(char_usage, "count", None)
        character_limit = getattr(char_usage, "limit", None)
        limit_reached = bool(getattr(usage, "any_limit_reached", False))

        if (
            isinstance(character_count, int)
            and isinstance(character_limit, int)
            and character_limit > 0
        ):
            percent_used: float | None = round((character_count / character_limit) * 100.0, 1)
            remaining: int | None = max(0, character_limit - character_count)
        else:
            percent_used = None
            remaining = None

        return {
            "plan": "Free" if is_free else "Pro",
            "character_count": character_count,
            "character_limit": character_limit,
            "limit_reached": limit_reached,
            "percent_used": percent_used,
            "remaining": remaining,
        }

    def _run_deepl_call(self, operation: Any) -> Any:
        """Execute *operation(deepl_module, client)* with proxy env and friendly DeepL errors."""
        if not self._api_key:
            raise TranslationError("DeepL API key is required.")

        import deepl

        auth_errors = _exception_tuple(deepl, "AuthorizationException")
        quota_errors = _exception_tuple(deepl, "QuotaExceededException")

        try:
            with temporary_proxy_env(self._proxies, self._no_proxy):
                client = self._create_client(deepl)
                return deepl, operation(deepl, client)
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

    def get_usage_info(self) -> dict[str, Any]:
        """Fetch current DeepL character quota usage and cache it on this backend."""
        deepl_mod, usage = self._run_deepl_call(lambda _deepl, client: client.get_usage())
        payload = self._build_usage_payload(deepl_mod, usage)
        self._last_usage = dict(payload)
        _USAGE_CACHE[self._cache_key()] = dict(payload)
        return payload

    def test_connection(self) -> dict[str, Any]:
        """Verify the configured API key, fetch usage, and refresh supported languages."""
        started = time.perf_counter()
        logger.info("Testing DeepL Official API connection (proxy=%s)", bool(self._proxies))
        deepl_mod, (usage, sources, targets) = self._run_deepl_call(
            lambda _deepl, client: (
                client.get_usage(),
                client.get_source_languages(),
                client.get_target_languages(),
            )
        )
        self._apply_api_languages(sources, targets)
        payload = self._build_usage_payload(deepl_mod, usage)
        self._last_usage = dict(payload)
        _USAGE_CACHE[self._cache_key()] = dict(payload)
        logger.info(
            "DeepL Official API check succeeded: sources=%d targets=%d elapsed=%.0fms",
            len(self._source_langs),
            len(self._target_langs),
            (time.perf_counter() - started) * 1000.0,
        )
        return {
            **payload,
            "source_count": len(self._source_langs),
            "target_count": len(self._target_langs),
        }

    def _mark_quota_exhausted(self) -> None:
        cached = dict(_USAGE_CACHE.get(self._cache_key()) or {})
        cached["limit_reached"] = True
        cached["remaining"] = 0
        limit = cached.get("character_limit")
        if isinstance(limit, int) and limit > 0:
            cached["character_count"] = max(int(cached.get("character_count") or 0), limit)
            cached["percent_used"] = 100.0
        _USAGE_CACHE[self._cache_key()] = cached
        self._last_usage = dict(cached)

    def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        """Translate using the official DeepL API (with optional auto-switch to accounts with quota)."""
        if not self._auto_switch_quota or not self._fallback_accounts:
            return self._translate_single(text, source_lang, target_lang)

        accounts: list[tuple[str, str]] = []
        if self._api_key:
            accounts.append((self._name, self._api_key))
        accounts.extend(self._fallback_accounts)
        if not accounts:
            raise TranslationError("DeepL API key is required but missing.")

        proxy_tuple = tuple(sorted(self._proxies.items()))
        available: list[tuple[str, str]] = []
        exhausted: list[tuple[str, str]] = []
        for acc_name, acc_key in accounts:
            usage = _USAGE_CACHE.get((acc_key, proxy_tuple, self._no_proxy))
            if _usage_exhausted(usage, len(text)):
                exhausted.append((acc_name, acc_key))
            else:
                available.append((acc_name, acc_key))

        candidates = available if available else exhausted
        last_error: TranslationError | None = None
        for idx, (acc_name, acc_key) in enumerate(candidates):
            backend = (
                self
                if acc_key == self._api_key
                else DeepLOfficialBackend(
                    api_key=acc_key,
                    proxies=self._proxies,
                    no_proxy=self._no_proxy,
                    name=acc_name,
                )
            )
            try:
                return backend._translate_single(text, source_lang, target_lang)
            except TranslationError as exc:
                last_error = exc
                if _is_quota_error(exc) and idx + 1 < len(candidates):
                    logger.info(
                        "DeepL account '%s' reached quota; auto-switching to '%s'",
                        acc_name,
                        candidates[idx + 1][0],
                    )
                    continue
                if _is_quota_error(exc) and available:
                    raise TranslationError(
                        "All configured DeepL accounts have exceeded their character quota."
                    ) from exc
                raise

        assert last_error is not None
        raise last_error

    def _translate_single(self, text: str, source_lang: str, target_lang: str) -> str:
        """Translate using this backend's single configured DeepL API key."""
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

                started = time.perf_counter()
                logger.debug(
                    "DeepL request: account=%s source=%s target=%s chars=%d proxy=%s",
                    self._name,
                    src_code or "auto",
                    tgt_code,
                    len(text),
                    bool(self._proxies),
                )
                result = client.translate_text(
                    text.strip(), source_lang=src_code, target_lang=tgt_code
                )
            output = str(getattr(result, "text", result))
            logger.debug(
                "DeepL response: account=%s target=%s output_chars=%d elapsed=%.0fms",
                self._name,
                tgt_code,
                len(output),
                (time.perf_counter() - started) * 1000.0,
            )
            return output
        except auth_errors as exc:
            raise TranslationError(
                "Invalid DeepL API key (authentication failed)."
            ) from exc
        except quota_errors as exc:
            self._mark_quota_exhausted()
            raise TranslationError(
                "DeepL character quota exceeded."
            ) from exc
        except TranslationError:
            raise
        except Exception as exc:
            raise TranslationError(str(exc)) from exc


class DeepLPooledBackend(TranslationBackend):
    """Smart multi-account DeepL backend supporting ordered chaining and random rotation."""

    @property
    def requires_api_key(self) -> bool:
        """Return True - pooled DeepL accounts require API keys."""
        return True

    @property
    def has_api_key(self) -> bool:
        """Return True when at least one non-empty account key is in the pool."""
        return bool(self._accounts)

    def __init__(
        self,
        accounts: list[tuple[str, str]],
        *,
        mode: str = "chain",
        auto_switch_quota: bool = True,
        name: str = "",
        proxies: dict[str, str] | None = None,
        no_proxy: str = "",
    ) -> None:
        try:
            import deepl  # noqa: F401
        except ImportError as exc:
            raise TranslationError("deepl package is not installed.") from exc

        self._mode = "random" if str(mode or "").strip().lower() == "random" else "chain"
        self._auto_switch_quota = bool(auto_switch_quota)
        default_name = (
            "DeepL (official · Random)" if self._mode == "random" else "DeepL (official · Chain)"
        )
        self._name = str(name or "").strip() or default_name
        self._proxies = proxies or {}
        self._no_proxy = no_proxy
        self._accounts: list[tuple[str, str]] = [
            (str(acc_name or "").strip() or f"Account {i + 1}", str(acc_key).strip())
            for i, (acc_name, acc_key) in enumerate(accounts)
            if str(acc_key or "").strip()
        ]
        self._last_usage: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        """Return pooled backend name."""
        return self._name

    def _sub_backend(self, acc_name: str, acc_key: str) -> DeepLOfficialBackend:
        return DeepLOfficialBackend(
            api_key=acc_key,
            proxies=self._proxies,
            no_proxy=self._no_proxy,
            name=acc_name,
        )

    def _primary_backend(self) -> DeepLOfficialBackend:
        if not self._accounts:
            return DeepLOfficialBackend(
                api_key="", proxies=self._proxies, no_proxy=self._no_proxy, name=self._name
            )
        candidates = self._select_candidates(0)
        acc_name, acc_key = candidates[0]
        return self._sub_backend(acc_name, acc_key)

    def _select_candidates(self, text_len: int = 0) -> list[tuple[str, str]]:
        proxy_tuple = tuple(sorted(self._proxies.items()))
        available: list[tuple[str, str]] = []
        exhausted: list[tuple[str, str]] = []
        for acc_name, acc_key in self._accounts:
            usage = _USAGE_CACHE.get((acc_key, proxy_tuple, self._no_proxy))
            if _usage_exhausted(usage, text_len):
                exhausted.append((acc_name, acc_key))
            else:
                available.append((acc_name, acc_key))

        if available:
            if self._mode == "random" and len(available) > 1:
                random.shuffle(available)
            return available if self._auto_switch_quota else [available[0]]

        if exhausted:
            if self._mode == "random" and len(exhausted) > 1:
                random.shuffle(exhausted)
            return exhausted if self._auto_switch_quota else [exhausted[0]]
        return []

    def has_cached_languages(self) -> bool:
        """Return True when languages are cached on the active sub-account."""
        return self._primary_backend().has_cached_languages()

    def invalidate_languages_cache(self) -> None:
        """Invalidate language caches across all accounts in the pool."""
        for acc_name, acc_key in self._accounts:
            self._sub_backend(acc_name, acc_key).invalidate_languages_cache()

    def language_display_name(self, code: str) -> str:
        """Return human-friendly language name when known."""
        return self._primary_backend().language_display_name(code)

    def available_languages(self) -> list[str]:
        """Return supported source language codes."""
        return self._primary_backend().available_languages()

    def available_target_languages(self, source_lang: str) -> list[str]:
        """Return supported target language codes."""
        return self._primary_backend().available_target_languages(source_lang)

    def get_usage_info(self) -> dict[str, Any]:
        """Fetch usage across pooled accounts and return aggregated quota stats."""
        if not self._accounts:
            raise TranslationError("No enabled DeepL accounts configured.")

        total_used = 0
        total_limit = 0
        has_limit = False
        active_count = 0
        last_error: TranslationError | None = None

        for acc_name, acc_key in self._accounts:
            try:
                usage = self._sub_backend(acc_name, acc_key).get_usage_info()
            except TranslationError as exc:
                last_error = exc
                continue
            used = usage.get("character_count")
            limit = usage.get("character_limit")
            if isinstance(used, int):
                total_used += used
            if isinstance(limit, int) and limit > 0:
                total_limit += limit
                has_limit = True
            if not _usage_exhausted(usage):
                active_count += 1

        if active_count == 0 and last_error is not None and not has_limit and total_used == 0:
            raise last_error

        mode_label = "Random" if self._mode == "random" else "Chain"
        if has_limit and total_limit > 0:
            remaining = max(0, total_limit - total_used)
            percent_used: float | None = round((total_used / total_limit) * 100.0, 1)
        else:
            remaining = None
            percent_used = None
        payload: dict[str, Any] = {
            "plan": f"{mode_label} ({active_count}/{len(self._accounts)} active)",
            "character_count": total_used,
            "character_limit": total_limit if has_limit else None,
            "limit_reached": active_count == 0,
            "percent_used": percent_used,
            "remaining": remaining,
        }
        self._last_usage = dict(payload)
        return payload

    def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        """Translate using smart-filtered account selection and quota failover."""
        if not self._accounts:
            raise TranslationError("No enabled DeepL API keys are configured.")

        candidates = self._select_candidates(len(text))
        last_error: TranslationError | None = None
        for idx, (acc_name, acc_key) in enumerate(candidates):
            sub = self._sub_backend(acc_name, acc_key)
            try:
                return sub._translate_single(text, source_lang, target_lang)
            except TranslationError as exc:
                last_error = exc
                if _is_quota_error(exc) and idx + 1 < len(candidates):
                    logger.info(
                        "DeepL pool (%s): '%s' reached quota; switching to '%s'",
                        self._mode,
                        acc_name,
                        candidates[idx + 1][0],
                    )
                    continue
                if _is_quota_error(exc):
                    raise TranslationError(
                        "All configured DeepL accounts have exceeded their character quota."
                    ) from exc
                raise

        assert last_error is not None
        raise last_error


def load_deepl_official_backend(
    api_key: str = "",
    proxies: dict[str, str] | None = None,
    no_proxy: str = "",
    *,
    name: str = "DeepL (official)",
    fallback_accounts: list[tuple[str, str]] | None = None,
    auto_switch_quota: bool = False,
) -> DeepLOfficialBackend | None:
    """Return a DeepL official backend if the package is installed."""
    try:
        return DeepLOfficialBackend(
            api_key=api_key,
            proxies=proxies,
            no_proxy=no_proxy,
            name=name,
            fallback_accounts=fallback_accounts,
            auto_switch_quota=auto_switch_quota,
        )
    except TranslationError as exc:
        logger.debug("DeepL official backend not loaded: %s", exc)
        return None
