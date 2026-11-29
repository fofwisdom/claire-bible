"""Local HTTP and optional self-signed HTTPS CIMD metadata fixture server (zero public calls)."""

from __future__ import annotations

import datetime
import ipaddress
import json
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from tests.auth_bench.common import container_url, free_port, write_private_file


def generate_self_signed_cert(cert_dir: Path | None = None) -> tuple[Path, Path]:
    """Generate an ephemeral self-signed TLS certificate and private key for local CIMD tests."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "claire-auth-bench-cimd.local")])
    now = datetime.datetime.now(datetime.UTC)
    san = x509.SubjectAlternativeName(
        [
            x509.DNSName("localhost"),
            x509.DNSName("host.docker.internal"),
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(san, critical=False)
        .sign(private_key, hashes.SHA256())
    )
    target_dir = cert_dir if cert_dir is not None else Path(tempfile.mkdtemp(prefix="cimd-tls-"))
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    key_pem = private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode("ascii")
    cert_path = write_private_file(target_dir / "cimd-cert.pem", cert_pem, mode=0o600)
    key_path = write_private_file(target_dir / "cimd-key.pem", key_pem, mode=0o600)
    return cert_path, key_path


def build_cimd_metadata(
    *,
    client_id: str,
    client_name: str,
    redirect_uris: tuple[str, ...],
    grant_types: tuple[str, ...] = ("authorization_code", "refresh_token"),
    response_types: tuple[str, ...] = ("code",),
    scope: str = "openid profile email readonly write",
    token_endpoint_auth_method: str = "none",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an OAuth Client ID Metadata Document (CIMD) payload."""
    doc: dict[str, Any] = {
        "client_id": client_id,
        "client_name": client_name,
        "redirect_uris": list(redirect_uris),
        "grant_types": list(grant_types),
        "response_types": list(response_types),
        "token_endpoint_auth_method": token_endpoint_auth_method,
        "scope": scope,
        "code_challenge_methods_supported": ["S256"],
    }
    if extra:
        doc.update(extra)
    return doc


class CimdFixtureServer:
    """Local HTTP or HTTPS server serving Claude.ai and ChatGPT CIMD metadata fixtures."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        use_tls: bool = False,
        cert_dir: Path | None = None,
        extra_redirect_uris: tuple[str, ...] = (),
    ) -> None:
        self.host = host
        self.port = port if port > 0 else free_port()
        self.use_tls = use_tls
        self.scheme = "https" if use_tls else "http"
        self.extra_redirect_uris = tuple(extra_redirect_uris)
        self.cert_path: Path | None = None
        self.key_path: Path | None = None
        if use_tls:
            self.cert_path, self.key_path = generate_self_signed_cert(cert_dir)
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        """Return the base URL on the configured host and port."""
        return f"{self.scheme}://{self.host}:{self.port}"

    @property
    def claude_url(self) -> str:
        """Return the local Claude.ai CIMD metadata URL."""
        return f"{self.base_url}/claude.json"

    @property
    def chatgpt_url(self) -> str:
        """Return the local ChatGPT CIMD metadata URL."""
        return f"{self.base_url}/chatgpt.json"

    @property
    def chatgpt_unknown_grant_url(self) -> str:
        """Return the ChatGPT-style CIMD metadata URL with an unknown grant_type."""
        return f"{self.base_url}/chatgpt-unknown-grant.json"

    def container_url_for(self, path: str) -> str:
        """Return the container-reachable CIMD metadata URL via host.docker.internal."""
        clean_path = path if path.startswith("/") else f"/{path}"
        return container_url(f"{self.base_url}{clean_path}")

    def add_redirect_uri(self, uri: str) -> None:
        """Append a redirect URI to the served CIMD documents."""
        if uri and uri not in self.extra_redirect_uris:
            self.extra_redirect_uris = (*self.extra_redirect_uris, uri)

    def _redirect_uris(self, origin: str) -> tuple[str, ...]:
        defaults = (
            f"http://127.0.0.1:{self.port}/callback",
            f"http://localhost:{self.port}/callback",
            f"{origin}/callback",
        )
        merged: list[str] = []
        for uri in (*self.extra_redirect_uris, *defaults):
            if uri not in merged:
                merged.append(uri)
        return tuple(merged)

    def metadata_for_path(self, path: str, *, origin: str | None = None) -> dict[str, Any] | None:
        """Build the CIMD document for a fixture path."""
        resolved_origin = (origin or self.base_url).rstrip("/")
        redirects = self._redirect_uris(resolved_origin)
        client_id = f"{resolved_origin}{path}"
        if path == "/claude.json":
            return build_cimd_metadata(
                client_id=client_id,
                client_name="Claude",
                redirect_uris=redirects,
                grant_types=("authorization_code", "refresh_token"),
                scope="openid profile email readonly write",
                extra={"software_id": "claude-ai-bench", "client_uri": resolved_origin},
            )
        if path == "/chatgpt.json":
            return build_cimd_metadata(
                client_id=client_id,
                client_name="ChatGPT",
                redirect_uris=redirects,
                grant_types=("authorization_code", "refresh_token"),
                scope="openid profile email readonly write",
                extra={"software_id": "chatgpt-bench", "client_uri": resolved_origin},
            )
        if path == "/chatgpt-unknown-grant.json":
            return build_cimd_metadata(
                client_id=client_id,
                client_name="ChatGPT (Unknown Grant Fixture)",
                redirect_uris=redirects,
                grant_types=("authorization_code", "refresh_token", "urn:example:oauth:grant-type:unknown-flow"),
                scope="openid profile email readonly write",
                extra={"software_id": "chatgpt-unknown-grant-bench", "client_uri": resolved_origin},
            )
        return None

    def start(self) -> CimdFixtureServer:
        """Start the local CIMD HTTP or HTTPS fixture listener."""
        if self._server is not None:
            return self
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return None

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                host_header = self.headers.get("Host") or f"{fixture.host}:{fixture.port}"
                origin = f"{fixture.scheme}://{host_header}"
                doc = fixture.metadata_for_path(path, origin=origin)
                fixture.requests.append({"method": "GET", "path": path, "host": host_header, "found": doc is not None})
                if doc is None:
                    body = json.dumps({"error": "not_found"}).encode("utf-8")
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = json.dumps(doc).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer((self.host, self.port), Handler)
        if self.use_tls:
            assert self.cert_path is not None and self.key_path is not None
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
        self._server = server
        self.port = server.server_address[1]
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        """Stop the local CIMD fixture listener."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> CimdFixtureServer:
        return self.start()

    def __exit__(self, *args: object) -> None:
        self.stop()
