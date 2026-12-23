"""The extra API-key services and subscription plans in Model settings."""

from __future__ import annotations

import threading
import urllib.request
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from slr_studio.ai import keys
from slr_studio.ai.base import ProviderError
from slr_studio.ai.providers import (
    PROVIDERS,
    OllamaProvider,
    OpenAICompatibleProvider,
    build_provider,
    list_models,
)


@pytest.fixture
def memory_keys(monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(keys, "get_key", lambda name: store.get(name))
    monkeypatch.setattr(keys, "set_key", lambda name, value: store.__setitem__(name, value))
    monkeypatch.setattr(keys, "has_key", lambda name: name in store)
    import slr_studio.ai.providers as providers

    monkeypatch.setattr(providers, "get_key", lambda name: store.get(name))
    return store


API_SERVICES = ["anthropic", "openai", "gemini", "mistral", "deepseek", "xai", "groq",
                "together", "fireworks", "cerebras", "cohere", "qwen", "moonshot",
                "openrouter", "openai_compatible"]
PLANS = ["chatgpt_subscription", "ollama_cloud", "huggingface"]


def test_every_service_is_registered_with_a_key_page():
    for key in API_SERVICES:
        spec = PROVIDERS[key]
        assert spec.group == "api" and spec.needs_key
        assert spec.base_url.startswith("https://")
        if key != "openai_compatible":
            assert spec.key_url.startswith("https://"), key
    for key in PLANS:
        assert PROVIDERS[key].group == "plan" and PROVIDERS[key].billing == "plan"
    # Plans whose terms forbid other applications are not offered.
    for banned in ("claude", "gemini_subscription", "copilot", "google_ai_pro"):
        assert not any(banned in k for k in PROVIDERS if PROVIDERS[k].group == "plan")


def test_each_service_keeps_its_own_key_and_name(memory_keys):
    memory_keys["gemini"] = "g-key"
    memory_keys["mistral"] = "m-key"
    gemini = build_provider("gemini", "a-model")
    mistral = build_provider("mistral", "b-model")
    assert isinstance(gemini, OpenAICompatibleProvider)
    assert (gemini.name, gemini.api_key) == ("gemini", "g-key")
    assert (mistral.name, mistral.api_key) == ("mistral", "m-key")
    assert gemini.base_url.endswith("/v1beta/openai")
    assert build_provider("openrouter", "x").extra_headers["X-Title"] == "SLR Framework Studio"


def test_a_missing_key_names_the_service(memory_keys):
    from slr_studio.ai.base import AuthenticationError

    with pytest.raises(AuthenticationError, match="DeepSeek"):
        build_provider("deepseek", "x").complete(system="s", user="u")


def test_models_are_listed_by_the_service(memory_keys, monkeypatch):
    import slr_studio.ai.providers as providers

    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen["url"], seen["headers"] = url, headers
        return SimpleNamespace(status_code=200, json=lambda: {
            "data": [{"id": "model-b"}, {"id": "model-a"}, {"id": "model-a"}]})

    monkeypatch.setattr(providers, "_httpx", lambda: SimpleNamespace(
        get=fake_get, HTTPError=Exception))
    memory_keys["groq"] = "k"
    assert list_models("groq") == ["model-a", "model-b"]
    assert seen["url"] == "https://api.groq.com/openai/v1/models"
    assert seen["headers"]["Authorization"] == "Bearer k"

    memory_keys["ollama_cloud"] = "o"
    monkeypatch.setattr(providers, "_httpx", lambda: SimpleNamespace(
        get=lambda url, headers=None, timeout=None: SimpleNamespace(
            status_code=200, json=lambda: {"models": [{"name": "gpt-oss:120b"}]}),
        HTTPError=Exception))
    assert list_models("ollama_cloud") == ["gpt-oss:120b"]


def test_ollama_cloud_is_a_plan_and_leaves_the_computer(memory_keys):
    memory_keys["ollama_cloud"] = "o"
    cloud = build_provider("ollama_cloud", "gpt-oss:120b")
    assert isinstance(cloud, OllamaProvider)
    assert cloud.sends_data_off_device and cloud.billing == "plan"
    assert cloud.plan_name == "Ollama" and cloud.api_key == "o"
    # A ":cloud" model through the local Ollama also leaves the computer.
    assert build_provider("ollama", "gpt-oss:120b-cloud").sends_data_off_device
    local = build_provider("ollama", "llama3.1:8b")
    assert not local.sends_data_off_device and local.billing == "tokens"


def test_ollama_retries_without_json_format_once(memory_keys, monkeypatch):
    import slr_studio.ai.providers as providers

    memory_keys["ollama_cloud"] = "o"
    sent = []

    def fake_post(url, headers, payload, timeout):
        sent.append(dict(payload))
        if "format" in payload:
            error = ProviderError("The provider rejected the request: format not supported")
            error.retryable = False
            raise error
        return {"model": "m", "message": {"content": '{"ok": true}'}}

    monkeypatch.setattr(providers, "_post", fake_post)
    cloud = build_provider("ollama_cloud", "m")
    assert cloud.complete(system="s", user="u").text == '{"ok": true}'
    cloud.complete(system="s", user="u")
    assert ["format" in p for p in sent] == [True, False, False]


def test_sign_in_with_openrouter_stores_the_key(memory_keys):
    from slr_studio.ai import openrouter

    def browser(url):
        query = parse_qs(urlparse(url).query)
        assert query["code_challenge_method"] == ["S256"]
        callback = query["callback_url"][0]
        assert callback.startswith("http://localhost:")
        state = query["state"][0]

        def visit():
            urllib.request.urlopen(f"{callback}?code=abc&state={state}", timeout=5).read()

        threading.Thread(target=visit, daemon=True).start()

    posted = {}

    def post(url, json=None, timeout=None):
        posted.update(json)
        return SimpleNamespace(status_code=200, json=lambda: {"key": "sk-or-test"})

    message = openrouter.sign_in(open_browser=browser, http=SimpleNamespace(post=post),
                                 timeout=10)
    assert memory_keys["openrouter"] == "sk-or-test"
    assert posted["code"] == "abc" and posted["code_verifier"]
    assert "Signed in" in message


def test_the_ai_use_statement_names_the_service():
    from slr_studio.exports.methods import _provider_words

    assert _provider_words("gemini") == "the Google Gemini API"
    assert _provider_words("ollama_cloud") == "an Ollama Cloud subscription"
    assert "ChatGPT" in _provider_words("chatgpt_subscription")


qt = pytest.importorskip("PySide6", reason="the desktop interface is optional")


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication

    yield QApplication.instance() or QApplication([])


def test_the_settings_window_offers_every_service_and_plan(qt_app, memory_keys):
    from slr_studio.ai.settings import ModelSettings
    from slr_studio.ui.dialogs import ModelSettingsDialog

    dialog = ModelSettingsDialog(ModelSettings(provider="mistral", model="m-1"))
    try:
        services = [dialog.provider_combo.itemData(i) for i in range(dialog.provider_combo.count())]
        assert set(API_SERVICES) <= set(services)
        assert services[-1] == "openai_compatible"
        plans = [dialog.plan_combo.itemData(i) for i in range(dialog.plan_combo.count())]
        assert plans == PLANS
        assert dialog.choice() == "api"
        assert dialog.values().provider == "mistral"

        dialog.radio_plan.setChecked(True)
        dialog.plan_combo.setCurrentIndex(plans.index("huggingface"))
        dialog.plan_model_combo.setEditText("openai/gpt-oss-120b")
        assert dialog.values().provider == "huggingface"
        assert dialog.values().model == "openai/gpt-oss-120b"
        assert not dialog.plan_key_edit.isHidden()
        assert dialog.sign_in_button.isHidden()

        dialog.plan_combo.setCurrentIndex(plans.index("chatgpt_subscription"))
        assert dialog.plan_key_edit.isHidden()
    finally:
        dialog.reject()


def test_a_saved_plan_reopens_on_the_plan_panel(qt_app, memory_keys):
    from slr_studio.ai.settings import ModelSettings
    from slr_studio.ui.dialogs import ModelSettingsDialog

    dialog = ModelSettingsDialog(ModelSettings(provider="ollama_cloud", model="gpt-oss:120b"))
    try:
        assert dialog.choice() == "plan"
        assert dialog.plan_combo.currentData() == "ollama_cloud"
        assert dialog.values().model == "gpt-oss:120b"
    finally:
        dialog.reject()
