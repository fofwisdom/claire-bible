# Rauthy v0.37.2 Benchmark Configuration

This directory contains configuration templates for Rauthy `v0.37.2` (`ghcr.io/sebadob/rauthy:0.37.2`) with embedded Hiqlite (SQLite, no PostgreSQL).

## Key Settings Tested

- `access.rfc_8252_enable = true`: Permits any dynamic loopback port for ephemeral/CIMD clients (RFC 8252 Section 7.3).
- `ephemeral_clients.enable = true`: Enables URL-based Client ID Metadata Document (CIMD) lookups.
- `ephemeral_clients.ignore_unknown_auth_flows = true`: Strips unsupported `grant_types` entries from remote CIMD JSON documents instead of rejecting the client.
- `ephemeral_clients.allowed_resources`: Sets the RFC 8707 `resource` indicator allow-list for ephemeral clients that do not declare resources.
- `access.client_credentials_map_sub = true`: Maps `sub` to `client_id` for `client_credentials` tokens so RFC 9068 `sub` validation succeeds.
- `ephemeral_clients.danger_allow_private_addresses` and `http_client.danger_unencrypted`: Required only for local tests against `CimdFixtureServer` on loopback/Docker-bridge HTTP addresses.

## Production HTTPS vs Local Test Difference (CIMD SSRF Guard)

Rauthy `v0.37.2` enforces a strict SSRF guard (`GuardedFetcher`) for ephemeral/CIMD metadata fetches:

- **Production default (`danger_allow_private_addresses = false`, `danger_unencrypted = false`)**: Rejects `http://` URLs, loopback/private/link-local IP literals, and DNS names that resolve to private addresses (such as `127.0.0.1`, `localhost`, or `host.docker.internal`). Probing `CimdFixtureServer` with the default flags fails at authorization time with HTTP `400` (`cannot fetch ephemeral client document`). Only public `https://` CIMD endpoints (such as Claude.ai and ChatGPT) are fetched.
- **Local benchmark override (`danger_allow_private_addresses = true`, `danger_unencrypted = true`)**: Enables testing against the local `CimdFixtureServer` without public internet calls (`PRINCIPLES.md` A2, B4).
