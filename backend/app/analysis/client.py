"""The one place that builds the Anthropic client, so every feature reads the key the same way."""

from __future__ import annotations

import anthropic

from ..config import get_settings

KEY_MISSING = ("No Claude API key is configured. Set ANTHROPIC_API_KEY on the API service, restart it, "
               "then run the analysis again.")
KEY_REJECTED = ("Anthropic rejected the configured Claude API key (401). Check that ANTHROPIC_API_KEY on the API "
                "service is the full, active key and redeploy, then run the analysis again.")


class MissingCredentials(Exception):
    """Neither ANTHROPIC_API_KEY nor another credential the Anthropic SDK accepts is available."""


def claude_client() -> anthropic.Anthropic:
    # Without a key the SDK looks for its other credentials, e.g. an `ant auth login` profile.
    client = anthropic.Anthropic(api_key=get_settings().anthropic_api_key or None)
    if not (client.api_key or client.auth_token or getattr(client, "credentials", None)):
        raise MissingCredentials(KEY_MISSING)
    return client
