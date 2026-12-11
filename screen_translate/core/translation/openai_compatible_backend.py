"""Translation through local or hosted OpenAI-compatible Chat Completions APIs."""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pycountry
import requests

from .base import TranslationBackend, TranslationError
from .openrouter_backend import render_prompt_template

DEFAULT_BASE_URL = "http://127.0.0.1:1234/v1"
logger = logging.getLogger(__name__)
DEFAULT_SYSTEM_PROMPT = (
    "You are a precise translation engine.\n"
    "Translate from {{source_language}} to {{target_language}}.\n"
    "If the source language is Auto Detect, detect it from the input.\n"
    "Return only the translated text."
)


@dataclass(slots=True)
class OpenAICompatibleConfig:
    """Connection and prompt settings, independent of OpenRouter configuration."""

    name: str = "OpenAI-compatible"
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    model: str = ""
    timeout: float | str = 60.0
    system_prompt_template: str = DEFAULT_SYSTEM_PROMPT
    user_prompt_template: str = "{{text}}"
    proxies: dict[str, str] | None = None
    no_proxy: str = ""

    def endpoint_url(self) -> str:
        """Accept an API base or full endpoint, preserving connector path prefixes."""
        try:
            parts = urlsplit(self.base_url.strip())
            if parts.scheme not in {"http", "https"} or not parts.hostname:
                raise ValueError
            if parts.username or parts.password or parts.query or parts.fragment:
                raise ValueError
            # Also validate malformed port numbers without exposing the URL in errors.
            _ = parts.port
        except ValueError:
            raise TranslationError(
                "OpenAI-compatible: enter an HTTP(S) base URL without credentials, query, or fragment."
            ) from None
        path = parts.path.rstrip("/") or "/v1"
        if not path.endswith("/chat/completions"):
            path += "/chat/completions"
        return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


class OpenAICompatibleBackend(TranslationBackend):
    """Generic, non-streaming Chat Completions provider with optional bearer auth."""

    def __init__(self, config: OpenAICompatibleConfig) -> None:
        self._config = config
        # Available choices are prompt languages, not a promise of model capability.
        # Do not contact a separate translation service to populate this list.
        self._languages: dict[str, str] = {
            str(language.alpha_2): str(language.name)
            for language in pycountry.languages
            if hasattr(language, "alpha_2")
        }
        self._languages.update(
            {
                "auto": "Auto Detect",
                "zh-CN": "Chinese (Simplified)",
                "zh-TW": "Chinese (Traditional)",
            }
        )

    @property
    def name(self) -> str:
        return self._config.name.strip() or "OpenAI-compatible"

    def available_languages(self) -> list[str]:
        return ["auto", *sorted(code for code in self._languages if code != "auto")]

    def language_display_name(self, code: str) -> str:
        return self._languages.get(code, code)

    def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        context = {
            "text": text,
            "source_language": self.language_display_name(source_lang),
            "target_language": self.language_display_name(target_lang),
        }
        system_prompt = render_prompt_template(self._config.system_prompt_template.strip(), context)
        user_prompt = render_prompt_template(self._config.user_prompt_template.strip() or "{{text}}", context)
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_prompt})
        return self.complete(messages)

    def complete(self, messages: list[dict[str, Any]]) -> str:
        """Shared transport for text and image messages; never expose response bodies in errors."""
        endpoint = self._config.endpoint_url()
        model = self._config.model.strip()
        if not model:
            raise TranslationError("OpenAI-compatible: set a model ID in provider settings.")
        try:
            timeout = float(self._config.timeout)
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise TranslationError("OpenAI-compatible: timeout must be a positive number of seconds.") from None
        # Keep optional sampling parameters absent for models that reject them.
        headers = {"Content-Type": "application/json"}
        if api_key := self._config.api_key.strip():
            headers["Authorization"] = f"Bearer {api_key}"
        proxies = self._config.proxies or None
        if self._config.no_proxy and requests.utils.should_bypass_proxies(endpoint, self._config.no_proxy):
            proxies = {"http": "", "https": ""}

        parts = urlsplit(endpoint)
        safe_endpoint = f"{parts.scheme}://{parts.hostname}{f':{parts.port}' if parts.port else ''}{parts.path}"
        started = time.perf_counter()
        logger.debug(
            "OpenAI-compatible request: endpoint=%s model=%s messages=%d timeout=%.1fs proxy=%s",
            safe_endpoint,
            model,
            len(messages),
            timeout,
            bool(proxies),
        )
        try:
            response = requests.post(
                endpoint,
                headers=headers,
                json={"model": model, "messages": messages, "stream": False},
                timeout=timeout,
                proxies=proxies,
            )
            response.raise_for_status()
            logger.debug(
                "OpenAI-compatible response: model=%s status=%s elapsed=%.0fms",
                model,
                response.status_code,
                (time.perf_counter() - started) * 1000.0,
            )
        except requests.Timeout:
            raise TranslationError(
                "OpenAI-compatible: request timed out. Check the server or increase the timeout."
            ) from None
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise TranslationError(
                f"OpenAI-compatible: server returned HTTP {status}. Check the base URL, API key, and model ID."
            ) from None
        except requests.RequestException:
            raise TranslationError(
                "OpenAI-compatible: could not reach the server. Check the base URL and proxy settings."
            ) from None
        try:
            data = response.json()
        except ValueError:
            raise TranslationError("OpenAI-compatible: server returned invalid JSON. Check the API base URL.") from None
        return self._response_text(data)

    @staticmethod
    def _response_text(data: object) -> str:
        """Reject malformed or empty responses instead of displaying Python objects."""
        if not isinstance(data, dict) or data.get("error"):
            raise TranslationError("OpenAI-compatible: server returned an invalid completion or an API error.")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise TranslationError("OpenAI-compatible: server returned no valid choices.")
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise TranslationError("OpenAI-compatible: translation was truncated. Increase the server's output limit.")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise TranslationError("OpenAI-compatible: server returned an invalid message.")
        if message.get("refusal") or choice.get("finish_reason") == "content_filter":
            raise TranslationError("OpenAI-compatible: the model declined to translate this text.")
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                part["text"]
                for part in content
                if isinstance(part, dict) and part.get("type", "text") == "text" and isinstance(part.get("text"), str)
            )
        if not isinstance(content, str) or not content.strip():
            raise TranslationError("OpenAI-compatible: server returned no translated text.")
        return content.strip()
