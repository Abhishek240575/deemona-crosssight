"""The one place that builds the Anthropic client, so every feature reads the key the same way and
every request has credentials removed from it (app/security/redact.py)."""

from __future__ import annotations

from typing import Any

import anthropic

from ..config import get_settings
from ..security.redact import redact_content

KEY_MISSING = ("No Claude API key is configured. Set ANTHROPIC_API_KEY on the API service, restart it, "
               "then run the analysis again.")
KEY_REJECTED = ("Anthropic rejected the configured Claude API key (401). Check that ANTHROPIC_API_KEY on the API "
                "service is the full, active key and redeploy, then run the analysis again.")


class MissingCredentials(Exception):
    """Neither ANTHROPIC_API_KEY nor another credential the Anthropic SDK accepts is available."""


class RedactingClient(anthropic.Anthropic):
    """Removes credentials from the messages of every request, whichever feature sends it."""

    def _prepare_options(self, options: Any) -> Any:
        options = super()._prepare_options(options)
        body = options.json_data
        if isinstance(body, dict) and "messages" in body:
            options.json_data = {**body, "messages": redact_content(body["messages"])}
        return options


def claude_client() -> anthropic.Anthropic:
    # Without a key the SDK looks for its other credentials, e.g. an `ant auth login` profile.
    client = RedactingClient(api_key=get_settings().anthropic_api_key or None)
    if not (client.api_key or client.auth_token or getattr(client, "credentials", None)):
        raise MissingCredentials(KEY_MISSING)
    return client
