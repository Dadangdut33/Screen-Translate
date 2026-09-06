"""OpenAI-compatible provider protocol and application registration tests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from screen_translate.config.settings import DEFAULTS
from screen_translate.core.translation.base import TranslationError
from screen_translate.core.translation.openai_compatible_backend import (
    OpenAICompatibleBackend,
    OpenAICompatibleConfig,
)


@pytest.mark.parametrize(
    ("base", "endpoint"),
    [
        ("http://localhost:1234", "http://localhost:1234/v1/chat/completions"),
        (" http://localhost:1234/v1/ ", "http://localhost:1234/v1/chat/completions"),
        ("https://connector.test/prefix/api/v1", "https://connector.test/prefix/api/v1/chat/completions"),
        ("https://connector.test/custom", "https://connector.test/custom/chat/completions"),
        ("https://connector.test/v1/chat/completions/", "https://connector.test/v1/chat/completions"),
    ],
)
def test_endpoint_preserves_api_prefix(base, endpoint):
    assert OpenAICompatibleConfig(base_url=base).endpoint_url() == endpoint


@pytest.mark.parametrize(
    "base",
    [
        "",
        "localhost:1234",
        "ftp://host/v1",
        "http://[bad",
        "https://host:bad",
        "https://user:secret@host/v1",
        "https://host/v1?key=secret",
    ],
)
def test_invalid_endpoint_does_not_expose_credentials(base):
    with pytest.raises(TranslationError, match=r"HTTP\(S\)") as exc:
        OpenAICompatibleConfig(base_url=base).endpoint_url()
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize("api_key", ["", " secret-key "])
def test_translation_payload_and_optional_auth(monkeypatch, api_key):
    post = Mock(return_value=Mock(json=lambda: {"choices": [{"message": {"content": "  こんにちは  "}}]}))
    monkeypatch.setattr(requests, "post", post)
    config = OpenAICompatibleConfig(
        model="connector/model-id",
        api_key=api_key,
        timeout=120,
        proxies={"https": "http://proxy.test:8080"},
        system_prompt_template="Translate {{source_language}} to {{target_language}}.",
        user_prompt_template="Input: {{text}}",
    )
    backend = OpenAICompatibleBackend(config)
    assert backend.translate("hello {{target_language}}", "auto", "ja") == "こんにちは"
    args, kwargs = post.call_args
    assert args == ("http://127.0.0.1:1234/v1/chat/completions",)
    assert kwargs["json"] == {
        "model": "connector/model-id",
        "stream": False,
        "messages": [
            {"role": "system", "content": "Translate Auto Detect to Japanese."},
            {"role": "user", "content": "Input: hello {{target_language}}"},
        ],
    }
    assert kwargs["timeout"] == 120
    assert kwargs["proxies"] == config.proxies
    assert kwargs["headers"].get("Authorization") == ("Bearer secret-key" if api_key else None)
    assert backend.requires_api_key is False
    assert "auto" in backend.available_languages()
    assert "auto" not in backend.available_target_languages("en")


def test_no_proxy_and_empty_system_prompt(monkeypatch):
    post = Mock(
        return_value=Mock(
            json=lambda: {
                "choices": [
                    {"message": {"content": [{"type": "text", "text": "bon"}, {"type": "text", "text": "jour"}]}}
                ]
            }
        )
    )
    monkeypatch.setattr(requests, "post", post)
    backend = OpenAICompatibleBackend(
        OpenAICompatibleConfig(
            model="local",
            system_prompt_template="",
            no_proxy="127.0.0.1",
            proxies={"http": "http://proxy.test:8080"},
        )
    )
    assert backend.translate("hello", "en", "fr") == "bonjour"
    assert post.call_args.kwargs["proxies"] == {"http": "", "https": ""}
    assert post.call_args.kwargs["json"]["messages"] == [{"role": "user", "content": "hello"}]


@pytest.mark.parametrize(
    "overrides", [{"model": ""}, {"timeout": "invalid"}, {"timeout": 0}, {"timeout": "nan"}, {"timeout": "inf"}]
)
def test_invalid_settings_fail_before_request(monkeypatch, overrides):
    post = Mock()
    monkeypatch.setattr(requests, "post", post)
    config = OpenAICompatibleConfig(**({"model": "local"} | overrides))
    with pytest.raises(TranslationError):
        OpenAICompatibleBackend(config).translate("hello", "en", "fr")
    post.assert_not_called()


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {"error": {"message": "secret"}},
        {},
        {"choices": []},
        {"choices": [None]},
        {"choices": [{"message": None}]},
        *[{"choices": [{"message": {"content": content}}]} for content in [None, "", "  ", 123, {}, []]],
        {"choices": [{"message": {"refusal": "secret"}}]},
        {"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]},
    ],
)
def test_malformed_or_incomplete_responses_raise_translation_error(monkeypatch, data):
    monkeypatch.setattr(requests, "post", Mock(return_value=Mock(json=lambda: data)))
    with pytest.raises(TranslationError) as exc:
        OpenAICompatibleBackend(OpenAICompatibleConfig(model="local")).translate("private input", "en", "fr")
    assert "secret" not in str(exc.value)
    assert "private input" not in str(exc.value)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (requests.Timeout("secret"), "timed out"),
        (requests.ConnectionError("secret"), "could not reach"),
        (requests.HTTPError("secret", response=SimpleNamespace(status_code=401)), "HTTP 401"),
        (requests.HTTPError("secret", response=SimpleNamespace(status_code=429)), "HTTP 429"),
    ],
)
def test_request_errors_are_actionable_and_redacted(monkeypatch, error, message):
    monkeypatch.setattr(requests, "post", Mock(side_effect=error))
    with pytest.raises(TranslationError, match=message) as exc:
        OpenAICompatibleBackend(OpenAICompatibleConfig(model="local")).translate("hello", "en", "fr")
    assert "secret" not in str(exc.value)


def test_invalid_json(monkeypatch):
    monkeypatch.setattr(requests, "post", Mock(return_value=Mock(json=Mock(side_effect=ValueError("secret")))))
    with pytest.raises(TranslationError, match="invalid JSON"):
        OpenAICompatibleBackend(OpenAICompatibleConfig(model="local")).translate("hello", "en", "fr")


def test_controller_snapshot_registers_independent_provider(monkeypatch):
    from screen_translate.ui import controller as module

    for name in ("get_all_translators_backends", "load_argos_backend", "load_deepl_official_backend"):
        monkeypatch.setattr(module, name, Mock(return_value=[]))
    for name in ("load_libretranslate_backend", "load_openrouter_backend"):
        monkeypatch.setattr(module, name, Mock(return_value=Mock(name=name)))
    values = DEFAULTS | {
        "openai_compatible_base_url": "https://connector.test/custom/v1",
        "openai_compatible_model": "my-model",
        "openai_compatible_api_key": "my-key",
        "openai_compatible_timeout": 90,
        "openai_compatible_system_prompt_template": "Translate to {{target_language}}",
        "openai_compatible_user_prompt_template": "{{text}}",
    }
    controller = SimpleNamespace(settings=values)
    snapshot = module.AppController._translation_backend_settings_snapshot(controller)
    backends = module.AppController.discover_translation_backends_from_snapshot(snapshot)
    backend = next(b for b in backends if isinstance(b, OpenAICompatibleBackend))
    assert backend.name == "OpenAI-compatible"
    post = Mock(return_value=Mock(json=lambda: {"choices": [{"message": {"content": "bonjour"}}]}))
    monkeypatch.setattr(requests, "post", post)
    assert backend.translate("hello", "en", "fr") == "bonjour"
    args, kwargs = post.call_args
    assert args == ("https://connector.test/custom/v1/chat/completions",)
    assert kwargs["headers"]["Authorization"] == "Bearer my-key"
    assert kwargs["json"]["model"] == "my-model"
    assert kwargs["json"]["messages"][0]["content"] == "Translate to French"
    assert kwargs["timeout"] == 90
