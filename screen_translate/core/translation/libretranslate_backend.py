"""LibreTranslate backend with configurable local/remote endpoint support."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests

from .base import TranslationBackend, TranslationError

logger = logging.getLogger(__name__)
_LANGUAGE_CACHE: dict[
    tuple[str, str, tuple[tuple[str, str], ...]],
    tuple[list[str], dict[str, list[str]]],
] = {}


@dataclass(slots=True)
class LibreTranslateConfig:
    """Configuration for a LibreTranslate endpoint."""

    name: str = "LibreTranslate"
    use_local: bool = False
    local_port: str = "5000"
    host: str = "translate.argosopentech.com"
    port: str = ""
    use_https: bool = True
    api_key: str = ""
    proxies: dict[str, str] | None = None
    timeout: float = 20.0

    def base_url(self) -> str:
        """Return the configured base URL."""
        if self.use_local:
            port = self.local_port.strip() or "5000"
            return f"http://127.0.0.1:{port}"

        scheme = "https" if self.use_https else "http"
        host = self.host.strip() or "translate.argosopentech.com"
        port = self.port.strip()
        if port:
            return f"{scheme}://{host}:{port}"
        return f"{scheme}://{host}"


class LibreTranslateBackend(TranslationBackend):
    """LibreTranslate backend using the public/local HTTP API."""

    def __init__(self, config: LibreTranslateConfig) -> None:
        self._config = config
        self._langs: list[str] = []
        self._targets_by_source: dict[str, list[str]] = {}
        cached = _LANGUAGE_CACHE.get(self._cache_key())
        if cached is not None:
            langs, targets = cached
            self._langs = list(langs)
            self._targets_by_source = {k: list(v) for k, v in targets.items()}

    def _cache_key(self) -> tuple[str, str, tuple[tuple[str, str], ...]]:
        return (
            self._config.base_url(),
            self._config.api_key,
            tuple(sorted((self._config.proxies or {}).items())),
        )

    def has_cached_languages(self) -> bool:
        """Return True when language metadata is already cached in memory."""
        return bool(self._langs)

    def invalidate_languages_cache(self) -> None:
        """Clear the cached supported-language list."""
        _LANGUAGE_CACHE.pop(self._cache_key(), None)
        self._langs = []
        self._targets_by_source = {}

    @property
    def name(self) -> str:
        """Return backend name."""
        return str(self._config.name or "").strip() or "LibreTranslate"

    def available_languages(self) -> list[str]:
        """Return supported language codes from the configured endpoint."""
        if self._langs:
            return self._langs

        url = f"{self._config.base_url().rstrip('/')}/languages"
        try:
            response = requests.get(
                url,
                timeout=self._config.timeout,
                proxies=self._config.proxies or None,
            )
            response.raise_for_status()
            data = response.json()
            codes: set[str] = set()
            targets_by_source: dict[str, list[str]] = {}
            for item in data:
                if not isinstance(item, dict):
                    continue
                code = str(item.get("code", "")).strip()
                if not code:
                    continue
                codes.add(code)
                raw_targets = item.get("targets", [])
                targets = sorted(
                    {
                        str(target).strip()
                        for target in raw_targets
                        if str(target).strip()
                    }
                )
                targets_by_source[code] = targets
                codes.update(targets)

            normalized = sorted(code for code in codes if code)
            self._targets_by_source = targets_by_source
            self._langs = ["auto", *normalized] if normalized else ["auto"]
            if normalized:
                _LANGUAGE_CACHE[self._cache_key()] = (
                    list(self._langs),
                    {k: list(v) for k, v in self._targets_by_source.items()},
                )
        except Exception as exc:
            logger.warning("Failed to load LibreTranslate languages from %s: %s", url, exc)
            self._langs = ["auto"]

        return self._langs

    def available_target_languages(self, source_lang: str) -> list[str]:
        """Return target languages reachable from the given source language."""
        self.available_languages()
        source = source_lang.strip()
        if not source or source in {"auto", "Auto"}:
            union: set[str] = set()
            for targets in self._targets_by_source.values():
                union.update(targets)
            return sorted(union)
        return list(self._targets_by_source.get(source, []))

    def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        """Translate text with the configured LibreTranslate endpoint."""
        url = f"{self._config.base_url().rstrip('/')}/translate"
        payload = {
            "q": text,
            "source": source_lang,
            "target": target_lang,
            "format": "text",
        }
        api_key = self._config.api_key.strip()
        if api_key:
            payload["api_key"] = api_key

        try:
            started = time.perf_counter()
            parts = urlsplit(url)
            safe_url = f"{parts.scheme}://{parts.hostname}{f':{parts.port}' if parts.port else ''}{parts.path}"
            logger.debug(
                "LibreTranslate request: endpoint=%s languages=%s->%s chars=%d proxy=%s",
                safe_url,
                source_lang,
                target_lang,
                len(text),
                bool(self._config.proxies),
            )
            response = requests.post(
                url,
                data=payload,
                timeout=self._config.timeout,
                proxies=self._config.proxies or None,
            )
            response.raise_for_status()
            data = response.json()
            translated = str(data.get("translatedText", "")).strip()
            if not translated:
                raise TranslationError("LibreTranslate returned an empty response.")
            logger.debug(
                "LibreTranslate response: status=%s output_chars=%d elapsed=%.0fms",
                response.status_code,
                len(translated),
                (time.perf_counter() - started) * 1000.0,
            )
            return translated
        except TranslationError:
            raise
        except Exception as exc:
            detail = ""
            err_response = getattr(exc, "response", None)
            if err_response is not None:
                try:
                    detail = str(err_response.text).strip()
                except Exception:
                    detail = ""
            suffix = f" ({detail})" if detail else ""
            raise TranslationError(f"LibreTranslate error: {exc}{suffix}") from exc


def load_libretranslate_backend(
    *,
    name: str = "LibreTranslate",
    use_local: bool = False,
    local_port: str = "5000",
    host: str = "translate.argosopentech.com",
    port: str = "",
    use_https: bool = True,
    api_key: str = "",
    proxies: dict[str, str] | None = None,
) -> LibreTranslateBackend:
    """Create a configured LibreTranslate backend."""
    config = LibreTranslateConfig(
        name=str(name or "").strip() or "LibreTranslate",
        use_local=use_local,
        local_port=local_port,
        host=host,
        port=port,
        use_https=use_https,
        api_key=api_key,
        proxies=proxies,
    )
    return LibreTranslateBackend(config)
