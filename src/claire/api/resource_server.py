"""Pure OAuth 2.1 Resource Server JWT/JWKS verifier (RFC 9068, RFC 8707, RFC 8693)."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

from ..accounts.rauthy_ops import rewrite_backchannel_url
from .oidc import (
    JWKS_FORCED_REFRESH_INTERVAL,
    OidcVerificationError,
    _base64url_decode,
    verify_signature,
)

SUPPORTED_BEARER_ALGS = frozenset({"RS256", "ES256", "EdDSA"})
ALLOWED_AT_JWT_TYPS = frozenset({"at+jwt", "application/at+jwt"})
DEFAULT_CLOCK_SKEW_SECONDS = 30.0
DISCOVERY_CACHE_TTL_SECONDS = 86400.0
JWKS_CACHE_TTL_SECONDS = 3600.0


class ResourceTokenError(Exception):
    """Structured HTTP challenge error raised when a Bearer JWT fails validation."""

    def __init__(
        self,
        error: str,
        description: str,
        *,
        status_code: int = 401,
        required_scope: str | None = None,
    ) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status_code = status_code
        self.required_scope = required_scope


@dataclass(frozen=True, slots=True)
class VerifiedBearerToken:
    """Validated claims extracted from a Resource Server Bearer access token."""

    iss: str
    sub: str | None
    client_id: str
    requested_scope: Literal["readonly", "write"]
    scopes: frozenset[str]
    actor_id: str | None = None
    display_name: str | None = None


def validate_oauth_url(raw: str, *, environment: Literal["development", "production"], label: str) -> str:
    """Validate an OAuth endpoint or issuer URL while permitting an explicit path prefix."""
    cleaned = str(raw or "").strip()
    if not cleaned:
        raise ValueError(f"{label} must not be empty")
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid {label}: {raw!r}") from exc
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"{label} must use http or https")
    if environment == "production" and parsed.scheme != "https":
        raise ValueError(f"{label} must use https in production")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{label} must not contain URL userinfo")
    if parsed.query or parsed.fragment:
        raise ValueError(f"{label} must not contain query or fragment")
    if not parsed.hostname:
        raise ValueError(f"{label} must include a hostname")
    if port is not None and port < 1:
        raise ValueError(f"{label} port must be in 1-65535")
    return cleaned.rstrip("/")


def _verify_jwk_signature(signing_input: bytes, signature_bytes: bytes, alg: str, key_dict: dict[str, Any]) -> None:
    if alg == "EdDSA":
        if key_dict.get("kty") != "OKP" or key_dict.get("crv") != "Ed25519":
            raise ResourceTokenError("invalid_token", "EdDSA token requires OKP Ed25519 JWK")
        x_raw = key_dict.get("x")
        if not x_raw:
            raise ResourceTokenError("invalid_token", "OKP JWK is missing public key parameter 'x'")
        try:
            pub_bytes = _base64url_decode(str(x_raw))
            pub_key = ed25519.Ed25519PublicKey.from_public_bytes(pub_bytes)
            pub_key.verify(signature_bytes, signing_input)
        except (InvalidSignature, ValueError) as exc:
            raise ResourceTokenError("invalid_token", f"Bearer token signature failed: {exc}") from exc
        return

    try:
        verify_signature(signing_input, signature_bytes, alg, key_dict)
    except OidcVerificationError as exc:
        raise ResourceTokenError("invalid_token", f"Bearer token signature failed: {exc}") from exc


def _extract_scopes(claims: dict[str, Any]) -> frozenset[str]:
    scopes: set[str] = set()
    raw_scope = claims.get("scope")
    if isinstance(raw_scope, str):
        scopes.update(part.strip() for part in raw_scope.split() if part.strip())
    elif isinstance(raw_scope, list):
        scopes.update(str(part).strip() for part in raw_scope if isinstance(part, str) and part.strip())
    raw_scp = claims.get("scp")
    if isinstance(raw_scp, list):
        scopes.update(str(part).strip() for part in raw_scp if isinstance(part, str) and part.strip())
    return frozenset(scopes)


def _audience_matches(raw_aud: Any, expected: frozenset[str]) -> bool:
    if isinstance(raw_aud, str):
        return raw_aud.rstrip("/") in expected
    if isinstance(raw_aud, list):
        return any(isinstance(item, str) and item.rstrip("/") in expected for item in raw_aud)
    return False


class ResourceServerVerifier:
    """Asynchronous JWKS-backed JWT access token verifier for Claire's Resource Server boundary."""

    def __init__(
        self,
        *,
        issuer: str,
        expected_audiences: Iterable[str],
        environment: Literal["development", "production"] = "production",
        jwks_uri: str = "",
        require_at_jwt_typ: bool = True,
        http_client: httpx.AsyncClient | None = None,
        internal_base_url: str | None = None,
    ) -> None:
        self.issuer = validate_oauth_url(issuer, environment=environment, label="oauth_issuer")
        self.environment: Literal["development", "production"] = environment
        self.jwks_uri = validate_oauth_url(jwks_uri, environment=environment, label="oauth_jwks_uri") if jwks_uri.strip() else ""
        self.expected_audiences = frozenset(str(aud).strip().rstrip("/") for aud in expected_audiences if str(aud).strip())
        if not self.expected_audiences:
            raise ValueError("expected_audiences must not be empty")
        self.require_at_jwt_typ = bool(require_at_jwt_typ)
        self._http_client = http_client
        self._internal_base_url = (internal_base_url or "").strip().rstrip("/") or None
        self._discovery_doc: dict[str, Any] | None = None
        self._discovery_expires_at: float = 0.0
        self._jwks_doc: dict[str, Any] | None = None
        self._jwks_expires_at: float = 0.0
        self._jwks_forced_at: float = 0.0
        self._lock: asyncio.Lock | None = None

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def _http_get(self, url: str) -> httpx.Response:
        target_url = rewrite_backchannel_url(url, public_issuer=self.issuer, internal_base_url=self._internal_base_url)
        if self._http_client is not None:
            return await self._http_client.get(target_url, headers={"Accept": "application/json"})
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            return await client.get(target_url, headers={"Accept": "application/json"})

    async def get_discovery_doc(self) -> dict[str, Any]:
        """Fetch and validate OIDC/OAuth authorization server metadata to resolve `jwks_uri`."""
        now = time.time()
        if self._discovery_doc is not None and now < self._discovery_expires_at:
            return self._discovery_doc
        async with self._get_lock():
            now = time.time()
            if self._discovery_doc is not None and now < self._discovery_expires_at:
                return self._discovery_doc
            candidates = (
                f"{self.issuer}/.well-known/openid-configuration",
                f"{self.issuer}/.well-known/oauth-authorization-server",
            )
            data: dict[str, Any] | None = None
            last_error = "discovery failed"
            for idx, url in enumerate(candidates):
                try:
                    resp = await self._http_get(url)
                except httpx.HTTPError as exc:
                    raise ResourceTokenError("invalid_token", f"Authorization server discovery failed: {exc}") from exc
                if resp.status_code == 404 and idx == 0:
                    last_error = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code != 200:
                    raise ResourceTokenError("invalid_token", f"Discovery endpoint returned status {resp.status_code}")
                try:
                    parsed = resp.json()
                except Exception as exc:
                    raise ResourceTokenError("invalid_token", "Discovery response is not valid JSON") from exc
                if not isinstance(parsed, dict):
                    raise ResourceTokenError("invalid_token", "Discovery document must be a JSON object")
                data = parsed
                break
            if data is None:
                raise ResourceTokenError("invalid_token", f"Authorization server discovery unavailable ({last_error})")
            doc_issuer = data.get("issuer")
            if not isinstance(doc_issuer, str) or doc_issuer.rstrip("/") != self.issuer:
                raise ResourceTokenError("invalid_token", "Authorization server discovery issuer mismatch")
            self._discovery_doc = data
            self._discovery_expires_at = time.time() + DISCOVERY_CACHE_TTL_SECONDS
            return data

    async def get_jwks(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Fetch and cache the JSON Web Key Set (JWKS)."""
        now = time.time()
        if not force_refresh and self._jwks_doc is not None and now < self._jwks_expires_at:
            return self._jwks_doc
        if force_refresh and self._jwks_doc is not None and now - self._jwks_forced_at < JWKS_FORCED_REFRESH_INTERVAL:
            return self._jwks_doc

        jwks_uri = self.jwks_uri
        if not jwks_uri:
            discovery = await self.get_discovery_doc()
            raw_uri = discovery.get("jwks_uri")
            if not isinstance(raw_uri, str) or not raw_uri.strip():
                raise ResourceTokenError("invalid_token", "Discovery document has no jwks_uri")
            try:
                jwks_uri = validate_oauth_url(raw_uri, environment=self.environment, label="jwks_uri")
            except ValueError as exc:
                raise ResourceTokenError("invalid_token", f"Unsafe discovery jwks_uri: {exc}") from exc

        async with self._get_lock():
            now = time.time()
            if not force_refresh and self._jwks_doc is not None and now < self._jwks_expires_at:
                return self._jwks_doc
            if force_refresh and self._jwks_doc is not None and now - self._jwks_forced_at < JWKS_FORCED_REFRESH_INTERVAL:
                return self._jwks_doc
            if force_refresh:
                self._jwks_forced_at = now

            try:
                resp = await self._http_get(jwks_uri)
            except httpx.HTTPError as exc:
                raise ResourceTokenError("invalid_token", f"JWKS retrieval failed: {exc}") from exc
            if resp.status_code != 200:
                raise ResourceTokenError("invalid_token", f"JWKS endpoint returned status {resp.status_code}")
            try:
                jwks_data = resp.json()
            except Exception as exc:
                raise ResourceTokenError("invalid_token", "JWKS response is not valid JSON") from exc
            if not isinstance(jwks_data, dict) or not isinstance(jwks_data.get("keys"), list):
                raise ResourceTokenError("invalid_token", "JWKS response must contain a 'keys' list")
            self._jwks_doc = jwks_data
            self._jwks_expires_at = time.time() + JWKS_CACHE_TTL_SECONDS
            return jwks_data

    async def _resolve_signing_key(self, *, kid: str | None, alg: str) -> dict[str, Any]:
        expected_kty = {"RS256": "RSA", "ES256": "EC", "EdDSA": "OKP"}[alg]

        def _pick_key(jwks_doc: dict[str, Any]) -> dict[str, Any] | None:
            raw_keys = [k for k in jwks_doc.get("keys", []) if isinstance(k, dict)]
            if kid is not None:
                for key in raw_keys:
                    if key.get("kid") == kid:
                        return key
                return None
            matching = [key for key in raw_keys if key.get("kty") == expected_kty]
            if len(matching) == 1:
                return matching[0]
            if len(matching) > 1:
                raise ResourceTokenError("invalid_token", "Multiple matching JWKs exist and token has no 'kid'")
            return None

        jwks = await self.get_jwks(force_refresh=False)
        selected = _pick_key(jwks)
        if selected is None:
            jwks = await self.get_jwks(force_refresh=True)
            selected = _pick_key(jwks)
        if selected is None:
            raise ResourceTokenError("invalid_token", "No matching signing key found in JWKS")
        return selected

    async def verify_access_token(self, token: str, *, now: float | None = None) -> VerifiedBearerToken:
        """Verify JWT signature, RFC 9068 `at+jwt` header, `iss`/`aud`/`exp`/`nbf`, `sub`/`client_id`, `act`, and scope."""
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise ResourceTokenError("invalid_token", "Malformed Bearer JWT")
        header_b64, payload_b64, sig_b64 = parts
        try:
            header = json.loads(_base64url_decode(header_b64).decode("utf-8"))
            claims = json.loads(_base64url_decode(payload_b64).decode("utf-8"))
            signature_bytes = _base64url_decode(sig_b64)
        except Exception as exc:
            raise ResourceTokenError("invalid_token", f"Failed to decode Bearer JWT: {exc}") from exc
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise ResourceTokenError("invalid_token", "Bearer JWT header and payload must be JSON objects")

        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in SUPPORTED_BEARER_ALGS:
            raise ResourceTokenError("invalid_token", f"Unsupported Bearer JWT algorithm '{alg}'")

        if self.require_at_jwt_typ:
            raw_typ = header.get("typ")
            if not isinstance(raw_typ, str) or raw_typ.strip().lower() not in ALLOWED_AT_JWT_TYPS:
                raise ResourceTokenError("invalid_token", "Bearer JWT typ must be 'at+jwt'")

        raw_kid = header.get("kid")
        kid = raw_kid if isinstance(raw_kid, str) and raw_kid else None
        key_dict = await self._resolve_signing_key(kid=kid, alg=alg)
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        _verify_jwk_signature(signing_input, signature_bytes, alg, key_dict)

        iss = claims.get("iss")
        if not isinstance(iss, str) or iss.rstrip("/") != self.issuer:
            raise ResourceTokenError("invalid_token", "Bearer token issuer mismatch")

        if not _audience_matches(claims.get("aud"), self.expected_audiences):
            raise ResourceTokenError("invalid_token", "Bearer token audience mismatch")

        current_time = time.time() if now is None else float(now)
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or isinstance(exp, bool) or not math.isfinite(exp) or float(exp) + DEFAULT_CLOCK_SKEW_SECONDS < current_time:
            raise ResourceTokenError("invalid_token", "Bearer token is expired or missing 'exp'")

        nbf = claims.get("nbf")
        if nbf is not None:
            if not isinstance(nbf, (int, float)) or isinstance(nbf, bool) or not math.isfinite(nbf) or float(nbf) - DEFAULT_CLOCK_SKEW_SECONDS > current_time:
                raise ResourceTokenError("invalid_token", "Bearer token is not valid yet")

        raw_sub = claims.get("sub")
        sub = raw_sub.strip() if isinstance(raw_sub, str) and raw_sub.strip() else None

        raw_client_id = claims.get("azp") if isinstance(claims.get("azp"), str) and str(claims.get("azp")).strip() else claims.get("client_id")
        client_id = raw_client_id.strip() if isinstance(raw_client_id, str) and raw_client_id.strip() else ""
        if not client_id:
            raise ResourceTokenError("invalid_token", "Bearer token missing 'azp' or 'client_id'")

        actor_id: str | None = None
        act = claims.get("act")
        if isinstance(act, dict):
            raw_act_sub = act.get("sub")
            if isinstance(raw_act_sub, str) and raw_act_sub.strip():
                actor_id = raw_act_sub.strip()

        raw_name = claims.get("client_name")
        display_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None

        scopes = _extract_scopes(claims)
        if "write" in scopes:
            requested_scope: Literal["readonly", "write"] = "write"
        elif "readonly" in scopes:
            requested_scope = "readonly"
        else:
            raise ResourceTokenError(
                "insufficient_scope",
                "Token lacks required 'readonly' or 'write' scope",
                status_code=403,
                required_scope="readonly",
            )

        return VerifiedBearerToken(
            iss=iss.rstrip("/"),
            sub=sub,
            client_id=client_id,
            requested_scope=requested_scope,
            scopes=scopes,
            actor_id=actor_id,
            display_name=display_name,
        )
