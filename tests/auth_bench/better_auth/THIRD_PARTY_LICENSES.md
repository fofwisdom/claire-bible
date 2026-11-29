# Third-Party Licenses

The Better Auth benchmark sidecar uses npm packages cached during image build. License files for all cached npm dependencies are collected under `/app/licenses` inside the container image.

Core packages pinned in `deno.json` and `deno.lock`:

- `better-auth@1.7.28`: MIT
- `@better-auth/oauth-provider@1.7.28`: MIT
- `@better-auth/mcp@1.7.28`: MIT
- `@better-auth/cimd@1.7.28`: MIT
- `@better-auth/agent-auth@0.6.2`: MIT (draft/experimental package, Agent Auth Protocol `v1.0-draft`)
