"""Sign in with OpenRouter: the reviewer's browser hands this application a key.

OpenRouter's documented flow for applications (OAuth with PKCE, no client
registration): the browser opens OpenRouter's authorisation page, the
reviewer approves, OpenRouter redirects to a one-off address on this
computer with a code, and the code is exchanged for an API key tied to the
reviewer's own OpenRouter account. The key is kept in Windows Credential
Manager like any other, and the reviewer can revoke it on OpenRouter's keys
page at any time.
"""

from __future__ import annotations

import secrets
import time
import webbrowser
from http.server import HTTPServer
from typing import Any, Callable
from urllib.parse import urlencode

from . import keys
from .base import AuthenticationError
from .chatgpt import _Callback, _handler_for, pkce_pair

__all__ = ["AUTH_URL", "EXCHANGE_URL", "sign_in"]

AUTH_URL = "https://openrouter.ai/auth"
EXCHANGE_URL = "https://openrouter.ai/api/v1/auth/keys"
CALLBACK_PATH = "/auth/callback"


class OpenRouterSignInError(AuthenticationError):
    """The browser sign-in did not produce a key."""


def sign_in(
    *,
    timeout: float = 300.0,
    should_stop: Callable[[], bool] | None = None,
    open_browser: Callable[[str], Any] = webbrowser.open,
    http: Any = None,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Open the browser, wait for OpenRouter, and store the key it issues.

    Returns a short description of what was stored. Blocks; run it off the
    interface thread.
    """
    callback = _Callback()
    server = HTTPServer(("127.0.0.1", 0), _handler_for(callback, path=CALLBACK_PATH))
    server.timeout = 0.5
    redirect = f"http://localhost:{server.server_address[1]}{CALLBACK_PATH}"
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urlencode({
        "callback_url": redirect,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "key_label": "SLR Framework Studio",
        "state": state,
    })
    try:
        open_browser(url)
        deadline = clock() + timeout
        while not callback.done.is_set():
            if should_stop is not None and should_stop():
                raise OpenRouterSignInError("Sign-in was cancelled.")
            if clock() > deadline:
                raise OpenRouterSignInError(
                    "Sign-in timed out. Nothing was changed; try again when "
                    "you are ready to sign in in the browser."
                )
            server.handle_request()
    finally:
        server.server_close()

    params = callback.params
    if params.get("state") not in (None, state):
        raise OpenRouterSignInError("The sign-in reply did not match this request.")
    code = params.get("code")
    if not code:
        raise OpenRouterSignInError(
            "OpenRouter did not approve the sign-in"
            + (f": {params['error']}" if params.get("error") else ".")
        )
    if http is None:
        import httpx as http  # noqa: PLC0415 - optional at import time
    try:
        response = http.post(
            EXCHANGE_URL,
            json={"code": code, "code_verifier": verifier, "code_challenge_method": "S256"},
            timeout=30.0,
        )
    except Exception as exc:
        raise OpenRouterSignInError(f"Could not reach OpenRouter: {exc}") from exc
    if response.status_code >= 400:
        raise OpenRouterSignInError(
            f"OpenRouter refused to issue a key ({response.status_code})."
        )
    key = (response.json() or {}).get("key")
    if not key:
        raise OpenRouterSignInError("OpenRouter's reply held no key.")
    keys.set_key("openrouter", key)
    return "Signed in. OpenRouter issued a key, now kept in Windows Credential Manager."
