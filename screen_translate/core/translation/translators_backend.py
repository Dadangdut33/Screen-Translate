"""Translation backend using the translators library."""

from __future__ import annotations

import logging
import os
import time
from types import ModuleType
from typing import Any

from screen_translate.core.translation.base import TranslationBackend, TranslationError

logger = logging.getLogger(__name__)

TRANSLATORS_HTTP_CLIENTS: tuple[str, ...] = (
    "requests",
    "niquests",
    "httpx",
    "cloudscraper",
)

TRANSLATORS_PROVIDER_SCHEMAS: dict[str, list[dict[str, Any]]] = {
    "google": [
        {
            "key": "if_use_cn_host",
            "type": "bool",
            "label": "Use CN host (translate.google.cn)",
            "default": False,
        },
        {
            "key": "reset_host_url",
            "type": "str",
            "label": "Custom host URL:",
            "placeholder": "e.g. https://translate.google.co.jp",
            "default": "",
        },
        {
            "key": "if_check_reset_host_url",
            "type": "bool",
            "label": "Validate custom host URL",
            "default": True,
        },
    ],
    "bing": [
        {
            "key": "if_use_cn_host",
            "type": "bool",
            "label": "Use CN host (cn.bing.com)",
            "default": False,
        },
    ],
    "yandex": [
        {
            "key": "reset_host_url",
            "type": "str",
            "label": "Custom host URL:",
            "placeholder": "e.g. https://translate.yandex.com",
            "default": "",
        },
        {
            "key": "if_check_reset_host_url",
            "type": "bool",
            "label": "Validate custom host URL",
            "default": True,
        },
    ],
    "lingvanex": [
        {
            "key": "lingvanex_mode",
            "type": "choice",
            "label": "API mode:",
            "choices": ("B2C", "B2B"),
            "default": "B2C",
        },
    ],
    "myMemory": [
        {
            "key": "myMemory_mode",
            "type": "choice",
            "label": "Endpoint mode:",
            "choices": ("web", "api"),
            "default": "web",
        },
    ],
    "alibaba": [
        {
            "key": "professional_field",
            "type": "choice",
            "label": "Domain (professional_field):",
            "choices": ("", "general", "message", "offer"),
            "default": "",
        },
    ],
    "baidu": [
        {
            "key": "professional_field",
            "type": "choice",
            "label": "Domain (professional_field):",
            "choices": ("", "common", "medicine", "electronics", "mechanics", "novel"),
            "default": "",
        },
    ],
    "youdao": [
        {
            "key": "professional_field",
            "type": "choice",
            "label": "Domain (professional_field):",
            "choices": ("", "medicine", "law", "machinery"),
            "default": "",
        },
    ],
    "caiyun": [
        {
            "key": "professional_field",
            "type": "choice",
            "label": "Domain (professional_field):",
            "choices": ("", "general", "clean"),
            "default": "",
        },
    ],
    "elia": [
        {
            "key": "professional_field",
            "type": "choice",
            "label": "Domain (professional_field):",
            "choices": ("", "general", "admin"),
            "default": "",
        },
    ],
    "cloudTranslation": [
        {
            "key": "professional_field",
            "type": "str",
            "label": "Domain (professional_field):",
            "placeholder": "Optional domain name (e.g. general)",
            "default": "",
        },
    ],
    "sysTran": [
        {
            "key": "professional_field",
            "type": "str",
            "label": "Domain (professional_field):",
            "placeholder": "Optional domain name (e.g. Generic)",
            "default": "",
        },
    ],
    "volcEngine": [
        {
            "key": "professional_field",
            "type": "str",
            "label": "Domain (professional_field):",
            "placeholder": "Optional domain name (e.g. general)",
            "default": "",
        },
    ],
}


def build_translators_call_kwargs(
    provider: str,
    global_options: dict[str, Any] | None = None,
    provider_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build filtered keyword arguments for ``translators.translate_text`` for *provider*."""
    g = global_options if isinstance(global_options, dict) else {}
    raw_per = provider_options.get(provider) if isinstance(provider_options, dict) else None
    p = raw_per if isinstance(raw_per, dict) else {}

    kwargs: dict[str, Any] = {}

    http_client = str(p.get("http_client") or g.get("http_client") or "").strip()
    if http_client in TRANSLATORS_HTTP_CLIENTS:
        kwargs["http_client"] = http_client

    raw_timeout = p.get("timeout") if p.get("timeout") not in (None, "", 0, 0.0) else g.get("timeout", 0.0)
    try:
        timeout_val = float(raw_timeout or 0.0)
    except (TypeError, ValueError):
        timeout_val = 0.0
    if timeout_val > 0:
        kwargs["timeout"] = timeout_val

    try:
        sleep_val = float(g.get("sleep_seconds", 0.0) or 0.0)
    except (TypeError, ValueError):
        sleep_val = 0.0
    if sleep_val > 0:
        kwargs["sleep_seconds"] = sleep_val

    if bool(g.get("if_use_preacceleration", False)):
        kwargs["if_use_preacceleration"] = True

    if bool(g.get("if_ignore_limit_of_length", False)):
        kwargs["if_ignore_limit_of_length"] = True

    try:
        limit_val = int(g.get("limit_of_length", 20000) or 20000)
    except (TypeError, ValueError):
        limit_val = 20000
    if limit_val > 0 and limit_val != 20000:
        kwargs["limit_of_length"] = limit_val

    try:
        freq_val = int(g.get("update_session_after_freq", 1000) or 1000)
    except (TypeError, ValueError):
        freq_val = 1000
    if freq_val > 0 and freq_val != 1000:
        kwargs["update_session_after_freq"] = freq_val

    try:
        secs_val = float(g.get("update_session_after_seconds", 1500) or 1500)
    except (TypeError, ValueError):
        secs_val = 1500
    if secs_val > 0 and secs_val != 1500:
        kwargs["update_session_after_seconds"] = secs_val

    schema = TRANSLATORS_PROVIDER_SCHEMAS.get(provider, [])
    for field in schema:
        key = str(field["key"])
        ftype = str(field["type"])
        default = field.get("default")
        if key not in p:
            continue
        val = p[key]
        if ftype == "bool":
            bval = bool(val)
            if bval != bool(default):
                kwargs[key] = bval
        elif ftype in {"str", "choice"}:
            sval = str(val or "").strip()
            if sval and sval != str(default or ""):
                kwargs[key] = sval

    return kwargs


def configure_translators_region(region: str) -> None:
    """Apply the user-selected translators region mode to the environment."""
    normalized = region.strip().upper()
    if normalized == "AUTO":
        os.environ.pop("translators_default_region", None)
        return
    if normalized in {"EN", "CN"}:
        os.environ["translators_default_region"] = normalized


def _import_translators() -> ModuleType:
    """Import translators using the region mode already applied to the environment."""
    import translators as ts

    return ts


class TranslatorsBackend(TranslationBackend):
    """A generic backend wrapping a specific provider from the translators library."""

    def __init__(
        self,
        provider: str,
        proxies: dict[str, str] | None = None,
        options: dict[str, Any] | None = None,
    ) -> None:
        """Create a new backend for the given provider.

        Args:
            provider: The name of the provider (e.g. 'google', 'bing', 'deepl').
            proxies: Optional proxy dict passed to requests/translators.
            options: Optional keyword arguments forwarded to ``ts.translate_text``.
        """
        self._provider = provider
        self._name = f"translators-{provider}"
        self._langs: list[str] = []
        self._langs_loaded = False
        self._proxies = proxies or {}
        self._options = dict(options) if isinstance(options, dict) else {}

    @property
    def name(self) -> str:
        return self._name

    def has_cached_languages(self) -> bool:
        """Return True when language identifiers have already been loaded."""
        return self._langs_loaded

    def available_languages(self) -> list[str]:
        if not self._langs_loaded:
            self._load_languages()
        return self._langs

    def _load_languages(self) -> None:
        """Load the provider's language identifiers lazily."""
        self._langs_loaded = True
        try:
            ts = _import_translators()
            langs = ts.get_languages(translator=self._provider)
            loaded: list[str] = []
            if isinstance(langs, dict):
                loaded = [str(key) for key in langs.keys()]
            elif isinstance(langs, list):
                loaded = [str(item) for item in langs]
            self._langs = sorted(dict.fromkeys(loaded))
        except Exception as exc:
            logger.warning("Failed to load languages for %s: %s", self._provider, exc)
            self._langs = []

    def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        started = time.perf_counter()
        logger.debug(
            "Translators request: provider=%s languages=%s->%s chars=%d proxy=%s options=%s",
            self._provider,
            source_lang,
            target_lang,
            len(text),
            bool(self._proxies),
            sorted(self._options.keys()),
        )
        try:
            ts = _import_translators()
            # The library might expect "auto" to be "auto"
            result = ts.translate_text(
                query_text=text,
                translator=self._provider,
                from_language=source_lang,
                to_language=target_lang,
                proxies=self._proxies or None,
                **self._options,
            )
            logger.debug(
                "Translators response: provider=%s output_chars=%d elapsed=%.0fms",
                self._provider,
                len(str(result)),
                (time.perf_counter() - started) * 1000.0,
            )
            return str(result)
        except Exception as e:
            raise TranslationError(f"{self.name} error: {e}") from e


def get_all_translators_backends(
    proxies: dict[str, str] | None = None,
    global_options: dict[str, Any] | None = None,
    provider_options: dict[str, Any] | None = None,
) -> list[TranslationBackend]:
    """Return an instantiated backend for every provider in translators_pool."""
    backends: list[TranslationBackend] = []
    try:
        ts = _import_translators()
        for provider in ts.translators_pool:
            try:
                opts = build_translators_call_kwargs(
                    str(provider),
                    global_options=global_options,
                    provider_options=provider_options,
                )
                backends.append(TranslatorsBackend(provider, proxies=proxies, options=opts))
            except Exception as e:
                logger.debug("Failed to init translator %s: %s", provider, e)
    except ImportError:
        logger.warning("translators not installed.")
    except Exception as exc:
        logger.warning("translators backend unavailable: %s", exc)

    return backends
