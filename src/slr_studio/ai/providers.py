"""The backends, over plain HTTP.

Raw requests rather than each vendor's SDK: three small adapters are easier to
reason about than three dependency trees that drift apart, and the packaged
Windows build stays smaller. Each adapter does one thing -- turn a system and
user prompt into text and a token count -- and maps transport failures onto
the shared error types so the client's retry logic does not care which
backend is in use.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .base import (
    AuthenticationError,
    ConnectionLostError,
    LLMResponse,
    Provider,
    ProviderError,
    RateLimitError,
    Usage,
)
from .keys import get_key

__all__ = [
    "PROVIDERS", "ProviderSpec", "build_provider", "available_providers", "list_models",
]

ANTHROPIC_VERSION = "2023-06-01"


def _httpx():
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - bundled in the app
        raise ProviderError(
            "The httpx package is required to reach a language model."
        ) from exc
    return httpx


def _post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float):
    httpx = _httpx()
    try:
        response = httpx.post(url, headers=headers, json=payload, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise ProviderError(f"The request timed out after {timeout:.0f}s.") from exc
    except httpx.HTTPError as exc:
        raise ConnectionLostError(f"Could not reach the model: {exc}") from exc

    if response.status_code in (401, 403):
        raise AuthenticationError(
            "The API key was rejected. Check it under Tools → Model settings."
        )
    if response.status_code == 429:
        raise RateLimitError("Rate limited by the provider.")
    if response.status_code >= 500:
        detail = (response.text or "").strip()[:300]
        raise ProviderError(
            f"The provider returned {response.status_code}"
            + (f": {detail}" if detail else ".")
        )
    if response.status_code >= 400:
        detail = response.text[:300]
        error = ProviderError(f"The provider rejected the request: {detail}")
        error.retryable = False
        raise error
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderError("The provider returned a response that was not JSON.") from exc


def _refuses_temperature(exc: ProviderError, payload: dict[str, Any]) -> bool:
    """A refusal of the temperature setting itself, not of anything else."""
    return (
        "temperature" in payload
        and getattr(exc, "retryable", True) is False
        and "temperature" in str(exc).lower()
    )


class AnthropicProvider(Provider):
    """Claude via the Anthropic Messages API. The default."""

    name = "anthropic"
    sends_data_off_device = True

    def __init__(self, model: str, *, api_key: str | None = None,
                 base_url: str = "https://api.anthropic.com", **options: Any) -> None:
        super().__init__(model, **options)
        self.api_key = api_key or get_key("anthropic")
        self.base_url = base_url.rstrip("/")

    def complete(self, *, system: str, user: str, max_tokens: int = 1024,
                 temperature: float = 0.0, timeout: float = 120.0) -> LLMResponse:
        if not self.api_key:
            raise AuthenticationError(
                "No Anthropic API key is stored. Add one under "
                "Tools → Model settings, or set ANTHROPIC_API_KEY."
            )
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if self.sends_temperature:
            payload["temperature"] = temperature
        try:
            data = _post(f"{self.base_url}/v1/messages", headers, payload, timeout)
        except ProviderError as exc:
            if not _refuses_temperature(exc, payload):
                raise
            # Newer models choose their own temperature and refuse one. Ask
            # again without it, once, and let the log say none was sent.
            self.sends_temperature = False
            payload.pop("temperature", None)
            data = _post(f"{self.base_url}/v1/messages", headers, payload, timeout)
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            model=data.get("model", self.model),
            model_version=data.get("model", self.model),
            usage=Usage(
                prompt_tokens=int(usage.get("input_tokens", 0)),
                completion_tokens=int(usage.get("output_tokens", 0)),
            ),
            stop_reason=data.get("stop_reason", ""),
            raw=data,
        )


class OpenAICompatibleProvider(Provider):
    """Any endpoint that speaks the OpenAI chat-completions API.

    That covers OpenAI itself, Azure-hosted deployments, and the several
    gateways a university might put in front of a model, which is why the base
    URL is a setting rather than a constant.
    """

    name = "openai_compatible"
    sends_data_off_device = True

    def __init__(self, model: str, *, api_key: str | None = None,
                 base_url: str = "https://api.openai.com/v1",
                 json_mode: bool = True, key_name: str = "openai_compatible",
                 label: str = "", extra_headers: dict[str, str] | None = None,
                 billing: str = "tokens", plan_name: str = "", usage_page: str = "",
                 **options: Any) -> None:
        super().__init__(model, **options)
        # One class serves many services; each keeps its own key, and its
        # registry key is what the call log and the AI-use statement record.
        self.name = key_name
        self.label = label or "the OpenAI-compatible endpoint"
        self.api_key = api_key or get_key(key_name)
        self.base_url = base_url.rstrip("/")
        self.json_mode = json_mode
        self.extra_headers = dict(extra_headers or {})
        self.billing = billing
        self.plan_name = plan_name
        self.usage_page = usage_page
        #: Set once an endpoint refuses a separate system message (some
        #: open models served through Google's API do). The instructions
        #: then travel at the head of the user message, word for word.
        self.fold_system = False

    def _messages(self, system: str, user: str) -> list[dict[str, str]]:
        if self.fold_system:
            return [{"role": "user", "content": f"{system}\n\n---\n\n{user}"}]
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    def complete(self, *, system: str, user: str, max_tokens: int = 1024,
                 temperature: float = 0.0, timeout: float = 120.0) -> LLMResponse:
        if not self.api_key:
            raise AuthenticationError(
                f"No API key is stored for {self.label}. Add one under "
                "Tools → Model settings."
            )
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": self._messages(system, user),
        }
        if self.sends_temperature:
            payload["temperature"] = temperature
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "content-type": "application/json",
            **self.extra_headers,
        }
        url = f"{self.base_url}/chat/completions"
        # Not every endpoint that speaks this API accepts all of it. Two
        # refusals are worked around, each once and then remembered: JSON
        # mode (the answer is parsed and validated as JSON either way), and a
        # separate system message (its words are sent unchanged, ahead of the
        # record). Any other refusal is raised as it came.
        for _ in range(4):
            try:
                data = _post(url, headers, payload, timeout)
                break
            except ProviderError as exc:
                message = str(exc)
                if _refuses_temperature(exc, payload):
                    self.sends_temperature = False
                    payload.pop("temperature", None)
                elif self.json_mode and "response_format" in message:
                    self.json_mode = False
                    payload.pop("response_format", None)
                elif not self.fold_system and (
                    "instruction" in message.lower()
                    or "system" in message.lower()
                ) and getattr(exc, "retryable", True) is False:
                    self.fold_system = True
                    payload["messages"] = self._messages(system, user)
                else:
                    raise
        choices = data.get("choices") or [{}]
        text = (choices[0].get("message") or {}).get("content") or ""
        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            model=data.get("model", self.model),
            model_version=data.get("model", self.model),
            usage=Usage(
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
            ),
            stop_reason=choices[0].get("finish_reason", ""),
            raw=data,
        )


def _is_local(url: str) -> bool:
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").casefold()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local")


class OllamaProvider(Provider):
    """A model running locally through Ollama.

    The option for reviewers whose ethics approval or data agreement forbids
    sending records to a third party. Nothing leaves the machine.
    """

    name = "ollama"
    sends_data_off_device = False

    def __init__(self, model: str, *, base_url: str = "http://localhost:11434",
                 api_key: str | None = None, key_name: str = "",
                 label: str = "", billing: str = "", plan_name: str = "",
                 usage_page: str = "", **options: Any) -> None:
        super().__init__(model, **options)
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or (get_key(key_name) if key_name else None)
        if key_name:
            self.name = key_name
        self.label = label or "Ollama"
        hosted = not _is_local(self.base_url)
        # A ":cloud" model run through a signed-in local Ollama goes to
        # Ollama's servers, even though the address is this computer's.
        cloud_model = "cloud" in (model or "").casefold().split(":")[-1]
        self.sends_data_off_device = hosted or cloud_model
        self.billing = billing or ("plan" if (hosted or cloud_model) else "tokens")
        self.plan_name = plan_name or ("Ollama" if self.billing == "plan" else "")
        self.usage_page = usage_page or (
            "https://ollama.com/settings" if self.billing == "plan" else "")
        self.json_format = True

    def complete(self, *, system: str, user: str, max_tokens: int = 1024,
                 temperature: float = 0.0, timeout: float = 600.0) -> LLMResponse:
        # Local models are slower, so the default timeout is longer.
        if not _is_local(self.base_url) and not self.api_key:
            raise AuthenticationError(
                f"No API key is stored for {self.label}. Create one at "
                "ollama.com (Settings → Keys) and add it under Tools → Model settings."
            )
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if self.json_format:
            payload["format"] = "json"
        try:
            data = _post(f"{self.base_url}/api/chat", headers, payload, timeout)
        except ProviderError as exc:
            # Ollama's cloud models do not take structured output. The answer
            # is parsed and validated as JSON either way, so ask again
            # without it, once, and remember.
            if not (self.json_format and getattr(exc, "retryable", True) is False
                    and "format" in str(exc).lower()):
                raise
            self.json_format = False
            payload.pop("format", None)
            data = _post(f"{self.base_url}/api/chat", headers, payload, timeout)
        text = (data.get("message") or {}).get("content") or ""
        return LLMResponse(
            text=text,
            model=data.get("model", self.model),
            model_version=data.get("model", self.model),
            usage=Usage(
                prompt_tokens=int(data.get("prompt_eval_count", 0)),
                completion_tokens=int(data.get("eval_count", 0)),
            ),
            stop_reason=data.get("done_reason", ""),
            raw=data,
        )


@dataclass(frozen=True)
class ProviderSpec:
    key: str
    label: str
    factory: type[Provider]
    default_model: str
    needs_key: bool
    base_url: str
    description: str
    #: "key" (an API key), "signin" (Sign in with ChatGPT) or "none".
    auth: str = "key"
    #: Where the reviewer gets a key or token.
    key_url: str = ""
    #: "api" (pay as you go), "plan" (a subscription) or "local".
    group: str = "api"
    #: For plan billing: the plan's name and where its usage is shown.
    plan_name: str = ""
    usage_page: str = ""
    #: Can sign in through the browser to get a key (OpenRouter).
    browser_key: bool = False
    #: Options passed to the provider class.
    extra: tuple = ()

    @property
    def sends_data_off_device(self) -> bool:
        return self.factory.sends_data_off_device

    @property
    def billing(self) -> str:
        if self.group == "plan":
            return "plan"
        return getattr(self.factory, "billing", "tokens")


# The default models below are starting points, not recommendations. Model
# names change often, so the model string is an editable field in the settings
# panel and whatever was actually used is recorded in `ai_call` and reported in
# the AI-use statement.
PROVIDERS: dict[str, ProviderSpec] = {
    "anthropic": ProviderSpec(
        key="anthropic",
        label="Anthropic (Claude)",
        factory=AnthropicProvider,
        default_model="claude-sonnet-5-5",
        needs_key=True,
        base_url="https://api.anthropic.com",
        description="Claude, paid per token. Records are sent to Anthropic's API.",
        key_url="https://console.anthropic.com/settings/keys",
    ),
    "openai_compatible": ProviderSpec(
        key="openai_compatible",
        label="Other OpenAI-compatible endpoint (Azure, a university gateway)",
        factory=OpenAICompatibleProvider,
        default_model="gpt-4o-mini",
        needs_key=True,
        base_url="https://api.openai.com/v1",
        description=(
            "OpenAI, an Azure deployment, or any gateway speaking the same "
            "chat-completions API. Set the base URL to match."
        ),
    ),
    **{spec.key: spec for spec in [
        ProviderSpec(
            key=key, label=label, factory=OpenAICompatibleProvider,
            default_model=model, needs_key=True, base_url=url,
            description=description, key_url=key_url,
            browser_key=key == "openrouter",
            extra=(("extra_headers", {"HTTP-Referer": "https://github.com/dr-kuldeep-verma/slr-framework-studio",
                                      "X-Title": "SLR Framework Studio"}),)
            if key == "openrouter" else (),
        )
        for key, label, model, url, key_url, description in [
            ("openai", "OpenAI (GPT)", "", "https://api.openai.com/v1",
             "https://platform.openai.com/api-keys",
             "GPT models, paid per token. Records are sent to OpenAI's API."),
            ("gemini", "Google Gemini", "", "https://generativelanguage.googleapis.com/v1beta/openai",
             "https://aistudio.google.com/apikey",
             "Gemini models; a free tier exists. On the free tier Google may "
             "use what is sent to improve its products and people may read it, "
             "so use a paid (billing-enabled) key for unpublished data."),
            ("mistral", "Mistral AI", "", "https://api.mistral.ai/v1",
             "https://console.mistral.ai/api-keys",
             "Mistral models, paid per token, with servers in the EU."),
            ("deepseek", "DeepSeek", "", "https://api.deepseek.com/v1",
             "https://platform.deepseek.com/api_keys",
             "DeepSeek models, paid per token; inexpensive. Records are "
             "processed on DeepSeek's servers in China."),
            ("xai", "xAI (Grok)", "", "https://api.x.ai/v1",
             "https://console.x.ai",
             "Grok models, paid per token. Records are sent to xAI's API."),
            ("groq", "Groq", "", "https://api.groq.com/openai/v1",
             "https://console.groq.com/keys",
             "Open models (Llama, Qwen, GPT-OSS) on very fast hardware; a "
             "free tier with low rate limits."),
            ("together", "Together AI", "", "https://api.together.xyz/v1",
             "https://api.together.ai/settings/api-keys",
             "Many open models, paid per token."),
            ("fireworks", "Fireworks AI", "", "https://api.fireworks.ai/inference/v1",
             "https://fireworks.ai/account/api-keys",
             "Many open models, paid per token."),
            ("cerebras", "Cerebras", "", "https://api.cerebras.ai/v1",
             "https://cloud.cerebras.ai",
             "Open models on very fast hardware; a free tier exists."),
            ("cohere", "Cohere (Command)", "", "https://api.cohere.ai/compatibility/v1",
             "https://dashboard.cohere.com/api-keys",
             "Cohere's Command models, paid per token."),
            ("qwen", "Alibaba Cloud (Qwen)", "", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
             "https://modelstudio.console.alibabacloud.com",
             "Qwen models through Alibaba Cloud Model Studio (international)."),
            ("moonshot", "Moonshot AI (Kimi)", "", "https://api.moonshot.ai/v1",
             "https://platform.moonshot.ai/console/api-keys",
             "Kimi models, paid per token."),
            ("openrouter", "OpenRouter (hundreds of models, one key)", "",
             "https://openrouter.ai/api/v1", "https://openrouter.ai/keys",
             "One account for models from most providers, paid from "
             "OpenRouter credits; some models are free. Sign in to get a key "
             "without copying one."),
        ]
    ]},
    "ollama": ProviderSpec(
        key="ollama",
        label="Local model (Ollama)",
        factory=OllamaProvider,
        default_model="llama3.1:8b",
        needs_key=False,
        base_url="http://localhost:11434",
        description=(
            "Runs on this computer. Nothing is sent anywhere. Choose this "
            "when records may not leave the machine."
        ),
        auth="none",
        group="local",
    ),
    "ollama_cloud": ProviderSpec(
        key="ollama_cloud",
        label="Ollama Cloud (Free, Pro or Max plan)",
        factory=OllamaProvider,
        default_model="",
        needs_key=True,
        base_url="https://ollama.com",
        description=(
            "Large open models on Ollama's servers, within your Ollama plan's "
            "usage limits; no per-call charge on Pro or Max. Records are sent "
            "to Ollama."
        ),
        key_url="https://ollama.com/settings/keys",
        group="plan",
        plan_name="Ollama",
        usage_page="https://ollama.com/settings",
    ),
    "huggingface": ProviderSpec(
        key="huggingface",
        label="Hugging Face (PRO plan credits)",
        factory=OpenAICompatibleProvider,
        default_model="",
        needs_key=True,
        base_url="https://router.huggingface.co/v1",
        description=(
            "Open models through Hugging Face Inference Providers, paid from "
            "your account's monthly credits (PRO includes some each month; "
            "beyond that PRO is charged per use). Records are sent to "
            "Hugging Face and the provider that runs the model."
        ),
        key_url="https://huggingface.co/settings/tokens/new?tokenType=fineGrained",
        group="plan",
        plan_name="Hugging Face",
        usage_page="https://huggingface.co/settings/billing",
    ),
}


def _register_chatgpt() -> None:
    # Imported here: chatgpt.py imports this module's neighbours, not this one,
    # but keeping the registry free of its import order is simpler.
    from .chatgpt import RESOURCE, ChatGPTSubscriptionProvider

    PROVIDERS["chatgpt_subscription"] = ProviderSpec(
        key="chatgpt_subscription",
        label="ChatGPT subscription (Go, Plus or Pro)",
        factory=ChatGPTSubscriptionProvider,
        # Chosen from the account's own model list after signing in.
        default_model="",
        needs_key=False,
        base_url=RESOURCE,
        description=(
            "Uses your ChatGPT plan through Sign in with ChatGPT: no API key "
            "and no per-call charge, within your plan's usage limits. "
            "Records are sent to OpenAI under your ChatGPT account."
        ),
        auth="signin",
        group="plan",
        plan_name="ChatGPT",
    )


_register_chatgpt()


def build_provider(key: str, model: str | None = None, **options: Any) -> Provider:
    """Create a provider by its registry key."""
    spec = PROVIDERS.get(key)
    if spec is None:
        known = ", ".join(sorted(PROVIDERS))
        raise ProviderError(f"Unknown provider {key!r}. Available: {known}.")
    options.setdefault("base_url", spec.base_url)
    if not options.get("base_url"):
        options["base_url"] = spec.base_url
    if spec.factory in (OpenAICompatibleProvider, OllamaProvider) and spec.key != "ollama":
        options.setdefault("key_name", spec.key)
        options.setdefault("label", spec.label)
        if spec.group == "plan":
            options.setdefault("billing", "plan")
            options.setdefault("plan_name", spec.plan_name)
            options.setdefault("usage_page", spec.usage_page)
    for name, value in spec.extra:
        options.setdefault(name, value)
    return spec.factory(model or spec.default_model, **options)


def list_models(key: str, *, base_url: str = "", api_key: str | None = None,
                timeout: float = 20.0) -> list[str]:
    """The models a service offers this key, newest names as the service gives them.

    Asked of the service rather than written into the application, because
    model names change every few months.
    """
    spec = PROVIDERS.get(key)
    if spec is None:
        raise ProviderError(f"Unknown provider {key!r}.")
    base = (base_url or spec.base_url).rstrip("/")
    api_key = api_key or get_key(key)
    httpx = _httpx()
    if spec.factory is OllamaProvider:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        url = f"{base}/api/tags"
    elif spec.factory is AnthropicProvider:
        headers = {"x-api-key": api_key or "", "anthropic-version": ANTHROPIC_VERSION}
        url = f"{base}/v1/models?limit=100"
    else:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        url = f"{base}/models"
    if spec.needs_key and not api_key:
        raise AuthenticationError(f"Add the key for {spec.label} first.")
    try:
        response = httpx.get(url, headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:
        raise ProviderError(f"Could not reach {spec.label}: {exc}") from exc
    if response.status_code in (401, 403):
        raise AuthenticationError(f"{spec.label} rejected the key.")
    if response.status_code >= 400:
        raise ProviderError(
            f"{spec.label} would not list its models ({response.status_code})."
        )
    data = response.json()
    rows = data.get("models") if isinstance(data, dict) and "models" in data else (
        data.get("data") if isinstance(data, dict) else data)
    names = []
    for row in rows or []:
        if isinstance(row, str):
            names.append(row)
        elif isinstance(row, dict):
            name = row.get("id") or row.get("name") or row.get("model")
            if name:
                names.append(str(name).removeprefix("models/"))
    return sorted(dict.fromkeys(names), key=str.casefold)


def available_providers() -> list[dict[str, Any]]:
    """Every provider with whether it is ready to use, for the settings panel."""
    from .keys import has_key

    out: list[dict[str, Any]] = []
    for spec in PROVIDERS.values():
        if spec.auth == "signin":
            from .chatgpt import ChatGPTSession

            ready = ChatGPTSession().signed_in()
        else:
            ready = (not spec.needs_key) or has_key(spec.key)
        out.append(
            {
                "key": spec.key,
                "label": spec.label,
                "default_model": spec.default_model,
                "needs_key": spec.needs_key,
                "has_key": has_key(spec.key) if spec.needs_key else True,
                "ready": ready,
                "base_url": spec.base_url,
                "description": spec.description,
                "sends_data_off_device": spec.sends_data_off_device,
                "auth": spec.auth,
                "billing": spec.billing,
                "group": spec.group,
                "key_url": spec.key_url,
            }
        )
    return out


def parse_json_object(text: str) -> dict[str, Any]:
    """Pull a JSON object out of a model's answer.

    Models asked for JSON sometimes wrap it in a fenced code block or add a
    sentence of commentary. Rather than fail the whole record, take the
    outermost braces. Anything beyond that is a genuine format error and the
    client retries it.
    """
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.split("```")[1] if "```" in text[3:] else text[3:]
        if text.lstrip().startswith("json"):
            text = text.lstrip()[4:]
        text = text.strip("`").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start : end + 1])
    raise ValueError("No JSON object found in the response.")
