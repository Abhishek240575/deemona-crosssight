"""Outbound webhooks for remediation (Slack, Microsoft Teams, or a generic JSON endpoint such as a
ServiceNow or Jira inbound webhook).

The URL is customer-supplied, so it is checked before every call: https only, no credentials in
the URL, and the host must resolve only to public addresses (no loopback, private, link-local or
cloud metadata ranges). Redirects are not followed."""

from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urlparse

import httpx

_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
# Tests replace these.
transport: httpx.BaseTransport | None = None
resolver = socket.getaddrinfo


class WebhookError(Exception):
    pass


def check_url(url: str) -> str:
    u = urlparse(url.strip())
    if u.scheme != "https" or not u.hostname:
        raise WebhookError("Webhook URLs must start with https://.")
    if u.username or u.password:
        raise WebhookError("Put credentials in the webhook path or token, not in user:password@ form.")
    try:
        infos = resolver(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise WebhookError(f"Cannot resolve {u.hostname}.") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            raise WebhookError(f"{u.hostname} resolves to a private or reserved address; only public endpoints are allowed.")
    return url.strip()


def payload(fmt: str, title: str, lines: list[str], link: str | None, data: dict[str, Any]) -> dict[str, Any]:
    text = "\n".join([f"*{title}*" if fmt == "slack" else title, *lines, *([link] if link else [])])
    if fmt == "slack":
        return {"text": text}
    if fmt == "teams":
        return {"type": "message", "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {"type": "AdaptiveCard", "version": "1.4", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                        "body": [{"type": "TextBlock", "text": title, "weight": "Bolder", "wrap": True},
                                 *[{"type": "TextBlock", "text": ln, "wrap": True} for ln in lines]],
                        "actions": [{"type": "Action.OpenUrl", "title": "Open in CrossSight", "url": link}] if link else []},
        }]}
    return {"title": title, "text": "\n".join(lines), "link": link, **data}


def post(url: str, body: dict[str, Any]) -> dict[str, Any]:
    url = check_url(url)
    try:
        with httpx.Client(timeout=_TIMEOUT, transport=transport, follow_redirects=False) as http:
            r = http.post(url, json=body)
    except httpx.HTTPError as exc:
        raise WebhookError(f"Could not deliver the webhook: {exc.__class__.__name__}.") from exc
    snippet = r.text[:300]
    if not 200 <= r.status_code < 300:
        raise WebhookError(f"The webhook endpoint answered HTTP {r.status_code}: {snippet}")
    out: dict[str, Any] = {"http_status": r.status_code}
    try:
        j = r.json()
        if isinstance(j, dict):
            result = j.get("result") if isinstance(j.get("result"), dict) else {}
            ref = j.get("number") or j.get("key") or j.get("id") or result.get("number")
            if ref:
                out["external_reference"] = str(ref)[:100]  # e.g. a ServiceNow or Jira ticket number
    except ValueError:
        pass
    return out
