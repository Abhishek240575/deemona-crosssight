"""Claude list prices used to *estimate* AI cost from recorded token counts.

Defaults are Anthropic's first-party API list prices in USD per million tokens (checked
2026-12-09). They exclude prompt caching discounts, fast mode, Batch API discounts and taxes,
so the dashboard labels every amount as an estimate. Override or extend with
CROSSSIGHT_AI_PRICES, a JSON object such as {"claude-opus-5-5": [4.0, 20.0]}
(input, output per million tokens)."""

from __future__ import annotations

import json
import logging

from ..config import get_settings

log = logging.getLogger(__name__)

DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-fable-5-1": (10.0, 50.0),
    "claude-fable-5": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.0, 5.0),
}
PRICES_CHECKED = "2026-12-09"


def price_table() -> dict[str, tuple[float, float]]:
    table = dict(DEFAULT_PRICES)
    raw = get_settings().ai_prices.strip()
    if raw:
        try:
            for model, pair in json.loads(raw).items():
                table[model] = (float(pair[0]), float(pair[1]))
        except (ValueError, TypeError, IndexError, AttributeError):
            log.error("CROSSSIGHT_AI_PRICES is not valid JSON of the form {\"model\": [input, output]}; ignored.")
    return table


def price_for(model: str, table: dict[str, tuple[float, float]] | None = None) -> tuple[float, float] | None:
    table = table or price_table()
    if model in table:
        return table[model]
    # Dated or suffixed ids (e.g. claude-x-20260101) fall back to their base id.
    for known in sorted(table, key=len, reverse=True):
        if model.startswith(known):
            return table[known]
    return None


def estimate_usd(model: str, input_tokens: int, output_tokens: int, table=None) -> float | None:
    p = price_for(model, table)
    if p is None:
        return None
    return (input_tokens * p[0] + output_tokens * p[1]) / 1_000_000
