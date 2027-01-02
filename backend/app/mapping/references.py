"""What an Informatica expression refers to. This finds names; it does not check syntax or types."""

from __future__ import annotations

import re

_NOISE = re.compile(r"'(?:[^']|'')*'|--[^\n]*|//[^\n]*|/\*.*?\*/", re.DOTALL)
_NAME = re.compile(r"(?<![\w$#.:])([A-Za-z_][\w$#]*)\b(?!\s*\()")
_PARAM = re.compile(r"\$\$?[A-Za-z_]\w*")
_CALL = re.compile(r":(LKP|SP|EXT)\.([A-Za-z_][\w$#]*)", re.IGNORECASE)
# Words of the language that are not ports.
BUILT_IN = frozenset(
    "AND OR NOT NULL TRUE FALSE SYSDATE SYSTIMESTAMP SESSSTARTTIME WORKFLOWSTARTTIME PROC_RESULT SPOUTPUT "
    "DD_INSERT DD_UPDATE DD_DELETE DD_REJECT TC_CONTINUE_TRANSACTION TC_COMMIT_BEFORE TC_COMMIT_AFTER "
    "TC_ROLLBACK_BEFORE TC_ROLLBACK_AFTER".split())


def strip(expression: str) -> str:
    """The expression without string literals and comments."""
    return _NOISE.sub(" ", expression)


def names(expression: str) -> list[str]:
    """Names used as values: ports, or something that should have been one."""
    return list(dict.fromkeys(n for n in _NAME.findall(_CALL.sub(" ", strip(expression))) if n.upper() not in BUILT_IN))


def parameters(text: str) -> list[str]:
    """$$ and $ names. String literals are included: SQL and file names use parameters inside them."""
    return list(dict.fromkeys(_PARAM.findall(text)))


def called(expression: str) -> list[str]:
    """Transformations called from the expression (:LKP.name, :SP.name)."""
    return list(dict.fromkeys(n for _, n in _CALL.findall(strip(expression))))
