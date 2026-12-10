"""The password rule, in one place: at least `password_min_length` (default 12) characters, with
at least one letter, one number and one symbol. The browser shows the same rules as a live
checklist, but only this check decides."""

from __future__ import annotations

from ..config import get_settings

MAX_LENGTH = 256


def password_problems(password: str) -> list[str]:
    """Human-readable list of rules the password breaks; empty when it is acceptable."""
    n = get_settings().password_min_length
    problems = []
    if len(password) < n:
        problems.append(f"at least {n} characters")
    if len(password) > MAX_LENGTH:
        problems.append(f"at most {MAX_LENGTH} characters")
    if not any(c.isalpha() for c in password):
        problems.append("at least one letter")
    if not any(c.isdigit() for c in password):
        problems.append("at least one number")
    if not any(not c.isalnum() and not c.isspace() for c in password):
        problems.append("at least one symbol, such as ! @ # $ %")
    return problems


def policy_message(problems: list[str]) -> str:
    return "The password needs " + ", ".join(problems) + "."
