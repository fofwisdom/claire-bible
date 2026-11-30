"""OIDC and GitHub OAuth authentication helper module.

This module provides OpenID Connect (OIDC) client tools and a GitHub OAuth adapter.
It supports PKCE parameter generation and validation, JWK key conversion, signature verification, token exchange, and ID token validation.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import math
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils
import httpx

from ..accounts.rauthy_ops import rewrite_backchannel_url
from ..store.auth_db import IdpProviderMeta

log = logging.getLogger("claire.api.oidc")


class OidcError(Exception):
    """Base exception for all OIDC errors."""


class OidcDiscoveryError(OidcError):
    """Exception raised when discovery or JWKS retrieval fails."""


class OidcTokenError(OidcError):
    """Exception raised when token exchange fails. `code` is a short machine code of the cause (for example `network`, `http_503`, `invalid_client`)."""

    def __init__(self, message: str, *, code: str = "token_error") -> None:
        super().__init__(message)
        self.code = code


class OidcInvalidGrantError(OidcTokenError):
    """The IdP refused a stored grant: the refresh token is not valid now (`invalid_grant`), or GitHub answered 401 for the access token. The IdP does not accept the person now, or the grant was revoked."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="invalid_grant")


class OidcVerificationError(OidcError):
    """Exception raised when token verification or claim validation fails."""


class OidcUnsupportedAlgorithmError(OidcVerificationError):
    """The ID token uses a signature algorithm that Claire does not accept. `alg` holds the algorithm name of the token header."""

    def __init__(self, alg: Any) -> None:
        super().__init__(f"Unsupported algorithm '{alg}' in ID token header")
        self.alg = str(alg)


@dataclass(frozen=True, slots=True)
class ExternalIdentity:
    """External identity information obtained from an IdP."""

    iss: str
    sub: str
    email: str | None = None
    email_verified: bool = False
    display_name: str | None = None
    # The session ID of the IdP (`sid` claim), when the ID token has it.
    sid: str | None = None
    # The time of the authentication at the IdP (`auth_time` claim, seconds), when the ID token has it.
    auth_time: float | None = None
    # All claims of the verified ID token. Empty for GitHub, which has no ID token.
    claims: dict[str, Any] = field(default_factory=dict, compare=False)


# The event key of a logout token (OpenID Connect Back-Channel Logout 1.0 Section 2.4).
BACKCHANNEL_LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
# The shortest time between two forced reads of the JWKS of one IdP entry.
JWKS_FORCED_REFRESH_INTERVAL = 60.0
# A logout token is valid when its `iat` is not more than this time from the time of this server, plus the leeway.
LOGOUT_TOKEN_IAT_WINDOW = 300.0
LOGOUT_TOKEN_LEEWAY = 60.0


@dataclass(frozen=True, slots=True)
class LogoutClaims:
    """The claims of a verified logout token. One of `sid` and `sub` is present."""

    iss: str
    sub: str | None
    sid: str | None
    jti: str
    iat: float
    exp: float | None


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a random PKCE verifier and its S256 code challenge."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def verify_pkce(code_verifier: str, code_challenge: str) -> bool:
    """Verify that a code verifier matches the S256 code challenge."""
    if not code_verifier or not code_challenge:
        return False
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return hmac.compare_digest(computed, code_challenge)


def _base64url_decode(data: str) -> bytes:
    """Decode an unpadded base64url string into bytes."""
    clean = data.rstrip("=")
    padding_needed = (4 - len(clean) % 4) % 4
    return base64.urlsafe_b64decode((clean + ("=" * padding_needed)).encode("ascii"))


def jwk_to_public_key(jwk: dict[str, Any]) -> rsa.RSAPublicKey | ec.EllipticCurvePublicKey:
    """Convert an RSA or EC JWK dictionary to a cryptography public key."""
    kty = jwk.get("kty")
    if kty == "RSA":
        n_raw = jwk.get("n")
        e_raw = jwk.get("e")
        if not n_raw or not e_raw:
            raise OidcVerificationError("RSA JWK is missing required 'n' or 'e' parameters")
        n = int.from_bytes(_base64url_decode(str(n_raw)), byteorder="big")
        e = int.from_bytes(_base64url_decode(str(e_raw)), byteorder="big")
        return rsa.RSAPublicNumbers(e=e, n=n).public_key()
    elif kty == "EC":
        crv = jwk.get("crv")
        if crv != "P-256":
            raise OidcVerificationError(f"Unsupported EC curve '{crv}', only 'P-256' is supported")
        x_raw = jwk.get("x")
        y_raw = jwk.get("y")
        if not x_raw or not y_raw:
            raise OidcVerificationError("EC JWK is missing required 'x' or 'y' parameters")
        x = int.from_bytes(_base64url_decode(str(x_raw)), byteorder="big")
        y = int.from_bytes(_base64url_decode(str(y_raw)), byteorder="big")
        return ec.EllipticCurvePublicNumbers(x=x, y=y, curve=ec.SECP256R1()).public_key()
    else:
        raise OidcVerificationError(f"Unsupported key type '{kty}'")


def verify_signature(
    signing_input: bytes,
    signature_bytes: bytes,
    alg: str,
    key: rsa.RSAPublicKey | ec.EllipticCurvePublicKey | dict[str, Any],
) -> None:
    """Verify a cryptographic signature using an RSA or EC public key."""
    try:
        pub_key = jwk_to_public_key(key) if isinstance(key, dict) else key
        if alg == "RS256":
            if not isinstance(pub_key, rsa.RSAPublicKey):
                raise OidcVerificationError("RS256 algorithm requires an RSA public key")
            pub_key.verify(signature_bytes, signing_input, padding.PKCS1v15(), hashes.SHA256())
        elif alg == "ES256":
            if not isinstance(pub_key, ec.EllipticCurvePublicKey):
                raise OidcVerificationError("ES256 algorithm requires an EC public key")
            if len(signature_bytes) == 64:
                r = int.from_bytes(signature_bytes[:32], byteorder="big")
                s = int.from_bytes(signature_bytes[32:], byteorder="big")
                der_sig = utils.encode_dss_signature(r, s)
            else:
                der_sig = signature_bytes
            pub_key.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
        else:
            raise OidcVerificationError(f"Unsupported signing algorithm '{alg}'")
    except (InvalidSignature, ValueError) as err:
        raise OidcVerificationError(f"Signature verification failed: {err}") from err


def _safe_url_for_log(url: str) -> str:
    """Return scheme, host, and path without query, fragment, or userinfo for OIDC error logs."""
    parts = urlparse(str(url))
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port is not None else host
    return f"{parts.scheme}://{netloc}{parts.path}" if parts.scheme else parts.path


class OidcClient:
    """OpenID Connect client for authorization, token exchange, and token verification."""

    def __init__(
        self,
        provider: IdpProviderMeta,
        client_secret: str,
        http_client: httpx.AsyncClient | None = None,
        internal_base_url: str | None = None,
    ) -> None:
        self.provider = provider
        self.client_secret = client_secret or provider.client_secret or ""
        self._http_client = http_client
        self._internal_base_url = (internal_base_url or "").strip().rstrip("/") or None
        self._discovery_doc: dict[str, Any] | None = None
        self._discovery_expires_at: float = 0.0
        self._jwks: dict[str, Any] | None = None
        self._jwks_expires_at: float = 0.0
        self._jwks_forced_at: float = 0.0

    def _backchannel_url(self, url: str) -> str:
        return rewrite_backchannel_url(url, public_issuer=self.provider.issuer, internal_base_url=self._internal_base_url)

    async def _get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
        """Execute an HTTP GET request using the configured client or a transient client."""
        target_url = self._backchannel_url(url)
        if self._http_client is not None:
            return await self._http_client.get(target_url, headers=headers)
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await client.get(target_url, headers=headers)

    async def _post(
        self,
        url: str,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Execute an HTTP POST request using the configured client or a transient client."""
        target_url = self._backchannel_url(url)
        if self._http_client is not None:
            return await self._http_client.post(target_url, data=data, headers=headers)
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await client.post(target_url, data=data, headers=headers)

    async def get_discovery_doc(self) -> dict[str, Any]:
        """Fetch and cache the OpenID provider configuration document."""
        now = time.time()
        if self._discovery_doc is not None and now < self._discovery_expires_at:
            return self._discovery_doc

        issuer = self.provider.issuer.rstrip("/")
        if not issuer:
            raise OidcDiscoveryError("Provider issuer URL is empty")
        discovery_url = f"{issuer}/.well-known/openid-configuration"

        try:
            resp = await self._get(discovery_url, headers={"Accept": "application/json"})
            if resp.status_code != 200:
                raise OidcDiscoveryError(f"Discovery endpoint returned status {resp.status_code}: {resp.text}")
            data = resp.json()
            if not isinstance(data, dict):
                raise OidcDiscoveryError("Discovery document is not a JSON object")
        except httpx.HTTPError as err:
            target = _safe_url_for_log(self._backchannel_url(discovery_url))
            raise OidcDiscoveryError(f"HTTP error while fetching discovery document ({target}): {err}") from err
        except Exception as err:
            if isinstance(err, OidcDiscoveryError):
                raise
            raise OidcDiscoveryError(f"Failed to read discovery document: {err}") from err

        # OpenID Connect Discovery 1.0 Section 4.3: the issuer of the document must be the issuer that Claire asked (finding XF10). Claire ignores a `/` at the end, as it does for the `iss` claim.
        doc_issuer = data.get("issuer")
        if not isinstance(doc_issuer, str) or doc_issuer.rstrip("/") != issuer:
            raise OidcDiscoveryError(f"Discovery issuer mismatch: configured '{issuer}', document has '{doc_issuer}'")

        self._discovery_doc = data
        self._discovery_expires_at = now + 86400.0
        return self._discovery_doc

    async def get_jwks(self, force_refresh: bool = False) -> dict[str, Any]:
        """Fetch and cache the JSON Web Key Set (JWKS)."""
        now = time.time()
        if not force_refresh and self._jwks is not None and now < self._jwks_expires_at:
            return self._jwks
        # A forced refresh (a token with a key ID that is not in the cache) reads the JWKS at most one time in `JWKS_FORCED_REFRESH_INTERVAL`: a public route that gets tokens with random key IDs cannot make Claire flood the IdP.
        if force_refresh and self._jwks is not None and now - self._jwks_forced_at < JWKS_FORCED_REFRESH_INTERVAL:
            return self._jwks
        if force_refresh:
            self._jwks_forced_at = now

        discovery = await self.get_discovery_doc()
        jwks_uri = discovery.get("jwks_uri")
        if not jwks_uri:
            raise OidcDiscoveryError("Discovery document does not contain 'jwks_uri'")

        try:
            resp = await self._get(str(jwks_uri), headers={"Accept": "application/json"})
            if resp.status_code != 200:
                raise OidcDiscoveryError(f"JWKS endpoint returned status {resp.status_code}: {resp.text}")
            jwks_data = resp.json()
            if not isinstance(jwks_data, dict) or "keys" not in jwks_data:
                raise OidcDiscoveryError("JWKS response is not a valid JSON object with 'keys'")
        except httpx.HTTPError as err:
            target = _safe_url_for_log(self._backchannel_url(str(jwks_uri)))
            raise OidcDiscoveryError(f"HTTP error while fetching JWKS ({target}): {err}") from err
        except Exception as err:
            if isinstance(err, OidcDiscoveryError):
                raise
            raise OidcDiscoveryError(f"Failed to read JWKS: {err}") from err

        self._jwks = jwks_data
        self._jwks_expires_at = now + 3600.0
        return self._jwks

    async def create_authorization_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        nonce: str,
        code_challenge: str,
        extra_params: dict[str, str] | None = None,
    ) -> str:
        """Build the authorization URL with query parameters. `extra_params` adds request parameters such as `prompt` and `max_age`."""
        discovery = await self.get_discovery_doc()
        auth_endpoint = discovery.get("authorization_endpoint")
        if not auth_endpoint:
            raise OidcDiscoveryError("Discovery document does not contain 'authorization_endpoint'")

        scopes = " ".join(self.provider.scopes) if self.provider.scopes else "openid profile email"
        params: dict[str, str] = {
            "response_type": "code",
            "client_id": self.provider.client_id,
            "redirect_uri": redirect_uri,
            "scope": scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        if self.provider.hosted_domain:
            params["hd"] = self.provider.hosted_domain
        if extra_params:
            reserved = set(params) & set(extra_params)
            if reserved:
                raise ValueError(f"extra_params cannot replace protocol parameters: {sorted(reserved)}")
            params.update(extra_params)

        url_parts = urlparse(str(auth_endpoint))
        merged_query = parse_qsl(url_parts.query) + list(params.items())
        return urlunparse(url_parts._replace(query=urlencode(merged_query)))

    async def exchange_code(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        """Exchange an authorization code for tokens at the token endpoint."""
        discovery = await self.get_discovery_doc()
        token_endpoint = discovery.get("token_endpoint")
        if not token_endpoint:
            raise OidcDiscoveryError("Discovery document does not contain 'token_endpoint'")

        payload = {
            "grant_type": "authorization_code",
            "client_id": self.provider.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }

        try:
            resp = await self._post(str(token_endpoint), data=payload, headers=headers)
            if resp.status_code != 200:
                raise OidcTokenError(f"Token endpoint returned status {resp.status_code}: {resp.text}")
            data = resp.json()
            if not isinstance(data, dict):
                raise OidcTokenError("Token endpoint returned non-dict JSON response")
            return data
        except httpx.HTTPError as err:
            target = _safe_url_for_log(self._backchannel_url(str(token_endpoint)))
            raise OidcTokenError(f"HTTP error during token exchange ({target}): {err}") from err
        except Exception as err:
            if isinstance(err, OidcTokenError):
                raise
            raise OidcTokenError(f"Failed to parse token response: {err}") from err

    async def refresh(self, refresh_token: str) -> dict[str, Any]:
        """Use a refresh token at the token endpoint and return the token response (status check of an account at the IdP, completion design XA13).

        `OidcInvalidGrantError`: the IdP answered `invalid_grant`. `OidcTokenError` with a `code`, or `OidcDiscoveryError`: another failure (network, HTTP 5xx, `invalid_client`), which tells nothing about the person.
        """
        discovery = await self.get_discovery_doc()
        token_endpoint = discovery.get("token_endpoint")
        if not token_endpoint:
            raise OidcDiscoveryError("Discovery document does not contain 'token_endpoint'")
        payload = {"grant_type": "refresh_token", "client_id": self.provider.client_id, "client_secret": self.client_secret, "refresh_token": refresh_token}
        try:
            resp = await self._post(str(token_endpoint), data=payload, headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"})
        except httpx.TimeoutException as err:
            raise OidcTokenError(f"Timeout during the refresh: {err}", code="timeout") from err
        except httpx.HTTPError as err:
            raise OidcTokenError(f"HTTP error during the refresh: {err}", code="network") from err
        try:
            data = resp.json()
        except ValueError:
            data = None
        if resp.status_code == 200 and isinstance(data, dict):
            return data
        error = data.get("error") if isinstance(data, dict) else None
        normalized_error = error.lower() if isinstance(error, str) else ""
        message_text = str(data.get("message") or "").lower() if isinstance(data, dict) else ""
        if (
            (resp.status_code in (400, 401) and normalized_error == "invalid_grant")
            or (resp.status_code == 401 and normalized_error == "disabled")
            or (resp.status_code == 404 and normalized_error == "notfound" and "user" in message_text)
        ):
            raise OidcInvalidGrantError(f"The IdP refused the refresh token ({error})")
        code = error if isinstance(error, str) and error.isascii() and error.replace("_", "").isalnum() and len(error) <= 40 else f"http_{resp.status_code}"
        raise OidcTokenError(f"Token endpoint returned status {resp.status_code} for the refresh", code=code)

    async def _verified_jws_payload(self, id_token: str) -> dict[str, Any]:
        """Check the signature of a signed token (ID token or logout token) with the JWKS of the IdP and return its payload. Only RS256 and ES256 are valid."""
        parts = id_token.split(".")
        if len(parts) != 3:
            raise OidcVerificationError("ID token must have three segments separated by dots")

        header_b64, payload_b64, signature_b64 = parts

        try:
            header_bytes = _base64url_decode(header_b64)
            header = json.loads(header_bytes.decode("utf-8"))
            payload_bytes = _base64url_decode(payload_b64)
            payload = json.loads(payload_bytes.decode("utf-8"))
            signature_bytes = _base64url_decode(signature_b64)
        except Exception as err:
            raise OidcVerificationError(f"Failed to decode ID token segments: {err}") from err
        if not isinstance(header, dict) or not isinstance(payload, dict):
            raise OidcVerificationError("ID token header and payload must be JSON objects")

        alg = header.get("alg")
        if alg not in ("RS256", "ES256"):
            raise OidcUnsupportedAlgorithmError(alg)

        kid = header.get("kid")

        def _key_objects(jwks_doc: dict[str, Any]) -> list[dict[str, Any]]:
            raw_keys = jwks_doc.get("keys", [])
            return [k for k in raw_keys if isinstance(k, dict)] if isinstance(raw_keys, list) else []

        jwks = await self.get_jwks(force_refresh=False)
        keys = _key_objects(jwks)

        target_key: dict[str, Any] | None = None
        if kid is not None:
            for k in keys:
                if k.get("kid") == kid:
                    target_key = k
                    break
            if target_key is None:
                # Force refresh JWKS once on missing kid
                jwks = await self.get_jwks(force_refresh=True)
                for k in _key_objects(jwks):
                    if k.get("kid") == kid:
                        target_key = k
                        break
                if target_key is None:
                    raise OidcVerificationError(f"Key with kid '{kid}' not found in provider JWKS")
        else:
            expected_kty = "RSA" if alg == "RS256" else "EC"
            matching = [k for k in keys if k.get("kty") == expected_kty]
            if len(matching) == 1:
                target_key = matching[0]
            elif not matching:
                jwks = await self.get_jwks(force_refresh=True)
                matching = [k for k in _key_objects(jwks) if k.get("kty") == expected_kty]
                if len(matching) == 1:
                    target_key = matching[0]
                elif not matching:
                    raise OidcVerificationError(f"No JWK key with kty='{expected_kty}' found in JWKS")
                else:
                    raise OidcVerificationError("Multiple keys match algorithm and token has no 'kid'")
            else:
                raise OidcVerificationError("Multiple keys match algorithm and token has no 'kid'")

        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        verify_signature(signing_input, signature_bytes, alg, target_key)
        return payload

    async def get_end_session_endpoint(self) -> str | None:
        """The `end_session_endpoint` of the discovery document (RP-initiated logout), or None when the IdP has none."""
        endpoint = (await self.get_discovery_doc()).get("end_session_endpoint")
        return endpoint if isinstance(endpoint, str) and endpoint else None

    async def verify_logout_token(self, logout_token: str) -> LogoutClaims:
        """Check a logout token (OpenID Connect Back-Channel Logout 1.0 Section 2.6) and return its claims.

        The checks: signature with the JWKS of the IdP (RS256 or ES256); `iss` equals the issuer; `aud` contains the client ID; `iat` is present and not more than 5 minutes in the future or the past, with a 60-second leeway; `exp`, when present, is not in the past; `events` has the key of the back-channel logout event; no `nonce`; `sid` or `sub` is present; `jti` is present. The caller does the replay check of `jti`.
        """
        payload = await self._verified_jws_payload(logout_token)

        iss = payload.get("iss")
        if not isinstance(iss, str) or iss.rstrip("/") != self.provider.issuer.rstrip("/"):
            raise OidcVerificationError("Logout token: issuer mismatch")
        aud = payload.get("aud")
        if not (aud == self.provider.client_id or (isinstance(aud, list) and self.provider.client_id in aud)):
            raise OidcVerificationError("Logout token: audience mismatch")
        now = time.time()
        iat = payload.get("iat")
        if not isinstance(iat, (int, float)) or isinstance(iat, bool) or not math.isfinite(iat) or abs(now - iat) > LOGOUT_TOKEN_IAT_WINDOW + LOGOUT_TOKEN_LEEWAY:
            raise OidcVerificationError("Logout token: 'iat' is missing or too far from the time of this server")
        exp = payload.get("exp")
        if exp is not None and (not isinstance(exp, (int, float)) or isinstance(exp, bool) or not math.isfinite(exp) or exp + LOGOUT_TOKEN_LEEWAY < now):
            raise OidcVerificationError("Logout token: expired")
        events = payload.get("events")
        if not isinstance(events, dict) or BACKCHANNEL_LOGOUT_EVENT not in events:
            raise OidcVerificationError("Logout token: no back-channel logout event")
        if "nonce" in payload:
            raise OidcVerificationError("Logout token: 'nonce' is not permitted")
        sub = payload.get("sub")
        sid = payload.get("sid")
        sub = sub if isinstance(sub, str) and sub else None
        sid = sid if isinstance(sid, str) and sid else None
        if sub is None and sid is None:
            raise OidcVerificationError("Logout token: no 'sid' and no 'sub'")
        jti = payload.get("jti")
        if not isinstance(jti, str) or not jti:
            raise OidcVerificationError("Logout token: no 'jti'")
        return LogoutClaims(iss=iss, sub=sub, sid=sid, jti=jti, iat=float(iat), exp=float(exp) if exp is not None else None)

    async def verify_id_token(self, id_token: str, *, expected_nonce: str) -> ExternalIdentity:
        """Verify an ID token signature, validate standard claims, and return the identity."""
        payload = await self._verified_jws_payload(id_token)

        iss = payload.get("iss")
        if not iss or str(iss).rstrip("/") != self.provider.issuer.rstrip("/"):
            raise OidcVerificationError(f"Issuer mismatch: expected '{self.provider.issuer}', got '{iss}'")

        aud = payload.get("aud")
        if isinstance(aud, str):
            if aud != self.provider.client_id:
                raise OidcVerificationError(f"Audience mismatch: expected '{self.provider.client_id}', got '{aud}'")
        elif isinstance(aud, list):
            if self.provider.client_id not in aud:
                raise OidcVerificationError(f"Audience mismatch: expected '{self.provider.client_id}' in {aud}")
        else:
            raise OidcVerificationError("Missing or invalid 'aud' claim in ID token")

        azp = payload.get("azp")
        if azp is not None and azp != self.provider.client_id:
            raise OidcVerificationError(f"Authorized party mismatch: expected '{self.provider.client_id}', got '{azp}'")

        now = time.time()
        exp = payload.get("exp")
        if exp is None or not isinstance(exp, (int, float)):
            raise OidcVerificationError("Missing or invalid 'exp' claim in ID token")
        if exp + 60.0 < now:
            raise OidcVerificationError("ID token has expired")

        iat = payload.get("iat")
        if iat is None or not isinstance(iat, (int, float)):
            raise OidcVerificationError("Missing or invalid 'iat' claim in ID token")
        if iat - 60.0 > now:
            raise OidcVerificationError("ID token issued in the future")

        nonce = payload.get("nonce")
        if nonce != expected_nonce:
            raise OidcVerificationError(f"Nonce mismatch: expected '{expected_nonce}', got '{nonce}'")

        if self.provider.hosted_domain:
            hd = payload.get("hd")
            if hd != self.provider.hosted_domain:
                raise OidcVerificationError(f"Hosted domain mismatch: expected '{self.provider.hosted_domain}', got '{hd}'")

        if self.provider.tenant_id:
            tid = payload.get("tid")
            if tid != self.provider.tenant_id:
                raise OidcVerificationError(f"Tenant ID mismatch: expected '{self.provider.tenant_id}', got '{tid}'")

        sub = payload.get("sub")
        if not sub:
            raise OidcVerificationError("Missing 'sub' claim in ID token")

        email = payload.get("email")
        # Only the JSON boolean `true` is a verified email (finding XF9): the string "false" is not.
        email_verified = payload.get("email_verified") is True
        display_name = payload.get("name") or payload.get("preferred_username")
        sid = payload.get("sid")
        auth_time = payload.get("auth_time")

        return ExternalIdentity(
            iss=str(iss),
            sub=str(sub),
            email=str(email) if email is not None else None,
            email_verified=email_verified,
            display_name=str(display_name) if display_name is not None else None,
            sid=sid if isinstance(sid, str) and sid else None,
            auth_time=float(auth_time) if isinstance(auth_time, (int, float)) and not isinstance(auth_time, bool) else None,
            claims=dict(payload),
        )


class GitHubAdapter:
    """OAuth 2.0 adapter for GitHub identity provider."""

    def __init__(
        self,
        provider: IdpProviderMeta,
        client_secret: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.provider = provider
        self.client_secret = client_secret or provider.client_secret or ""
        self._http_client = http_client
        # The access token of the last code exchange of this adapter object (one object serves one request). The status check of an account created through GitHub uses it (XA13).
        self.access_token: str | None = None

    async def check_access_token(self, access_token: str) -> None:
        """Ask GitHub if a stored access token is valid now (status check, XA13). `OidcInvalidGrantError`: GitHub answered 401. `OidcTokenError` with a `code`: another failure, which tells nothing about the person."""
        try:
            resp = await self._get("https://api.github.com/user", headers={"Authorization": f"Bearer {access_token}", "Accept": "application/vnd.github+json"})
        except httpx.TimeoutException as err:
            raise OidcTokenError(f"Timeout during the GitHub token check: {err}", code="timeout") from err
        except httpx.HTTPError as err:
            raise OidcTokenError(f"HTTP error during the GitHub token check: {err}", code="network") from err
        if resp.status_code == 401:
            raise OidcInvalidGrantError("GitHub refused the access token (401)")
        if resp.status_code != 200:
            raise OidcTokenError(f"GitHub user endpoint returned status {resp.status_code}", code=f"http_{resp.status_code}")

    async def _get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
        """Execute an HTTP GET request."""
        if self._http_client is not None:
            return await self._http_client.get(url, headers=headers)
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await client.get(url, headers=headers)

    async def _post(
        self,
        url: str,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Execute an HTTP POST request."""
        if self._http_client is not None:
            return await self._http_client.post(url, data=data, headers=headers)
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await client.post(url, data=data, headers=headers)

    def create_authorization_url(self, *, redirect_uri: str, state: str) -> str:
        """Return GitHub authorization URL with required scopes."""
        params = {
            "client_id": self.provider.client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": "read:user user:email",
        }
        return f"https://github.com/login/oauth/authorize?{urlencode(params)}"

    async def exchange_code_and_get_identity(self, *, code: str, redirect_uri: str) -> ExternalIdentity:
        """Exchange code for an access token and retrieve GitHub user identity."""
        token_url = "https://github.com/login/oauth/access_token"
        payload = {
            "client_id": self.provider.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        }
        headers = {"Accept": "application/json"}

        try:
            token_resp = await self._post(token_url, data=payload, headers=headers)
            if token_resp.status_code != 200:
                raise OidcTokenError(f"GitHub token endpoint returned status {token_resp.status_code}: {token_resp.text}")
            token_data = token_resp.json()
            if not isinstance(token_data, dict):
                raise OidcTokenError("GitHub token response is not a valid JSON object")
            if "error" in token_data:
                err_code = token_data.get("error", "unknown_error")
                err_desc = token_data.get("error_description")
                detail = f"{err_code}: {err_desc}" if err_desc else str(err_code)
                raise OidcTokenError(f"GitHub token exchange returned error: {detail}")
            access_token = token_data.get("access_token")
            if not access_token:
                raise OidcTokenError("GitHub access token missing in token response")
            self.access_token = str(access_token)
        except httpx.HTTPError as err:
            raise OidcTokenError(f"HTTP error during GitHub token exchange: {err}") from err
        except Exception as err:
            if isinstance(err, OidcTokenError):
                raise
            raise OidcTokenError(f"Failed to parse GitHub token response: {err}") from err

        api_headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
        }

        try:
            user_resp = await self._get("https://api.github.com/user", headers=api_headers)
            if user_resp.status_code != 200:
                raise OidcTokenError(f"GitHub user endpoint returned status {user_resp.status_code}: {user_resp.text}")
            user_data = user_resp.json()
            if not isinstance(user_data, dict) or "id" not in user_data:
                raise OidcVerificationError("GitHub user data missing required 'id' attribute")
            sub = str(user_data["id"])
            display_name = user_data.get("name") or user_data.get("login")
        except httpx.HTTPError as err:
            raise OidcTokenError(f"HTTP error while retrieving GitHub user data: {err}") from err
        except Exception as err:
            if isinstance(err, (OidcTokenError, OidcVerificationError)):
                raise
            raise OidcVerificationError(f"Failed to read GitHub user data: {err}") from err

        email: str | None = None
        email_verified = False

        try:
            emails_resp = await self._get("https://api.github.com/user/emails", headers=api_headers)
            if emails_resp.status_code == 200:
                emails_list = emails_resp.json()
                if isinstance(emails_list, list):
                    primary_verified = next((e for e in emails_list if isinstance(e, dict) and e.get("primary") is True and e.get("verified") is True), None)
                    if primary_verified is not None:
                        email = primary_verified.get("email")
                        email_verified = True
                    else:
                        any_verified = next((e for e in emails_list if isinstance(e, dict) and e.get("verified") is True), None)
                        if any_verified is not None:
                            email = any_verified.get("email")
                            email_verified = True
                        else:
                            primary_any = next((e for e in emails_list if isinstance(e, dict) and e.get("primary") is True), None)
                            if primary_any is not None:
                                email = primary_any.get("email")
                                email_verified = bool(primary_any.get("verified", False))
        except Exception as err:
            log.warning("Could not fetch emails for GitHub user %s: %s", sub, err)

        if not email:
            email = user_data.get("email")
            email_verified = False

        return ExternalIdentity(
            iss="https://github.com",
            sub=sub,
            email=str(email) if email is not None else None,
            email_verified=email_verified,
            display_name=str(display_name) if display_name is not None else None,
        )


__all__ = [
    "ExternalIdentity",
    "GitHubAdapter",
    "IdpProviderMeta",
    "LogoutClaims",
    "OidcClient",
    "OidcDiscoveryError",
    "OidcError",
    "OidcInvalidGrantError",
    "OidcTokenError",
    "OidcUnsupportedAlgorithmError",
    "OidcVerificationError",
    "generate_pkce_pair",
    "jwk_to_public_key",
    "verify_pkce",
    "verify_signature",
]
