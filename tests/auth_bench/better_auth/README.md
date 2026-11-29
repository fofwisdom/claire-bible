# Better Auth Benchmark Sidecar

This directory contains the local Better Auth sidecar for the Claire authentication benchmark.

## Runtime Choice

- The container uses `denoland/deno:2.9.8`, matching `sidecar/fedify/Dockerfile`.
- Storage uses Deno's `node:sqlite` (`DatabaseSync`) with WAL mode and `getMigrations()` from `better-auth/db/migration`. No external database server or native C++ `better-sqlite3` build is required.
- Note on `deno.lock` and UID/GID: `docker-compose.yml` starts the container with `CB_AUTH_BENCH_UID:CB_AUTH_BENCH_GID` so the process can write to the host-owned mode `0700` `/data` mount.

## Enabled Plugins and Version Status

- `better-auth@1.7.28` (`jwt`, `admin`, `emailAndPassword`)
- `@better-auth/mcp@1.7.28` (wraps `@better-auth/oauth-provider@1.7.28` with RFC 9728 Protected Resource Metadata and RFC 8707 `resource` binding)
- `@better-auth/cimd@1.7.28` with `fetchClientMetadataResource` from `@better-auth/cimd/node` and `metadataProfile: "mcp-2026-07-28"`
- `@better-auth/agent-auth@0.6.2`: optional draft plugin (`v1.0-draft`, pre-1.0, peer-dependency warning `better-call@1.3.2` vs `~1.4.5`) included to probe `/api/auth/agent-configuration`

## CIMD SSRF Guard Behavior

`@better-auth/cimd` enforces `https:` and `isPublicRoutableHost()` in `validateClientIdUrl()` before calling `fetchClientMetadataResource`. Local loopback or private-network HTTP/HTTPS CIMD URLs (`http://127.0.0.1:...`, `http://host.docker.internal:...`, `https://127.0.0.1:...`) are rejected unless served on a public HTTPS host. Benchmark tests record the real server error without bypassing this guard.
