# AGENTS.md

## Documentation folders

An old design document can describe a state that is not true now. These principles help an agent find the current state quickly and understand it correctly. They give the intent, not a procedure: use your judgment for each case.

- `docs/design/` tells what is intended, and why.
  - Architecture that is not fully implemented.
  - Design principles of work that is implemented.
- `docs/implementation/` tells what exists now.
  - Architecture that is implemented.
  - Term definitions.
  - The command manual for agents that use the CLI.
- `docs/ideas/` keeps ideas that have no design. Do not implement from it; an idea enters `docs/design/` only after an owner decision.

When you read, use each folder for its purpose. When you write, keep each folder true to its purpose.

## Console UI

- Every `/account/*`, `/settings/*`, `/admin/*`, and `/laboratory/*` page, and `/support/bundles` and `/support/pipeline`, must render inside `src/claire/api/templates/console_shell.html`.
- Build server HTML with `src/claire/api/accounts_routes/console_ui.py`. Build client HTML with `ClaireConsoleUI` (`src/bible/static/js/console_ui.js`). Style console elements with `src/bible/static/css/console_ui.css`.
- Mount client-rendered panels inside `.console-host` (`console_host`) and render top-level `.console-subcard` elements directly without nested cards.
- Use native `input[type="checkbox"][switch]` toggles and `.pref-btn` / `.pref-btn-accent` / `.pref-btn-danger` buttons. Do not add ad-hoc card, switch, button, inline fake-card, or `var(--error)` styles.
- `tests/test_console_ui_contract.py` and `e2e/console_ui_consistency.spec.js` enforce these rules.

## Extraction paths

- A change to the extraction schema or the extraction store changes the reference for both the API path and the agent client path, and must keep `tests/test_extraction_path_parity.py` passing.

## API and MCP parity

- New or changed public `/api/v1/*` capabilities MUST evaluate MCP parity (`src/claire/api/mcp_tools.py::_MCP_TOOL_SPECS`) against the inclusion and exclusion policy in `docs/PRINCIPLES.md` (`B5`) and `docs/implementation/API_AND_MCP_GUIDE.md`: deterministic `readonly` and `write` knowledge, graph, contribution, and extraction capabilities mirror across both surfaces unless excluded by `CT4`, the `owner`/`admin`-only boundary, the WebUI BFF or Mastodon API boundary, or the server-LLM prohibition.
- Changes to shared query, extraction, bridge, or worldview contracts MUST keep `tests/test_extraction_path_parity.py`, `tests/test_tbox_api_mcp_queries.py`, `tests/test_cross_layer_api_mcp.py`, and `tests/test_worldview_api_mcp.py` passing.
- Any change to `src/claire/api/mcp_tools.py::_MCP_TOOL_SPECS` MUST update `src/claire/api/v1/openapi.py::MCP_DESCRIPTION`, regenerate `docs/implementation/openapi.yaml`, and synchronize `docs/implementation/API_AND_MCP_GUIDE.md` and `docs/implementation/API_HTTP_CONTRACT.md`.
