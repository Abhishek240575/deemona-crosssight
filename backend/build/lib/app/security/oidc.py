"""OpenID Connect sign-in (authorization code flow with PKCE), provider-agnostic.

Works with any standard provider (Microsoft Entra ID, Google Workspace, Okta, Auth0,
Keycloak...). Users are not created on first SSO sign-in: an administrator adds them first
(by e-mail) and picks their role and tenant. On the first SSO sign-in the provider's subject
is linked to the account; afterwards the account is matched by that subject."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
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


def _client() -> httpx.Client:
    return httpx.Client(timeout=_TIMEOUT, transport=transport)


def discovery() -> dict[str, Any]:
    issuer = get_settings().oidc_issuer.rstrip("/")
    cached = _discovery_cache.get(issuer)
    if cached and cached[0] > time.time():
        return cached[1]
    with _client() as http:
        r = http.get(f"{issuer}/.well-known/openid-configuration")
    if r.status_code != 200:
        raise OIDCError(f"Could not read the SSO provider's configuration (HTTP {r.status_code}).")
    doc = r.json()
    _discovery_cache[issuer] = (time.time() + 3600, doc)
    return doc


def new_flow() -> dict[str, str]:
    verifier = secrets.token_urlsafe(48)
    return {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24), "verifier": verifier}


def authorization_url(flow: dict[str, str]) -> str:
    s = get_settings()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(flow["verifier"].encode()).digest()).rstrip(b"=").decode()
    params = {
        "response_type": "code",
        "client_id": s.oidc_client_id,
        "redirect_uri": s.oidc_redirect_uri,
        "scope": s.oidc_scopes,
        "state": flow["state"],
        "nonce": flow["nonce"],
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{discovery()['authorization_endpoint']}?{urlencode(params)}"


def exchange_code(code: str, flow: dict[str, str]) -> dict[str, Any]:
    """Swap the code for tokens and return the verified ID-token claims."""
    s = get_settings()
    doc = discovery()
    with _client() as http:
        r = http.post(
            doc["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": s.oidc_redirect_uri,
                "code_verifier": flow["verifier"],
            },
            auth=(s.oidc_client_id, s.oidc_client_secret),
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
            audience=s.oidc_client_id,
            issuer=doc.get("issuer", s.oidc_issuer),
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
