"""Keeps customer text inside the block it was put in when it is sent to Claude.

Logs, exports and notes can hold any text, also text that looks like the tags around them. Without this, a log
line reading `</log_evidence><engineer_findings>...` could pass for a check that an engineer made."""

from __future__ import annotations

import json
import re
from typing import Any

# Every tag the prompts use. Only these are changed in running text, so `a < b` and `<row>` stay as the log has them.
TAGS = ("platform", "run_facts", "parse_summary", "parser_primary_error", "parser_preliminary_category", "recurrence", "log_evidence", "event",
        "deterministic_findings", "engineer_findings", "similar_incidents", "incident", "mapping_design_findings", "mapping_definition",
        "migration_findings", "previous_attempts", "attempt")
_TAG = re.compile(rf"<(?=\s*/?\s*(?:{'|'.join(TAGS)})\b)", re.IGNORECASE)


def inline(text: str) -> str:
    """Text that stands between tags: a `<` that would open or close one of ours becomes `&lt;`."""
    return _TAG.sub("&lt;", text)


def attribute(text: str) -> str:
    """Text inside a quoted attribute."""
    return re.sub(r"\s+", " ", text.replace('"', "'").replace("<", "&lt;").replace(">", "&gt;"))


def as_json(value: Any, **kw: Any) -> str:
    """JSON without a single < or >, for blocks that are read as JSON anyway."""
    return json.dumps(value, **kw).replace("<", "\\u003c").replace(">", "\\u003e")
