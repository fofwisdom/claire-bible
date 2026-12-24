# AGENTS.md

## Documentation folders

An old design document can describe a state that is not true now. These principles help an agent find the current state quickly and understand it correctly. They give the intent, not a procedure: use your judgment for each case.

- `docs/design/` tells what is intended, and why.
  - Architecture that is not fully implemented.
  - Design principles of work that is implemented.
- `docs/implementation/` tells what exists now.
  - Architecture that is implemented.
  - Term definitions.
  - The command manual for agents that use the CLI (`docs/implementation/COMMANDS.md`).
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

## CLI and execution surfaces

Follow `docs/PRINCIPLES.md` `C1`, `C3`, and `C5` for every CLI command you run or recommend:

- Deployed hosts do not have `claire` on `PATH`. Never give or run bare `claire <cmd>` for a deployed host.
- Use `./cb-manuscript <cmd>` for host lifecycle and container operations (`init`, `install`, `update`, `preflight`, `health`, `status`, `logs`, `backup`, `restore`, `up`, `down`, `restart`).
- Use `./cb-manuscript app <cmd>` for one-off application operations on a deployed host (for example `./cb-manuscript app doctor --heal`, `./cb-manuscript app audit --heal`, `./cb-manuscript app recover-run`, `./cb-manuscript app replay-failed`, `./cb-manuscript app queue status`, `./cb-manuscript app health`, `./cb-manuscript app tbox-reconcile --migrate-legacy --dry-run`).
- Guarded maintenance commands blocked by `ops/cb_manuscript.py::_app_guard_reason` (`tbox-reconcile --apply`, `recanonicalize --apply`, `reextract`) require `--advanced` right after `app`: `./cb-manuscript app --advanced tbox-reconcile --migrate-legacy --apply`.
- Schema migrations run automatically during `./cb-manuscript update` (or `./cb-manuscript install`). Never tell an operator to run `claire migrate` or `./cb-manuscript app migrate`.
- Use `uv run claire <cmd>` (or `.venv/bin/python -m claire_bible.cli <cmd>`) only for local checkout development and tests.
- Never invent commands (`repair`, `clean-inbox`, `./cb-manuscript purge`, `./cb-manuscript recover-run`). Check `docs/implementation/COMMANDS.md` and `ops/cb_manuscript.py::APP_ONE_OFF_COMMANDS` before you run or recommend any CLI command.
