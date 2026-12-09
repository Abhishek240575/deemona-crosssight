"""OpenID Connect sign-in (authorization code flow with PKCE), provider-agnostic.

Two kinds of provider:
  * the platform provider, configured with CROSSSIGHT_OIDC_* environment variables, and
  * each tenant's own provider (Okta, Microsoft Entra ID, any OIDC provider), stored in
    `tenant_sso` and chosen by the user's e-mail domain (see app/security/sso.py).
On the first SSO sign-in the provider's subject is linked to the account; afterwards the account is
matched by that subject. Users are only created on sign-in when a tenant turns on auto-provisioning
and the user is in a group mapped to a role."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from ..config import get_settings

_TIMEOUT = httpx.Timeout(15.0, connect=10.0)
# Tests replace this with an httpx.MockTransport.
transport: httpx.BaseTransport | None = None
_discovery_cache: dict[str, tuple[float, dict[str, Any]]] = {}


class OIDCError(Exception):
    pass


@dataclass(frozen=True)
class Provider:
    key: str  # "platform" or the tenant_sso id
    issuer: str
    client_id: str
    client_secret: str
    scopes: str
    redirect_uri: str


def platform_provider() -> Provider:
    s = get_settings()
    return Provider("platform", s.oidc_issuer, s.oidc_client_id, s.oidc_client_secret, s.oidc_scopes, s.oidc_redirect_uri)


def _client() -> httpx.Client:
    return httpx.Client(timeout=_TIMEOUT, transport=transport)


def discovery(p: Provider) -> dict[str, Any]:
    issuer = p.issuer.rstrip("/")
    cached = _discovery_cache.get(issuer)
    if cached and cached[0] > time.time():
        return cached[1]
    with _client() as http:
        r = http.get(f"{issuer}/.well-known/openid-configuration")
    if r.status_code != 200:
        raise OIDCError(f"Could not read the SSO provider's configuration (HTTP {r.status_code}).")
    doc = r.json()
    if doc.get("issuer", "").rstrip("/") != issuer:
        # Entra's multi-tenant endpoints ("common", "organizations") publish a templated issuer;
        # only a single-tenant issuer can be verified.
        raise OIDCError(f"The provider reports issuer {doc.get('issuer')!r}, not {issuer!r}. Use the exact issuer URL.")
    _discovery_cache[issuer] = (time.time() + 3600, doc)
    return doc


def new_flow() -> dict[str, str]:
    verifier = secrets.token_urlsafe(48)
    return {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24), "verifier": verifier}


def authorization_url(p: Provider, flow: dict[str, str]) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(flow["verifier"].encode()).digest()).rstrip(b"=").decode()
    params = {
        "response_type": "code",
        "client_id": p.client_id,
        "redirect_uri": p.redirect_uri,
        "scope": p.scopes,
        "state": flow["state"],
        "nonce": flow["nonce"],
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{discovery(p)['authorization_endpoint']}?{urlencode(params)}"


def exchange_code(p: Provider, code: str, flow: dict[str, str]) -> dict[str, Any]:
    """Swap the code for tokens and return the verified ID-token claims."""
    doc = discovery(p)
    with _client() as http:
        r = http.post(
            doc["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": p.redirect_uri,
                "code_verifier": flow["verifier"],
            },
            auth=(p.client_id, p.client_secret),
            headers={"Accept": "application/json"},
        )
        if r.status_code != 200:
            raise OIDCError(f"The SSO provider refused the sign-in code (HTTP {r.status_code}).")
        id_token = r.json().get("id_token")
        if not id_token:
            raise OIDCError("The SSO provider returned no ID token.")
        jwks = http.get(doc["jwks_uri"])
    if jwks.status_code != 200:
        raise OIDCError("Could not read the SSO provider's signing keys.")
    try:
        kid = jwt.get_unverified_header(id_token).get("kid")
        keys = jwt.PyJWKSet.from_dict(jwks.json()).keys
        key = next((k for k in keys if kid is None or k.key_id == kid), None)
        if key is None:
            raise OIDCError("The ID token is signed with an unknown key.")
        claims = jwt.decode(
            id_token,
            key=key.key,
            algorithms=["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"],
            audience=p.client_id,
            issuer=doc["issuer"],
            options={"require": ["exp", "iat", "sub"]},
            leeway=60,
        )
    except jwt.PyJWTError as exc:
        raise OIDCError(f"The ID token is not valid: {exc}") from exc
    if claims.get("nonce") != flow["nonce"]:
        raise OIDCError("The ID token does not belong to this sign-in (nonce mismatch).")
    return claims


def email_from_claims(claims: dict[str, Any]) -> str | None:
    email = claims.get("email") or claims.get("preferred_username") or claims.get("upn")
    if not email or "@" not in email:
        return None
    if claims.get("email_verified") is False:
        return None
    return email.strip().lower()


def groups_from_claims(claims: dict[str, Any], claim: str) -> list[str] | None:
    """The user's groups (or app roles) from the ID token. None when Microsoft Entra ID left them
    out because the user is in too many groups (the "overage" case): they would have to be read
    from Microsoft Graph, which CrossSight does not call."""
    names = claims.get("_claim_names") or {}
    if claim in names or claims.get("hasgroups"):
        return None
    value = claims.get(claim)
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value if v is not None]
