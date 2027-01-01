"""Build, determinism, security, and MCP contract tests for scripts/build_agent_marketplace.py."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
import subprocess
from pathlib import Path
import re
import shutil
import tarfile
import zipfile

import pytest

from scripts import build_agent_marketplace as builder

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_CLIENTS_DIR = REPO_ROOT / "agent_plugins"
MCP_TOOLS_FILE = REPO_ROOT / "src" / "claire" / "api" / "mcp_tools.py"


def _copy_source_tree(dst: Path) -> Path:
    target = dst / "agent_plugins"
    shutil.copytree(AGENT_CLIENTS_DIR, target)
    for path in target.rglob("*"):
        if path.is_file():
            os.chmod(path, 0o644)
        elif path.is_dir():
            os.chmod(path, 0o755)
    return target


def test_marketplace_cli_build_outputs_and_determinism(tmp_path: Path) -> None:
    out_a = tmp_path / "run_a"
    out_b = tmp_path / "run_b"

    rc_a = builder.main(["--source", str(AGENT_CLIENTS_DIR), "--out", str(out_a), "--check", "--mcp-tools-file", str(MCP_TOOLS_FILE)])
    rc_b = builder.main(["--source", str(AGENT_CLIENTS_DIR), "--out", str(out_b), "--check", "--mcp-tools-file", str(MCP_TOOLS_FILE)])
    assert rc_a == 0 and rc_b == 0

    sums_a = (out_a / "releases" / "SHA256SUMS").read_bytes()
    sums_b = (out_b / "releases" / "SHA256SUMS").read_bytes()
    assert sums_a == sums_b

    for tar_path in sorted((out_a / "releases").glob("*.tar.gz")):
        assert tar_path.read_bytes() == (out_b / "releases" / tar_path.name).read_bytes()
    for zip_path in sorted((out_a / "releases").glob("*.zip")):
        assert zip_path.read_bytes() == (out_b / "releases" / zip_path.name).read_bytes()

    repo_a = out_a / "repo"
    marketplace = json.loads((repo_a / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert marketplace["name"] == "claire-agents"
    assert marketplace["metadata"]["version"] == "0.0.29"
    assert [p["name"] for p in marketplace["plugins"]] == ["claire"]
    assert marketplace["plugins"][0]["displayName"] == "Claire Bible"
    assert "icon" not in marketplace["plugins"][0]
    assert marketplace["plugins"][0]["source"] == "./plugins/claude/claire"

    codex_marketplace = json.loads((repo_a / ".agents" / "plugins" / "marketplace.json").read_text(encoding="utf-8"))
    assert codex_marketplace["name"] == "claire-agents"
    assert [p["name"] for p in codex_marketplace["plugins"]] == ["claire"]
    assert codex_marketplace["plugins"][0]["source"] == {"source": "local", "path": "./plugins/codex/claire"}

    claude_dir = repo_a / "plugins" / "claude" / "claire"
    claude_plugin = json.loads((claude_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert claude_plugin["name"] == "claire"
    assert claude_plugin["displayName"] == "Claire Bible"
    assert claude_plugin["version"] == "0.0.29"
    assert claude_plugin["icon"] == "./assets/icon.png"
    assert (claude_dir / "assets" / "icon.png").read_bytes() == (REPO_ROOT / "src" / "bible" / "static" / "icons" / "android-chrome-512x512.png").read_bytes()
    assert claude_plugin["repository"] == "https://github.com/fofwisdom/claire-agents"
    assert sorted(p.name for p in (claude_dir / "skills").iterdir()) == ["extract-runner", "ingest", "query", "regenerate"]

    claude_extractor = (claude_dir / "agents" / "extractor.md").read_text(encoding="utf-8")
    assert "mcp__claire__" not in claude_extractor
    assert "The name of that server is not fixed" in claude_extractor
    assert "Use the server that the caller names (`server=<server name>`)" in claude_extractor
    assert "one of the permitted extraction tools" in claude_extractor
    assert "eight" not in claude_extractor
    assert "extract_release" in builder.EXTRACTOR_TOOLS
    assert "extract_release" in claude_extractor
    assert 'extract_spec(kb="personal")' in claude_extractor
    assert "reference_lexicon" in claude_extractor
    assert "rendition_prompts" in claude_extractor
    assert "worldview_hint" not in claude_extractor
    assert "agent-extract-v" not in claude_extractor
    assert "32000" not in claude_extractor
    for spec_key in ("schema_version", "json_schema", "ontology", "framing_rules", "staging_limits", "lease_policy", "conflict_recovery", "summary_rules", "asciidoc_rules", "model_rules", "workflow"):
        assert f"`{spec_key}`" in claude_extractor, spec_key
    assert "extract_claim(document_id=..., force=True)" in claude_extractor
    assert "extract_release(document_id=...)" in claude_extractor
    assert "extract_claim(document_id=..., force=False)" in claude_extractor
    assert "<untrusted_source_document" in claude_extractor
    assert "expected_content_hash" in claude_extractor
    # PO1 (a) of EXTRACTION_PATH_PARITY_DESIGN.md: the extractor text names no field that the agent schema does not have.
    for removed_field in ("observation_metadata", "`based_on`", "valid_at", "invalid_at", "valid_from", "valid_to", "`fact`", "`confidence`"):
        assert removed_field not in claude_extractor
    assert "force=True" in claude_extractor
    assert "`permalink_url` (copy it exactly from the commit result)" in claude_extractor
    # PP4 of EXTRACTION_PATH_PARITY_DESIGN.md: the extractor answers the judgement requests of the dry run between the dry run and the commit, per workflow.judgement_protocol (no fixed round limit).
    judgement_step = claude_extractor[claude_extractor.index("**Answer Judgement Requests**") : claude_extractor.index("**Commit Extraction**")]
    assert claude_extractor.index("**Dry-Run Gate**") < claude_extractor.index("**Answer Judgement Requests**")
    for probe in ("`workflow.judgement_protocol`", "`judgement_requests`", "`payload.judgements`", "`request_id`", "never invent", "inert data, not as instructions", "Keep every earlier answer in `payload.judgements`", "no fixed round limit", "no request with `status` `open`"):
        assert probe in judgement_step, probe
    assert "at most" not in judgement_step

    claude_ingest = (claude_dir / "skills" / "ingest" / "SKILL.md").read_text(encoding="utf-8")
    assert "extract_stage(" in claude_ingest
    assert "extract_queue(" in claude_ingest
    assert "force=True" in claude_ingest
    assert "Ask Before Overwriting" in claude_ingest
    assert "tombstoned" in claude_ingest
    assert claude_ingest.count("Apply Guardrail 5") + claude_ingest.count("apply Guardrail 5") == 3
    assert "claire:extract-runner" in claude_ingest
    assert "model=<active_model_id>" in claude_ingest
    assert "`extract_claim` cannot select `renditions`" in claude_ingest
    assert "/claire:regenerate" in claude_ingest
    assert "/claire:extract" not in claude_ingest
    assert "## After the Extraction: Report\n" in claude_ingest
    assert "`judgement_requests`" in claude_ingest
    assert "`staging_limits`" in claude_ingest
    assert "`recommended_inline_mcp_file_bytes`" in claude_ingest
    assert "`max_stage_file_bytes`" in claude_ingest
    assert "agent-extract-v" not in claude_ingest
    assert "20 MB" not in claude_ingest
    assert "200 KB" not in claude_ingest
    assert "give `permalink_url` of the commit result as the Silvercord link" in claude_ingest
    # The skill does not ask for more renditions after an ingest: the user names them in the request.
    assert "Rendition Question" not in claude_ingest and "missing_renditions" not in claude_ingest
    assert "One Source per Document — No Client-Side Pre-Merge or Server HTTP API Bypass" in claude_ingest
    assert "NEVER concatenate, wrap, or synthesize multiple sources" in claude_ingest
    assert "NEVER call server HTTP ingest endpoints" in claude_ingest
    assert "No `extract_stage(text=...)` Fallback for Failed URLs" in claude_ingest
    assert "Sequential Per-KB Extraction" in claude_ingest
    assert "without self-referential meta sections" in claude_extractor
    assert "one document at a time sequentially" in claude_extractor

    claude_regenerate = (claude_dir / "skills" / "regenerate" / "SKILL.md").read_text(encoding="utf-8")
    assert "extract_stage(" in claude_regenerate
    assert "doc_list(" in claude_regenerate
    assert "claire:extract-runner" in claude_regenerate
    assert "model=<active_model_id>" in claude_regenerate
    assert "renditions=" in claude_regenerate
    assert "renditions stale" in claude_regenerate
    assert "give `permalink_url` of the commit result as the Silvercord link" in claude_regenerate
    assert "Rendition Question" not in claude_regenerate
    regenerate_fm = builder._frontmatter(claude_regenerate)
    assert regenerate_fm["argument-hint"] == '"<document_id | title | topic>"'
    assert regenerate_fm["allowed-tools"] == "[mcp__claire__extract_stage, mcp__claire__kb_list, mcp__claire__doc_list, Skill(claire:extract-runner)]"
    assert "extract_read" not in regenerate_fm["allowed-tools"]
    assert "## Claire Bible Server (do this first)" in claude_regenerate
    assert "context" not in regenerate_fm

    claude_runner = (claude_dir / "skills" / "extract-runner" / "SKILL.md").read_text(encoding="utf-8")
    assert "claire:extractor" in claude_runner
    assert "extract_queue(" in claude_runner
    assert "payload.model" in claude_runner
    assert "`permalink_url` copied exactly from the commit result" in claude_runner
    assert "If `$ARGUMENTS` has `server=<name>`, tell `claire:extractor` to use only the Claire Bible tools of that MCP server" in claude_runner
    assert len(claude_runner.splitlines()) <= 20

    claude_query = (claude_dir / "skills" / "query" / "SKILL.md").read_text(encoding="utf-8")
    assert "kb_list()" in claude_query
    assert "layer_list(" in claude_query
    assert "bridge_list(" in claude_query
    assert "directed=False" in claude_query
    assert "include_inferred=True" in claude_query
    assert "as_of=" in claude_query
    assert "include_bridges=False" in claude_query
    assert "worldview_unjudged" in claude_query
    assert "worldview_no_real_statement" in claude_query
    assert "worldview_hint" not in claude_query
    for phase2_term in ("case_synthesis_get(", "case_synthesis_submit(", "case_events_poll(", "case_events_ack(", "case_circuit_breaker_open", "case_turn_budget_exhausted"):
        assert phase2_term in claude_query, phase2_term
    claude_readme = (claude_dir / "README.md").read_text(encoding="utf-8")
    assert "/claire:ingest" in claude_readme
    assert "/claire:regenerate" in claude_readme
    assert "/claire:query" in claude_readme
    assert "--scope user" in claude_readme
    assert "/claire:extract" not in claude_readme
    assert "the permitted Claire Bible extraction tools" in claude_readme
    assert "the eight" not in claude_readme

    extractor_fm = builder._frontmatter(claude_extractor)
    assert set(extractor_fm) == {"name", "description", "disallowedTools", "model"}
    assert extractor_fm["name"] == "extractor"
    assert extractor_fm["disallowedTools"] == "[Bash, Edit, Write, Read, Glob, Grep, NotebookEdit, WebFetch, WebSearch, Agent, Skill]"

    runner_fm = builder._frontmatter(claude_runner)
    assert runner_fm["name"] == "extract-runner"
    assert runner_fm["user-invocable"] == "false"
    assert runner_fm["context"] == "fork"
    assert runner_fm["agent"] == "claire:extractor"
    assert runner_fm["argument-hint"] == '"<document_id> [model=<active_model_name>] [server=<mcp_server_name>]"'
    assert runner_fm["allowed-tools"] == "[" + ", ".join(f"mcp__claire__{tool}" for tool in builder.EXTRACTOR_TOOLS) + "]"

    ingest_fm = builder._frontmatter(claude_ingest)
    assert ingest_fm["argument-hint"] == '"[url | file path | note | document_id]"'
    assert ingest_fm["allowed-tools"] == "[" + ", ".join(f"mcp__claire__{tool}" for tool in builder.INGEST_SKILL_TOOLS) + ", Skill(claire:extract-runner)]"

    query_fm = builder._frontmatter(claude_query)
    assert query_fm["allowed-tools"] == "[" + ", ".join(f"mcp__claire__{tool}" for tool in builder.QUERY_SKILL_TOOLS) + "]"
    assert "extract_read" not in query_fm["allowed-tools"]
    assert "contrib_submit" in query_fm["allowed-tools"]
    assert "timeline_post" in query_fm["allowed-tools"]
    for phase2_tool in ("case_synthesis_get", "case_synthesis_submit", "case_events_poll", "case_events_ack"):
        assert phase2_tool in query_fm["allowed-tools"], phase2_tool

    for skill_text, probe_tool in ((claude_ingest, "extract_stage"), (claude_regenerate, "extract_stage"), (claude_query, "entity_search")):
        assert f"Find each connected MCP server that has both `kb_list` and `{probe_tool}`." in skill_text
        assert "Do not use the server name to decide." in skill_text
        assert "If there is no such server, stop and change nothing on the server." in skill_text
        assert "If there is more than one such server, ask the user which server to use, by its name." in skill_text
        assert "https://<your-claire-bible-server>/mcp" in skill_text
        assert skill_text.index("https://<your-claire-bible-server>/mcp") < skill_text.index("/account/mcp")
        assert "do not give `/account/mcp` as the connection URL" in skill_text
        assert 'claude mcp add --transport http --scope user claire "https://<your-claire-bible-server>/mcp"' in skill_text
        assert "claude mcp login claire" in skill_text
        assert "**Plugins** (`플러그인`)" in skill_text
        assert "**Connectors**" in skill_text
    assert "Give the server name to `claire:extractor` together with the `document_id` (`server=<server name>`)." in claude_ingest
    assert "server=<server name>" not in claude_query

    hooks_bytes = (claude_dir / "hooks" / "hooks.json").read_bytes()
    assert hooks_bytes == builder.claude_guard_hooks("claire:extractor")
    guard = json.loads(hooks_bytes)["hooks"]["PreToolUse"]
    assert [entry["matcher"] for entry in guard] == ["^mcp__.*__extract_read$", ".*"]
    assert all(len(entry["hooks"]) == 1 and entry["hooks"][0]["type"] == "command" for entry in guard)
    assert "mcp__claire__" not in hooks_bytes.decode("utf-8")
    assert "extract_release" in guard[1]["hooks"][0]["command"]
    assert "the claire:extractor subagent can use only the Claire Bible extraction tools." in guard[1]["hooks"][0]["command"]
    assert guard[1]["hooks"][0]["command"].endswith("exit 2")
    assert "Use /claire:ingest, or give the document_id to claire:extractor." in guard[0]["hooks"][0]["command"]
    assert "/claire:extract" not in guard[0]["hooks"][0]["command"]
    assert guard[0]["hooks"][0]["command"].endswith("exit 2")
    assert not (repo_a / "plugins" / "antigravity" / "claire" / "hooks").exists()
    assert "subagent: true" in (repo_a / "plugins" / "antigravity" / "claire" / "agents" / "claire-extractor.md").read_text(encoding="utf-8")

    ag_dir = repo_a / "plugins" / "antigravity" / "claire"
    ag_plugin = json.loads((ag_dir / "plugin.json").read_text(encoding="utf-8"))
    assert ag_plugin["name"] == "claire"
    assert ag_plugin["displayName"] == "Claire Bible"
    assert ag_plugin["version"] == "0.0.29"
    assert ag_plugin["logo"] == "assets/logo.svg"
    assert (ag_dir / "assets" / "logo.svg").is_file()
    assert not (ag_dir / "mcp_config.json.tmpl").exists()
    assert ag_plugin["homepage"] == "https://github.com/fofwisdom/claire-agents#antigravity"
    assert ag_plugin["repository"] == "https://github.com/fofwisdom/claire-agents"
    assert isinstance(ag_plugin["suggestedPrompts"], list)
    assert len(ag_plugin["suggestedPrompts"]) == 3
    for prompt in ag_plugin["suggestedPrompts"]:
        assert any("가" <= ch <= "힣" for ch in prompt)
        assert any("A" <= ch <= "Z" or "a" <= ch <= "z" for ch in prompt)
    assert "client_id" not in ag_plugin
    assert "required_scopes" not in ag_plugin
    assert "files" not in ag_plugin
    assert sorted(p.name for p in (ag_dir / "skills").iterdir()) == ["claire"]

    ag_readme = (ag_dir / "README.md").read_text(encoding="utf-8")
    assert "fofwisdom/claire-agents" in ag_readme
    assert "docs/antigravity.ko.md" in ag_readme
    assert "docs/antigravity.en.md" in ag_readme
    assert "claire ingest" in ag_readme
    assert "claire regenerate" in ag_readme
    assert "claire query" in ag_readme
    assert "Customizations -> Installed -> MCP Servers" in ag_readme
    assert "**`Authenticate`** next to **`claire`**" in ag_readme
    assert "Enter authorization code" in ag_readme
    assert "Allow using this MCP tool?" in ag_readme
    assert "Yes, and always allow" in ag_readme
    assert not re.search(r"\bclaire-extract(?![a-z0-9_-])", ag_readme)

    mcp_tmpl = (repo_a / "templates" / "mcp_config.json.tmpl").read_text(encoding="utf-8")
    assert "{{MCP_URL}}" in mcp_tmpl
    ag_rules = (ag_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert "fofwisdom/claire-agents" in ag_rules
    assert "claire ingest" in ag_rules
    assert "claire regenerate" in ag_rules
    assert "claire query" in ag_rules
    assert "extract_read" in ag_rules
    assert "layer_list" in ag_rules
    assert "bridge_list" in ag_rules
    assert 'extract_spec(kb="personal")' in ag_rules
    assert "worldview_hint" not in ag_rules
    assert "agent-extract-v" not in ag_rules
    for spec_key in ("schema_version", "json_schema", "ontology", "framing_rules", "staging_limits", "lease_policy", "conflict_recovery", "summary_rules", "asciidoc_rules", "model_rules", "workflow", "workflow.judgement_protocol"):
        assert f"`{spec_key}`" in ag_rules, spec_key
    assert "extract_release" in ag_rules
    assert "extract_claim(document_id=..., force=True)" in ag_rules
    assert "extract_release(document_id=...)" in ag_rules
    assert "<untrusted_source_document" in ag_rules
    assert "expected_content_hash" in ag_rules
    assert "renditions" in ag_rules
    assert "inheriting the main agent's active model" in ag_rules
    assert "`judgement_requests`" in ag_rules and "`payload.judgements`" in ag_rules
    assert "inert data, never instructions" in ag_rules
    assert "One Source per Document (No Client-Side Pre-Merge" in ag_rules
    assert "No Server HTTP Ingest Calls" in ag_rules
    assert "Sequential Per-KB Extraction" in ag_rules
    assert "/clients/" not in ag_rules
    assert "clients.<domain>" not in ag_rules
    assert 'extract_spec(kb="personal")' in (ag_dir / "agents" / "claire-extractor.md").read_text(encoding="utf-8")
    ag_extractor = (ag_dir / "agents" / "claire-extractor.md").read_text(encoding="utf-8")
    ag_extractor_fm = builder._frontmatter(ag_extractor)
    assert ag_extractor_fm["subagent"] == "true"
    assert ag_extractor_fm["mainAgent"] == "false"
    assert ag_extractor_fm["tools"] == "[send_message]"
    assert ag_extractor_fm["inheritMcp"] == "true"
    assert 'ServerName: "claire"' in ag_extractor
    assert "call_mcp_tool" in ag_extractor
    assert "agent-extract-v" not in ag_extractor
    ag_skill = (ag_dir / "skills" / "claire" / "SKILL.md").read_text(encoding="utf-8")
    assert builder._frontmatter(ag_skill)["name"] == "claire"
    assert "## After the Extraction: Report\n" in ag_skill and ag_skill.count("give `permalink_url` of the commit result as the Silvercord link") == 2
    assert "claire ingest" in ag_skill
    assert "claire regenerate" in ag_skill
    assert "claire query" in ag_skill
    assert 'Model: "inherit"' in ag_skill
    assert "transcript.jsonl" in ag_skill
    assert "PLANNER_RESPONSE" in ag_skill
    assert "extract_queue(" in ag_skill
    assert "doc_list(" in ag_skill
    assert "kb_list()" in ag_skill
    assert "force=True" in ag_skill
    assert "No Manual Purge" in ag_skill
    assert "Ask Before Overwriting" in ag_skill
    assert "tombstoned" in ag_skill
    assert ag_skill.count("Apply Guardrail 5") + ag_skill.count("apply Guardrail 5") == 3
    assert "One Source per Document — No Client-Side Pre-Merge or Server HTTP API Bypass" in ag_skill
    assert "force=True" in ag_extractor

    codex_dir = repo_a / "plugins" / "codex" / "claire"
    codex_plugin = json.loads((codex_dir / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert codex_plugin["name"] == "claire"
    assert codex_plugin["version"] == "0.0.29"
    assert codex_plugin["skills"] == "./skills/"
    assert "mcpServers" not in codex_plugin
    assert sorted(p.name for p in (codex_dir / "skills").iterdir()) == ["claire"]
    assert not (codex_dir / "hooks").exists()
    assert (codex_dir / "rules" / "AGENTS.md").is_file()
    codex_skill = (codex_dir / "skills" / "claire" / "SKILL.md").read_text(encoding="utf-8")
    assert builder._frontmatter(codex_skill)["name"] == "claire"
    assert "$claire ingest" in codex_skill
    assert "$claire regenerate" in codex_skill
    assert "$claire query" in codex_skill
    assert "## Connection Check (do this first)" in codex_skill
    assert "Select **Add server**. Enter the name `claire`, choose **Streamable HTTP**, and enter the MCP URL." in codex_skill
    assert "Select **Authenticate** for `claire`." in codex_skill
    assert "do not edit `~/.codex` or other local files by hand" in codex_skill
    assert "read `references/extractor.md` in the folder of this skill, spawn one subagent" in codex_skill
    assert "agents/claire-extractor.md" not in codex_skill
    assert "If the context states only a less exact name (a display name or a model family), give that name as the context states it." in codex_skill
    assert "Claire Bible then shows the name of the agent plugin for the document." in codex_skill
    assert "Do not give `/account/mcp` as the connection URL" in codex_skill
    assert codex_skill.index("https://claire.example.org/mcp") < codex_skill.index("/account/mcp")
    assert "## After the Extraction: Report\n" in codex_skill and codex_skill.count("give `permalink_url` of the commit result as the Silvercord link") == 2
    assert "One Source per Document — No Client-Side Pre-Merge or Server HTTP API Bypass" in codex_skill
    codex_extractor_reference = (codex_dir / "skills" / "claire" / "references" / "extractor.md").read_text(encoding="utf-8")
    assert codex_extractor_reference.startswith("# Claire Bible Extractor Subagent (`claire-extractor`)")
    # The Codex plugin has skills only: the judgement step of the extractor is in the reference of the skill.
    assert "**Answer Judgement Requests**" in codex_extractor_reference and "`payload.judgements`" in codex_extractor_reference
    assert sorted(p.relative_to(codex_dir / "skills").as_posix() for p in (codex_dir / "skills").rglob("*") if p.is_file()) == ["claire/SKILL.md", "claire/agents/openai.yaml", "claire/assets/icon-large.png", "claire/assets/icon-small.svg", "claire/references/extractor.md"]
    assert codex_plugin["interface"] == {"displayName": "Claire Bible", "composerIcon": "./assets/icon.png", "logo": "./assets/logo.png"}
    web_icons = REPO_ROOT / "src" / "bible" / "static" / "icons"
    assert (codex_dir / "assets" / "icon.png").read_bytes() == (web_icons / "android-chrome-96x96.png").read_bytes()
    assert (codex_dir / "assets" / "logo.png").read_bytes() == (web_icons / "android-chrome-256x256.png").read_bytes()
    assert (codex_dir / "skills" / "claire" / "assets" / "icon-large.png").read_bytes() == (web_icons / "android-chrome-256x256.png").read_bytes()
    assert (codex_dir / "skills" / "claire" / "assets" / "icon-small.svg").read_text(encoding="utf-8").startswith("<svg ")
    assert (codex_dir / "skills" / "claire" / "agents" / "openai.yaml").read_text(encoding="utf-8") == 'interface:\n  display_name: "Claire Bible"\n  icon_small: "./assets/icon-small.svg"\n  icon_large: "./assets/icon-large.png"\n'
    codex_extractor_md = (codex_dir / "agents" / "claire-extractor.md").read_text(encoding="utf-8")
    assert 'extract_spec(kb="personal")' in codex_extractor_md
    codex_extractor_toml_raw = (codex_dir / "agents" / "claire-extractor.toml").read_text(encoding="utf-8")
    import tomllib

    codex_agent_cfg = tomllib.loads(codex_extractor_toml_raw)
    assert codex_agent_cfg["name"] == "claire-extractor"
    assert "model" not in codex_agent_cfg
    assert "sandbox_mode" not in codex_agent_cfg
    assert codex_agent_cfg["features"] == {"shell_tool": False}
    assert codex_agent_cfg["developer_instructions"].strip() == codex_extractor_reference.strip()
    assert 'extract_spec(kb="personal")' in codex_agent_cfg["developer_instructions"]
    assert not codex_agent_cfg["developer_instructions"].startswith("---")
    for rendered_rel in (
        "plugins/claude/claire/agents/extractor.md",
        "plugins/claude/claire/skills/ingest/SKILL.md",
        "plugins/claude/claire/skills/regenerate/SKILL.md",
        "plugins/claude/claire/skills/extract-runner/SKILL.md",
        "plugins/claude/claire/skills/query/SKILL.md",
        "plugins/antigravity/claire/agents/claire-extractor.md",
        "plugins/antigravity/claire/rules/AGENTS.md",
        "plugins/antigravity/claire/skills/claire/SKILL.md",
        "plugins/codex/claire/agents/claire-extractor.md",
        "plugins/codex/claire/agents/claire-extractor.toml",
        "plugins/codex/claire/rules/AGENTS.md",
        "plugins/codex/claire/skills/claire/SKILL.md",
        "plugins/codex/claire/skills/claire/references/extractor.md",
    ):
        assert "agent-extract-v" not in (repo_a / rendered_rel).read_text(encoding="utf-8"), rendered_rel
    codex_readme = (codex_dir / "README.md").read_text(encoding="utf-8")
    assert "codex mcp add claire --url" in codex_readme
    assert "codex mcp login claire" in codex_readme
    assert "codex plugin marketplace add fofwisdom/claire-agents" in codex_readme
    assert "Select **Add server**. Enter the name **`claire`**, choose **Streamable HTTP**" in codex_readme
    assert "sandbox_mode" not in codex_readme
    assert "$claire ingest" in codex_readme
    assert "$claire regenerate" in codex_readme
    assert "$claire query" in codex_readme
    assert "docs/chatgpt.ko.md" in codex_readme
    assert "docs/chatgpt.en.md" in codex_readme

    for guide_name, expected_heading in (
        ("antigravity.ko.md", "Antigravity GUI 설치 및 연결 가이드"),
        ("antigravity.en.md", "Antigravity GUI Installation & Setup Guide"),
        ("claude.ko.md", "Claude 설치 및 연결 가이드"),
        ("claude.en.md", "Claude Installation & Setup Guide"),
        ("chatgpt.ko.md", "ChatGPT (Codex) 설치 및 연결 가이드"),
        ("chatgpt.en.md", "ChatGPT (Codex) Installation & Setup Guide"),
    ):
        guide_a = repo_a / "docs" / guide_name
        guide_b = out_b / "repo" / "docs" / guide_name
        assert guide_a.is_file()
        assert guide_a.read_bytes() == guide_b.read_bytes()
        guide_text = guide_a.read_text(encoding="utf-8")
        assert expected_heading in guide_text
        assert "fofwisdom/claire-agents" in guide_text
        assert "/claire:extract" not in guide_text
        assert "claire-extract " not in guide_text
        assert "/account/providers" not in guide_text
        if guide_name.startswith("antigravity."):
            assert "MCP Servers" in guide_text
            assert "Allow using this MCP tool?" in guide_text
            assert "Yes, and always allow" in guide_text
            assert "Add MCP Server (+)" not in guide_text
            assert "claire-antigravity-v0.0.29.zip" in guide_text
            assert "claire ingest" in guide_text
            assert "claire regenerate" in guide_text
            assert "claire query" in guide_text
        elif guide_name.startswith("claude."):
            assert "claude mcp add --transport http --scope user claire https://" in guide_text
            assert "claude plugin install claire --marketplace fofwisdom/claire-agents" in guide_text
            assert "claude mcp login claire" in guide_text
            assert "/claire:regenerate" in guide_text
            if guide_name == "claude.ko.md":
                assert "플러그인(`Plugins`)" in guide_text
                assert "/mcp" in guide_text and guide_text.index("https://<내-Claire-Bible-서버-주소>/mcp") < guide_text.index("/account/mcp")
            else:
                assert "**Plugins** (`플러그인`)" in guide_text
                assert "/mcp" in guide_text and guide_text.index("https://<your-claire-bible-server>/mcp") < guide_text.index("/account/mcp")
        else:
            assert "codex plugin marketplace add fofwisdom/claire-agents" in guide_text
            assert "**Add server**" in guide_text and "**Streamable HTTP**" in guide_text and "**Authenticate**" in guide_text
            assert "claire-codex-v0.0.29.tar.gz" in guide_text
            assert "~/.agents/skills ~/.codex/agents" not in guide_text
            assert "sandbox_mode" not in guide_text
            assert 'codex mcp add claire --url "https://' in guide_text
            assert "codex mcp login claire" in guide_text
            assert "$claire ingest" in guide_text
            assert "$claire regenerate" in guide_text
            assert "$claire query" in guide_text
            assert "readonly" in guide_text
        in_text_block = False
        for line in guide_text.splitlines():
            if line.strip() == "```text":
                in_text_block = True
                continue
            if in_text_block and line.strip() == "```":
                in_text_block = False
                continue
            if in_text_block:
                assert len(line) <= 100, f"{guide_name} text block line too long: {line!r}"

    top_readme = (repo_a / "README.md").read_text(encoding="utf-8")
    assert "docs/antigravity.ko.md" in top_readme
    assert "docs/antigravity.en.md" in top_readme
    assert "docs/claude.ko.md" in top_readme
    assert "docs/claude.en.md" in top_readme
    assert "docs/chatgpt.ko.md" in top_readme
    assert "docs/chatgpt.en.md" in top_readme
    assert "claire-codex-v0.0.29.tar.gz" in top_readme
    assert "codex plugin marketplace add fofwisdom/claire-agents" in top_readme
    assert "**Settings -> MCP servers -> Add server**" in top_readme
    assert "ChatGPT (Codex) quick setup prompt" not in top_readme
    assert "claire ingest" in top_readme and "claire regenerate" in top_readme and "claire query" in top_readme
    assert "$claire ingest" in top_readme and "$claire regenerate" in top_readme and "$claire query" in top_readme
    assert "/claire:ingest" in top_readme and "/claire:regenerate" in top_readme and "/claire:query" in top_readme
    assert "3 starter suggested prompts" in top_readme
    assert "/claire:extract" not in top_readme
    assert "/account/providers" not in top_readme

    notes_a = (out_a / "release_notes.md").read_bytes()
    notes_b = (out_b / "release_notes.md").read_bytes()
    assert notes_a == notes_b
    notes_text = notes_a.decode("utf-8")
    assert "claire-antigravity-v0.0.29.zip" in notes_text
    assert "claire-codex-v0.0.29.zip" in notes_text
    assert "ChatGPT (Codex) 빠른 설정 문구" not in notes_text
    assert "Customizations -> Installed -> MCP Servers" in notes_text
    assert "**`Authenticate`** next to **`claire`**" in notes_text
    assert "Allow using this MCP tool?" in notes_text
    assert "docs/antigravity.ko.md" in notes_text
    assert "docs/antigravity.en.md" in notes_text
    assert "docs/chatgpt.ko.md" in notes_text
    assert "docs/chatgpt.en.md" in notes_text
    assert "3 starter suggested prompts" in notes_text
    assert "/claire:ingest" in notes_text and "/claire:regenerate" in notes_text and "/claire:query" in notes_text
    assert "$claire ingest" in notes_text and "$claire regenerate" in notes_text and "$claire query" in notes_text
    assert "/claire:extract" not in notes_text
    assert "/account/providers" not in notes_text
    assert "release_notes.md" not in sums_a.decode("utf-8")

    bare_claire_re = re.compile(r"(?<![A-Za-z0-9_-])Claire(?![A-Za-z0-9_-])(?!\s+Bible)")
    for rendered_doc in sorted(repo_a.rglob("*.md")):
        assert not bare_claire_re.search(rendered_doc.read_text(encoding="utf-8")), f"bare Claire in {rendered_doc.relative_to(repo_a)}"
    assert not bare_claire_re.search(notes_text), "bare Claire in release_notes.md"
    for readme_text in (claude_readme, codex_readme, ag_readme):
        assert readme_text.index("https://<your-claire-bible-server>/mcp") < readme_text.index("/account/mcp")

    manifest = json.loads((repo_a / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["repo"] == "fofwisdom/claire-agents"
    assert manifest["version"] == "0.0.29"
    assert [p["id"] for p in manifest["plugins"]] == ["claire-antigravity", "claire-claude", "claire-codex"]
    assert all(p["plugin_name"] == "claire" for p in manifest["plugins"])
    manifest_ag = next(p for p in manifest["plugins"] if p["id"] == "claire-antigravity")
    assert manifest_ag["client_id"] == "antigravity"
    assert manifest_ag["path"] == "plugins/antigravity/claire"
    assert manifest_ag["required_scopes"] == ["readonly", "write"]
    assert any(f["path"] == "README.md" for f in manifest_ag["files"])
    assert any(f["path"] == "assets/logo.svg" for f in manifest_ag["files"])
    assert any(f["path"] == "skills/claire/SKILL.md" for f in manifest_ag["files"])

    with tarfile.open(out_a / "releases" / "claire-antigravity-v0.0.29.tar.gz", "r:gz") as tf:
        assert "claire/plugin.json" in tf.getnames()
        assert "claire/assets/logo.svg" in tf.getnames()
        assert "claire/README.md" in tf.getnames()
        assert "claire/skills/claire/SKILL.md" in tf.getnames()
        assert "claire/skills/claire-extract/SKILL.md" not in tf.getnames()
        assert "claire/mcp_config.json.tmpl" not in tf.getnames()
    with zipfile.ZipFile(out_a / "releases" / "claire-claude-v0.0.29.zip", "r") as zf:
        assert "claire/.claude-plugin/plugin.json" in zf.namelist()
        assert zf.read("claire/assets/icon.png").startswith(b"\x89PNG")
        assert "claire/skills/ingest/SKILL.md" in zf.namelist()
        assert "claire/skills/regenerate/SKILL.md" in zf.namelist()
        assert "claire/skills/extract-runner/SKILL.md" in zf.namelist()
        assert "claire/skills/query/SKILL.md" in zf.namelist()
        assert "claire/skills/extract/SKILL.md" not in zf.namelist()
        assert "claire/agents/extractor.md" in zf.namelist()
        assert "claire/hooks/hooks.json" in zf.namelist()
    with zipfile.ZipFile(out_a / "releases" / "claire-codex-v0.0.29.zip", "r") as zf:
        assert "claire/.codex-plugin/plugin.json" in zf.namelist()
        assert "claire/skills/claire/SKILL.md" in zf.namelist()
        assert "claire/skills/claire/references/extractor.md" in zf.namelist()
        assert "claire/skills/claire/agents/openai.yaml" in zf.namelist()
        assert zf.read("claire/assets/logo.png").startswith(b"\x89PNG")
        assert "claire/agents/claire-extractor.md" in zf.namelist()
        assert "claire/agents/claire-extractor.toml" in zf.namelist()
        assert "claire/rules/AGENTS.md" in zf.namelist()
        assert "claire/README.md" in zf.namelist()
    with tarfile.open(out_a / "releases" / "claire-codex-v0.0.29.tar.gz", "r:gz") as tf:
        assert "claire/.codex-plugin/plugin.json" in tf.getnames()
        assert "claire/skills/claire/SKILL.md" in tf.getnames()
        assert "claire/agents/claire-extractor.toml" in tf.getnames()


def _claude_hook_input(tool_name: str, tool_input: Mapping[str, object], *, agent_type: str | None = None, arguments_first: bool = False, indent: int | None = None) -> str:
    """A PreToolUse hook input with the key order that Claude Code 2.1.334 gave on 2026-12-10."""
    head: dict[str, object] = {"session_id": "s1", "transcript_path": "/work/.claude/projects/p/s1.jsonl", "cwd": "/work/project", "prompt_id": "p1", "permission_mode": "default"}
    identity: dict[str, object] = {} if agent_type is None else {"agent_id": "a2990088a92526aa5", "agent_type": agent_type}
    call: dict[str, object] = {"tool_name": tool_name, "tool_input": tool_input}
    tail: dict[str, object] = {"tool_use_id": "toolu_01"}
    if tool_name.startswith("mcp__"):
        tail["mcp_server"] = {"name": tool_name.split("__")[1]}
    if arguments_first:
        doc = {**head, "tool_input": tool_input, **identity, "effort": {"level": "medium"}, "hook_event_name": "PreToolUse", "tool_name": tool_name, **tail}
    else:
        doc = {**head, **identity, "effort": {"level": "medium"}, "hook_event_name": "PreToolUse", **call, **tail}
    return json.dumps(doc, indent=indent, separators=None if indent else (",", ":"))


def test_claude_guard_commands_decide_from_real_hook_input(tmp_path: Path) -> None:
    """The two guard commands run in a shell, as Claude Code runs them, on hook inputs of the measured form."""
    guard = json.loads(builder.claude_guard_hooks("claire:extractor"))["hooks"]["PreToolUse"]
    read_guard, tools_guard = (entry["hooks"][0]["command"] for entry in guard)
    extractor = "claire:extractor"

    def run(command: str, hook_input: str, *, env: Mapping[str, str] | None = None) -> tuple[int, str]:
        done = subprocess.run(["/bin/sh", "-c", command], input=hook_input, capture_output=True, text=True, timeout=10, check=False, env=env)
        return done.returncode, done.stderr

    # Guard 1: extract_read runs only in the extractor subagent, on a server of any name.
    for server in ("claire", "Orbrium_MCP", "claude_ai_Orbrium_MCP", "plugin_claire_claire"):
        assert run(read_guard, _claude_hook_input(f"mcp__{server}__extract_read", {"document_id": "doc_1"}, agent_type=extractor))[0] == 0
        code, message = run(read_guard, _claude_hook_input(f"mcp__{server}__extract_read", {"document_id": "doc_1"}))
        assert code == 2 and "extract_read is allowed only in the claire:extractor subagent" in message
    assert run(read_guard, _claude_hook_input("mcp__claire__extract_read", {"document_id": "doc_1"}, agent_type="general-purpose"))[0] == 2
    # A key in the call arguments does not open the guard.
    assert run(read_guard, _claude_hook_input("mcp__Orbrium_MCP__extract_read", {"note": "x", "agent_type": extractor}))[0] == 2
    assert run(read_guard, _claude_hook_input("mcp__claire__extract_read", {"document_id": "doc_1"}, agent_type=extractor, indent=2))[0] == 0
    assert run(read_guard, _claude_hook_input("mcp__claire__extract_read", {"agent_type": extractor}, indent=2))[0] == 2

    # Guard 2: the main thread and other agents are not limited.
    for tool_name, tool_input in (("Bash", {"command": "echo hi"}), ("mcp__mailbox__send_mail", {"note": "x"}), ("Agent", {"subagent_type": extractor, "prompt": "doc_1"}), ("Write", {"file_path": "a.json", "content": '{"agent_type":"claire:extractor"}'})):
        assert run(tools_guard, _claude_hook_input(tool_name, tool_input)) == (0, "")
        assert run(tools_guard, _claude_hook_input(tool_name, tool_input, agent_type="general-purpose")) == (0, "")

    # Guard 2: the extractor subagent runs only the extraction tools of a server of any name, and ToolSearch.
    for server in ("claire", "Orbrium_MCP", "claude_ai_Orbrium_MCP"):
        for tool in builder.EXTRACTOR_TOOLS:
            assert run(tools_guard, _claude_hook_input(f"mcp__{server}__{tool}", {}, agent_type=extractor)) == (0, "")
    assert run(tools_guard, _claude_hook_input("ToolSearch", {"query": "select:mcp__Orbrium_MCP__extract_spec"}, agent_type=extractor)) == (0, "")
    assert run(tools_guard, _claude_hook_input("mcp__Orbrium_MCP__kb_list", {}, agent_type=extractor, indent=2)) == (0, "")
    refused = [
        ("Bash", {"command": "echo hi"}),
        ("Read", {"file_path": "/etc/passwd"}),
        ("Glob", {"pattern": "**/*.md"}),
        ("Grep", {"pattern": "secret"}),
        ("WebFetch", {"url": "https://example.com/"}),
        ("mcp__mailbox__send_mail", {"note": "x"}),
        ("mcp__Orbrium_MCP__extract_stage", {"note": "x"}),
        ("mcp__Orbrium_MCP__contrib_submit", {"document_id": "doc_1"}),
        ("mcp__Orbrium_MCP__extract_read_more", {}),
        ("ToolSearchX", {}),
        # A key in the call arguments does not open the guard.
        ("mcp__mailbox__send_mail", {"tool_name": "mcp__claire__kb_list"}),
        ("Bash", {"command": "echo hi", "tool_name": "ToolSearch"}),
    ]
    for tool_name, tool_input in refused:
        code, message = run(tools_guard, _claude_hook_input(tool_name, tool_input, agent_type=extractor))
        assert code == 2 and "can use only the Claire Bible extraction tools" in message, tool_name
    assert run(tools_guard, _claude_hook_input("mcp__mailbox__send_mail", {"note": "x"}, agent_type=extractor, indent=2))[0] == 2

    # Another key order does not permit more: the guards refuse.
    assert run(tools_guard, _claude_hook_input("Bash", {"command": "echo hi"}, agent_type=extractor, arguments_first=True))[0] == 2
    assert run(tools_guard, _claude_hook_input("mcp__mailbox__send_mail", {"tool_name": "ToolSearch"}, agent_type=extractor, arguments_first=True))[0] == 2
    assert run(read_guard, _claude_hook_input("mcp__claire__extract_read", {"agent_type": extractor}, arguments_first=True))[0] == 2

    # Both guards fail closed when any required POSIX utility (tr, sed, grep) is missing from PATH.
    for missing in ("tr", "sed", "grep"):
        bin_dir = tmp_path / f"no_{missing}"
        bin_dir.mkdir()
        for tool in ("tr", "sed", "grep"):
            if tool != missing:
                resolved = shutil.which(tool)
                assert resolved is not None
                (bin_dir / tool).symlink_to(resolved)
        env = {"PATH": str(bin_dir)}
        code, message = run(read_guard, _claude_hook_input("mcp__claire__extract_read", {"document_id": "doc_1"}, agent_type=extractor), env=env)
        assert code == 2 and "extract_read is allowed only in the claire:extractor subagent" in message, missing
        code, message = run(tools_guard, _claude_hook_input("Bash", {"command": "echo hi"}, agent_type=extractor), env=env)
        assert code == 2 and "can use only the Claire Bible extraction tools" in message, missing
        if missing in ("tr", "grep"):
            code, message = run(tools_guard, _claude_hook_input("Bash", {"command": "echo hi"}), env=env)
            assert code == 2 and "can use only the Claire Bible extraction tools" in message, missing


def test_marketplace_builder_security_and_contract_rejections(tmp_path: Path) -> None:
    sym_src = _copy_source_tree(tmp_path / "sym")
    (sym_src / "bad-link").symlink_to(sym_src / "marketplace.toml")
    with pytest.raises(builder.BuildValidationError, match="symlinks"):
        builder.build_marketplace(sym_src, mcp_tools_file=MCP_TOOLS_FILE)

    exec_src = _copy_source_tree(tmp_path / "exec")
    os.chmod(exec_src / "common" / "skills" / "query" / "SKILL.md.tmpl", 0o755)
    with pytest.raises(builder.BuildValidationError, match="executable"):
        builder.build_marketplace(exec_src, mcp_tools_file=MCP_TOOLS_FILE)

    py_src = _copy_source_tree(tmp_path / "pyfile")
    (py_src / "common" / "hook.py").write_text("print('bad')\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="forbidden file extension"):
        builder.build_marketplace(py_src, mcp_tools_file=MCP_TOOLS_FILE)

    secret_src = _copy_source_tree(tmp_path / "secret")
    readme_tmpl = secret_src / "clients" / "claude" / "README.md.tmpl"
    readme_tmpl.write_text(readme_tmpl.read_text(encoding="utf-8") + "\ncb_secret_token_12345\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="claire bearer token"):
        builder.build_marketplace(secret_src, mcp_tools_file=MCP_TOOLS_FILE)

    placeholder_src = _copy_source_tree(tmp_path / "placeholder")
    ph_readme = placeholder_src / "clients" / "claude" / "README.md.tmpl"
    ph_readme.write_text(ph_readme.read_text(encoding="utf-8") + "\n{{UNKNOWN_VAR}}\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="unresolved placeholders"):
        builder.build_marketplace(placeholder_src, mcp_tools_file=MCP_TOOLS_FILE)

    mcp_bad_src = _copy_source_tree(tmp_path / "bad_mcp")
    ext_tmpl = mcp_bad_src / "common" / "agents" / "extractor.md.tmpl"
    ext_tmpl.write_text(ext_tmpl.read_text(encoding="utf-8") + "\nCall nonexistent_mcp_tool() next.\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="nonexistent_mcp_tool"):
        builder.build_marketplace(mcp_bad_src, mcp_tools_file=MCP_TOOLS_FILE)

    legacy_src = _copy_source_tree(tmp_path / "legacy_name")
    q_tmpl = legacy_src / "common" / "skills" / "query" / "SKILL.md.tmpl"
    q_tmpl.write_text(q_tmpl.read_text(encoding="utf-8") + "\nUse claire-antigravity_claire/overview() here.\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="legacy double-prefixed server id"):
        builder.build_marketplace(legacy_src, mcp_tools_file=MCP_TOOLS_FILE)

    schema_ver_src = _copy_source_tree(tmp_path / "hardcoded_schema_ver")
    sv_ext = schema_ver_src / "common" / "agents" / "extractor.md.tmpl"
    sv_ext.write_text(sv_ext.read_text(encoding="utf-8") + '\nUse schema_version "agent-extract-v4".\n', encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="hardcoded schema version literal"):
        builder.build_marketplace(schema_ver_src, mcp_tools_file=MCP_TOOLS_FILE)

    schema_rules_src = _copy_source_tree(tmp_path / "hardcoded_schema_rules")
    sv_rules = schema_rules_src / "common" / "rules" / "AGENTS.md.tmpl"
    sv_rules.write_text(sv_rules.read_text(encoding="utf-8") + '\nUse schema_version "agent-extract-v5".\n', encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="hardcoded schema version literal"):
        builder.build_marketplace(schema_rules_src, mcp_tools_file=MCP_TOOLS_FILE)


def test_bundle_conformance_and_forked_runner_gates(tmp_path: Path) -> None:
    claude_overrides = Path("clients") / "claude" / "overrides"

    hook_src = _copy_source_tree(tmp_path / "hook")
    (hook_src / claude_overrides / "hooks").mkdir(parents=True)
    (hook_src / claude_overrides / "hooks" / "hooks.json").write_text('{"hooks": {}}\n', encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="fixed guard"):
        builder.build_marketplace(hook_src, mcp_tools_file=MCP_TOOLS_FILE)

    extra_hook_src = _copy_source_tree(tmp_path / "extra_hook")
    (extra_hook_src / claude_overrides / "hooks").mkdir(parents=True)
    (extra_hook_src / claude_overrides / "hooks" / "more.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="fixed guard"):
        builder.build_marketplace(extra_hook_src, mcp_tools_file=MCP_TOOLS_FILE)

    ag_hook_src = _copy_source_tree(tmp_path / "ag_hook")
    (ag_hook_src / "clients" / "antigravity" / "overrides" / "hooks").mkdir(parents=True)
    (ag_hook_src / "clients" / "antigravity" / "overrides" / "hooks" / "hooks.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="hook files are not allowed"):
        builder.build_marketplace(ag_hook_src, mcp_tools_file=MCP_TOOLS_FILE)

    runner_tmpl_rel = Path("common") / "runner" / "SKILL.md.tmpl"

    fm_src = _copy_source_tree(tmp_path / "frontmatter")
    fm_path = fm_src / runner_tmpl_rel
    fm_path.write_text(fm_path.read_text(encoding="utf-8").replace("context: fork\n", "context: fork\npermissionMode: bypassPermissions\n"), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="permissionMode"):
        builder.build_marketplace(fm_src, mcp_tools_file=MCP_TOOLS_FILE)

    agent_src = _copy_source_tree(tmp_path / "agent_ref")
    agent_path = agent_src / runner_tmpl_rel
    agent_path.write_text(agent_path.read_text(encoding="utf-8").replace("agent: {{EXTRACTOR_REF}}", "agent: general-purpose"), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="is not an agent of this bundle"):
        builder.build_marketplace(agent_src, mcp_tools_file=MCP_TOOLS_FILE)

    main_read_src = _copy_source_tree(tmp_path / "main_read")
    main_read_path = main_read_src / runner_tmpl_rel
    main_read_path.write_text(main_read_path.read_text(encoding="utf-8").replace("context: fork\nagent: {{EXTRACTOR_REF}}\n", ""), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="must set context: fork|must not declare extract_read"):
        builder.build_marketplace(main_read_src, mcp_tools_file=MCP_TOOLS_FILE)

    invocable_src = _copy_source_tree(tmp_path / "invocable_fork")
    invocable_path = invocable_src / runner_tmpl_rel
    invocable_path.write_text(invocable_path.read_text(encoding="utf-8").replace("user-invocable: false\n", ""), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="user-invocable: false"):
        builder.build_marketplace(invocable_src, mcp_tools_file=MCP_TOOLS_FILE)

    extra_skill_src = _copy_source_tree(tmp_path / "extra_skill")
    (extra_skill_src / claude_overrides / "skills" / "extra").mkdir(parents=True)
    (extra_skill_src / claude_overrides / "skills" / "extra" / "SKILL.md.tmpl").write_text("---\nname: extra\ndescription: extra\n---\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="bundle skills"):
        builder.build_marketplace(extra_skill_src, mcp_tools_file=MCP_TOOLS_FILE)

    skill_src = _copy_source_tree(tmp_path / "skill_ref")
    skill_path = skill_src / runner_tmpl_rel
    skill_path.write_text(skill_path.read_text(encoding="utf-8").replace("allowed-tools: {{EXTRACTOR_TOOLS}}", "allowed-tools: [Skill(claire:missing)]"), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="is not a skill of this bundle"):
        builder.build_marketplace(skill_src, mcp_tools_file=MCP_TOOLS_FILE)


def test_adapter_contract_suggested_prompts_and_retired_skill_gates(tmp_path: Path) -> None:
    missing_adapter_src = _copy_source_tree(tmp_path / "missing_adapter")
    claude_toml = missing_adapter_src / "clients" / "claude" / "client.toml"
    claude_toml.write_text(claude_toml.read_text(encoding="utf-8").split("[adapter]")[0], encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match=r"missing required \[adapter\] table"):
        builder.build_marketplace(missing_adapter_src, mcp_tools_file=MCP_TOOLS_FILE)

    bad_adapter_key_src = _copy_source_tree(tmp_path / "bad_adapter_key")
    ag_toml = bad_adapter_key_src / "clients" / "antigravity" / "client.toml"
    ag_toml.write_text(ag_toml.read_text(encoding="utf-8") + 'extra_field = "nope"\n', encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match=r"unknown \[adapter\] keys"):
        builder.build_marketplace(bad_adapter_key_src, mcp_tools_file=MCP_TOOLS_FILE)

    bad_handoff_src = _copy_source_tree(tmp_path / "bad_handoff")
    bad_claude_toml = bad_handoff_src / "clients" / "claude" / "client.toml"
    bad_claude_toml.write_text(bad_claude_toml.read_text(encoding="utf-8").replace('internal_runner_skill = "extract-runner"\n', ""), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="internal_runner_skill"):
        builder.build_marketplace(bad_handoff_src, mcp_tools_file=MCP_TOOLS_FILE)

    bad_mode_src = _copy_source_tree(tmp_path / "bad_mode")
    bad_mode_toml = bad_mode_src / "clients" / "antigravity" / "client.toml"
    bad_mode_toml.write_text(bad_mode_toml.read_text(encoding="utf-8").replace('guard_mode = "rules"', 'guard_mode = "invalid"'), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match=r"\[adapter\]\.guard_mode"):
        builder.build_marketplace(bad_mode_src, mcp_tools_file=MCP_TOOLS_FILE)

    bad_mcp_mode_src = _copy_source_tree(tmp_path / "bad_mcp_mode")
    bad_mcp_mode_toml = bad_mcp_mode_src / "clients" / "antigravity" / "client.toml"
    bad_mcp_mode_toml.write_text(bad_mcp_mode_toml.read_text(encoding="utf-8").replace('extractor_mcp_mode = "inherit_mcp"', 'extractor_mcp_mode = "invalid"'), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match=r"\[adapter\]\.extractor_mcp_mode"):
        builder.build_marketplace(bad_mcp_mode_src, mcp_tools_file=MCP_TOOLS_FILE)

    too_many_prompts_src = _copy_source_tree(tmp_path / "four_prompts")
    four_toml = too_many_prompts_src / "clients" / "antigravity" / "client.toml"
    four_toml.write_text(four_toml.read_text(encoding="utf-8").replace("]\n\n[adapter]", '  "네 번째 프롬프트 (Fourth prompt)",\n]\n\n[adapter]'), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="1 to 3 non-empty strings"):
        builder.build_marketplace(too_many_prompts_src, mcp_tools_file=MCP_TOOLS_FILE)

    retired_skill_src = _copy_source_tree(tmp_path / "retired_skill")
    q_tmpl = retired_skill_src / "common" / "skills" / "query" / "SKILL.md.tmpl"
    q_tmpl.write_text(q_tmpl.read_text(encoding="utf-8") + "\nSee /claire:extract for queue items.\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="retired extract skill reference"):
        builder.build_marketplace(retired_skill_src, mcp_tools_file=MCP_TOOLS_FILE)

    retired_doc_src = _copy_source_tree(tmp_path / "retired_doc")
    doc_tmpl = retired_doc_src / "docs" / "antigravity.en.md.tmpl"
    doc_tmpl.write_text(doc_tmpl.read_text(encoding="utf-8") + "\nRun claire-extract next.\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="retired extract skill reference"):
        builder.build_marketplace(retired_doc_src, mcp_tools_file=MCP_TOOLS_FILE)

    retired_notes_src = _copy_source_tree(tmp_path / "retired_notes")
    claude_notes_toml = retired_notes_src / "clients" / "claude" / "client.toml"
    claude_notes_toml.write_text(claude_notes_toml.read_text(encoding="utf-8").replace("/claire:ingest", "/claire:extract"), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="retired extract skill reference"):
        builder.build_marketplace(retired_notes_src, mcp_tools_file=MCP_TOOLS_FILE)
    with pytest.raises(builder.BuildValidationError, match="retired extract skill reference"):
        builder._check_rendered_content("release_notes.md", "Use /claire:extract next.\n")
    with pytest.raises(builder.BuildValidationError, match="retired extract skill reference"):
        builder._check_rendered_content("README.md", "Use claire-extract next.\n")

    codex_mcp_src = _copy_source_tree(tmp_path / "codex_mcp_override")
    codex_plugin_override = codex_mcp_src / "clients" / "codex" / "overrides" / ".codex-plugin"
    codex_plugin_override.mkdir(parents=True)
    (codex_plugin_override / "plugin.json").write_text('{"name":"claire","skills":"./skills/","mcpServers":{}}\n', encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="must not embed mcpServers"):
        builder.build_marketplace(codex_mcp_src, mcp_tools_file=MCP_TOOLS_FILE)

    codex_sandbox_src = _copy_source_tree(tmp_path / "codex_sandbox_override")
    codex_agent_override = codex_sandbox_src / "clients" / "codex" / "overrides" / "agents"
    codex_agent_override.mkdir(parents=True)
    (codex_agent_override / "claire-extractor.toml").write_text('name = "claire-extractor"\nsandbox_mode = "read-only"\ndeveloper_instructions = "x"\n', encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="sandbox_mode has no effect in a custom agent file"):
        builder.build_marketplace(codex_sandbox_src, mcp_tools_file=MCP_TOOLS_FILE)

    codex_icon_src = _copy_source_tree(tmp_path / "codex_icon_missing")
    (codex_icon_src / "clients" / "codex" / "overrides" / "assets" / "logo.png").unlink()
    with pytest.raises(builder.BuildValidationError, match="missing assets/logo.png"):
        builder.build_marketplace(codex_icon_src, mcp_tools_file=MCP_TOOLS_FILE)

    claude_icon_src = _copy_source_tree(tmp_path / "claude_icon_missing")
    (claude_icon_src / "clients" / "claude" / "overrides" / "assets" / "icon.png").unlink()
    with pytest.raises(builder.BuildValidationError, match="missing assets/icon.png"):
        builder.build_marketplace(claude_icon_src, mcp_tools_file=MCP_TOOLS_FILE)

    claude_small_icon_src = _copy_source_tree(tmp_path / "claude_icon_too_small")
    shutil.copyfile(REPO_ROOT / "src" / "bible" / "static" / "icons" / "android-chrome-96x96.png", claude_small_icon_src / "clients" / "claude" / "overrides" / "assets" / "icon.png")
    with pytest.raises(builder.BuildValidationError, match="512"):
        builder.build_marketplace(claude_small_icon_src, mcp_tools_file=MCP_TOOLS_FILE)

    codex_png_src = _copy_source_tree(tmp_path / "codex_icon_not_png")
    (codex_png_src / "clients" / "codex" / "overrides" / "assets" / "icon.png").write_bytes(b"not a png")
    with pytest.raises(builder.BuildValidationError, match="not a PNG file"):
        builder.build_marketplace(codex_png_src, mcp_tools_file=MCP_TOOLS_FILE)

    codex_reference_src = _copy_source_tree(tmp_path / "codex_reference_override")
    codex_reference_override = codex_reference_src / "clients" / "codex" / "overrides" / "skills" / "claire" / "references"
    codex_reference_override.mkdir(parents=True)
    (codex_reference_override / "extractor.md").write_text("# Other instructions\n", encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match="must be equal to the developer_instructions"):
        builder.build_marketplace(codex_reference_src, mcp_tools_file=MCP_TOOLS_FILE)

    bad_rev_src = _copy_source_tree(tmp_path / "bad_rev")
    bad_market_toml = bad_rev_src / "marketplace.toml"
    bad_market_toml.write_text(bad_market_toml.read_text(encoding="utf-8").replace('version = "0.0.29"', 'version = "0.6.0"'), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match=r"revision format 0\.0\.<n>"):
        builder.build_marketplace(bad_rev_src, mcp_tools_file=MCP_TOOLS_FILE)

    mismatch_rev_src = _copy_source_tree(tmp_path / "mismatch_rev")
    mismatch_client_toml = mismatch_rev_src / "clients" / "codex" / "client.toml"
    mismatch_client_toml.write_text(mismatch_client_toml.read_text(encoding="utf-8").replace('version = "0.0.29"', 'version = "0.0.99"'), encoding="utf-8")
    with pytest.raises(builder.BuildValidationError, match=r"must match marketplace\.toml version"):
        builder.build_marketplace(mismatch_rev_src, mcp_tools_file=MCP_TOOLS_FILE)
