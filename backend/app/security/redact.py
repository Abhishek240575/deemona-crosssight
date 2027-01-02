"""Removes credentials from text before it leaves CrossSight for the Claude API.

Applied to every request in app/analysis/client.py, so no feature can forget it. The stored log and
what users see are not changed. Only credential values are replaced, never the words around them, so the
evidence still reads the same: `password=Tiger1` becomes `password=[REDACTED]`.

Pattern matching cannot recognise every secret (for example a password quoted in free text with no label).
It is a safeguard, not a guarantee."""

from __future__ import annotations

import re
from typing import Any

MASK = "[REDACTED]"

# A key whose name says it holds a credential, e.g. password, DB_PWD, $$SRC_PASSWORD, client_secret, api-key.
# Bare "token" is left out on purpose: parsers report "unexpected token: SELECT", which is evidence.
_KEY = (r"[\w.$-]*(?:password|passwd|passphrase|passwort|pwd|secret|api[_-]?key|access[_-]?key|account[_-]?key|private[_-]?key|"
        r"(?:access|auth|refresh|bearer|session|security|sas|id)[_-]?token|(?:ic|infa)[_-]?session[_-]?id)[\w$]*")

_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL), MASK),
    (re.compile(r"\b((?:proxy-)?authorization[\"']?\s*[:=]\s*[\"']?(?:bearer|basic|digest|token)\s+)[^\s\"',;]+", re.IGNORECASE), rf"\1{MASK}"),
    (re.compile(r"\b(bearer\s+)[A-Za-z0-9._~+/-]{16,}=*", re.IGNORECASE), rf"\1{MASK}"),
    # key = "quoted value", also JSON ("password": "x") and escaped JSON (\"password\": \"x\")
    (re.compile(rf"({_KEY}\\?[\"']?\s*(?:=>|[:=])\s*)(\\?[\"'])(?!\[REDACTED\])(?:(?!\2).)+(\2)", re.IGNORECASE), rf"\1\2{MASK}\3"),
    (re.compile(rf"({_KEY}\s*(?:=>|[:=])?\s*)\[(?!REDACTED\])[^\]\n]+\]", re.IGNORECASE), rf"\1{MASK}"),  # password=[x]
    (re.compile(rf"({_KEY}\\?[\"']?\s*(?:=>|[:=])\s*)(?![\[\"'\\])[^\s;,&\"'<>)\]}}]+", re.IGNORECASE), rf"\1{MASK}"),
    (re.compile(rf"(<({_KEY})>)[^<]+(</\2>)", re.IGNORECASE), rf"\1{MASK}\3"),
    # scheme://user:password@host and Oracle user/password@tns after a connect word
    (re.compile(r"([a-z][a-z0-9+.-]*://[^\s:/@]+:)[^\s@/]+(@)", re.IGNORECASE), rf"\1{MASK}\2"),
    (re.compile(r"(\b(?:sqlplus|sqlldr|connect|userid\s*=|jdbc:oracle:(?:thin|oci):)\s*(?:-\w+\s+)*[\w$#]+/)[^\s@]+(@)", re.IGNORECASE), rf"\1{MASK}\2"),
    # pmcmd / pmrep ... -p password
    (re.compile(r"(\b(?:pmcmd|pmrep|infacmd)\b[^\n]*?\s-(?:p|pd|password)\s+)[^\s]+", re.IGNORECASE), rf"\1{MASK}"),
    # Keys recognisable by their own shape
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), MASK),
    (re.compile(r"\b(?:sk-ant-|cs_ing_|gh[pousr]_|github_pat_|xox[abprs]-|re_)[A-Za-z0-9_-]{16,}"), MASK),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), MASK),
    (re.compile(r"([?&](?:sig|signature|x-amz-signature)=)[^\s&\"']+", re.IGNORECASE), rf"\1{MASK}"),
]


def redact(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def redact_content(value: Any) -> Any:
    """Redact every string in a message's content. Thinking blocks are signed by the API and must go back
    unchanged; they were written from text that was already redacted."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_content(v) for v in value]
    if isinstance(value, dict):
        if value.get("type") in ("thinking", "redacted_thinking"):
            return value
        return {k: v if k in ("type", "id", "tool_use_id", "role") else redact_content(v) for k, v in value.items()}
    return value
